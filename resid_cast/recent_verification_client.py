"""Raw payload fetcher for the recent forecast verification feature.

Reads three existing services over HTTP and returns their wire payloads
untouched; ``usgs_dashboard.utils.forecast_verification.normalize_*`` turns them
into runs. Specification: docs/superpowers/plans/
2026-12-24-recent-forecast-verification.md, section 4b.

Failure contract, the same for every fetch:

* 404 on the first request -> ``[]`` (the service has nothing for this gauge).
* connection error, timeout, 401/403, 5xx, an unreadable body or a missing
  base URL on the first request -> :class:`SourceUnavailable`.
* a failed follow-up (one run date / one issue date) is skipped; if every
  follow-up fails the source is unavailable. A 404 follow-up is "nothing for
  that date", not a failure.

Exception text from ``requests`` can carry URLs, so neither the raised message
nor any log record includes it -- only the source name and the error type.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

_TIMEOUT = 10
_CROSSWALK_PATH = Path(__file__).resolve().parent.parent / "data" / "nwrfc_usgs_crosswalk.json"


class SourceUnavailable(Exception):
    """A forecast source could not be read. The message is safe to show."""


class RecentVerificationClient:
    """Fetches NWRFC, ResidCast and ECMWF-Mamba run history. No caching."""

    def __init__(self) -> None:
        env = os.environ
        self._flag = env.get("USE_RECENT_VERIFICATION", "false").lower() == "true"
        self._verification_url = (env.get("VERIFICATION_API_URL") or "").rstrip("/")
        self._verification_token = env.get("VERIFICATION_API_TOKEN") or ""
        self._resid_cast_url = (env.get("RESID_CAST_API_URL") or "").rstrip("/")
        self._resid_cast_token = env.get("RESID_CAST_API_TOKEN") or ""
        self._ensemble_url = (
            env.get("ENSEMBLE_CAST_API_URL")
            or env.get("PRECIP_CAST_API_URL")
            or env.get("RESID_CAST_API_URL")
            or ""
        ).rstrip("/")
        self._ensemble_token = (
            env.get("ENSEMBLE_CAST_API_TOKEN") or env.get("RESID_CAST_API_TOKEN") or ""
        )
        self._session = requests.Session()
        self._nwrfc_by_usgs: Optional[dict] = None

    # -- configuration --------------------------------------------------------

    def enabled(self) -> bool:
        return bool(self._flag and self._verification_url)

    def nwrfc_id_for_site(self, site_id: Any) -> Optional[str]:
        """NWRFC id for a USGS site id, or None. First in file order on a tie."""
        if self._nwrfc_by_usgs is None:
            inverse: dict = {}
            try:
                with open(_CROSSWALK_PATH) as f:
                    for nwrfc_id, usgs_id in json.load(f).items():
                        inverse.setdefault(str(usgs_id), nwrfc_id)
            except (OSError, ValueError) as exc:
                logger.warning("NWRFC crosswalk could not be read: %s", type(exc).__name__)
            self._nwrfc_by_usgs = inverse
        return self._nwrfc_by_usgs.get(str(site_id))

    # -- HTTP -----------------------------------------------------------------

    def _get(self, source: str, url: str, token: str, params: Optional[dict] = None):
        """(status, body). Raises SourceUnavailable for anything but 200/404."""
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            resp = self._session.get(url, params=params, headers=headers, timeout=_TIMEOUT)
            status = resp.status_code
            if status == 404:
                return 404, None
            if status != 200:
                raise SourceUnavailable(f"{source} answered with HTTP {status}")
            return 200, resp.json()
        except SourceUnavailable:
            raise
        except Exception as exc:
            raise SourceUnavailable(
                f"{source} could not be read ({type(exc).__name__})"
            ) from None

    def _first(self, source: str, base: str, path: str, token: str, params=None):
        if not base:
            raise SourceUnavailable(f"{source} is not configured")
        try:
            return self._get(source, base + path, token, params)
        except SourceUnavailable as exc:
            logger.warning("Recent verification: %s", exc)
            raise

    def _follow_ups(self, source: str, base: str, token: str, requests_: list) -> list:
        """Bodies of the follow-up requests that answered 200."""
        bodies, failures = [], 0
        for path, params in requests_:
            try:
                status, body = self._get(source, base + path, token, params)
            except SourceUnavailable:
                failures += 1
                continue
            if status == 200 and body is not None:
                bodies.append(body)
        if requests_ and failures == len(requests_):
            logger.warning("Recent verification: every %s follow-up request failed", source)
            raise SourceUnavailable(f"{source} could not be read")
        if failures:
            logger.warning(
                "Recent verification: %d of %d %s follow-up requests failed and were skipped",
                failures, len(requests_), source,
            )
        return bodies

    # -- sources --------------------------------------------------------------

    def fetch_nwrfc(self, nwrfc_id: str) -> list:
        """Verification-API daily timeseries bodies, one per retained run."""
        source, base, token = "NWRFC verification", self._verification_url, self._verification_token
        status, runs = self._first(source, base, "/api/v1/daily/runs/", token)
        if status == 404 or not isinstance(runs, list):
            return []
        follow = [
            (f"/api/v1/daily/stations/{nwrfc_id}/timeseries/", {"run_date": str(r["run_date"])[:10]})
            for r in runs if isinstance(r, dict) and r.get("run_date")
        ]
        return self._follow_ups(source, base, token, follow)

    def fetch_resid_cast(self, nwrfc_id: str) -> list:
        """The last 40 ResidCast runs for a station: about 20 days at two a day."""
        status, body = self._first(
            "ResidCast", self._resid_cast_url,
            f"/api/v1/stations/{nwrfc_id}/forecasts/", self._resid_cast_token, {"limit": 40},
        )
        if status == 404 or not isinstance(body, list):
            return []
        return body

    def fetch_mamba(self, basin_key: str) -> list:
        """One issue body (cfs) per listed ECMWF-Mamba issue date."""
        source, base, token = "ECMWF-Mamba", self._ensemble_url, self._ensemble_token
        prefix = f"/api/v1/ensemble-forecasts/basins/{basin_key}/issues/"
        status, listing = self._first(source, base, prefix, token, {"limit": 30})
        if status == 404 or not isinstance(listing, dict):
            return []
        follow = [
            (f"{prefix}{issue['issue_date']}/", {"units": "cfs"})
            for issue in listing.get("issues") or []
            if isinstance(issue, dict) and issue.get("issue_date")
        ]
        return self._follow_ups(source, base, token, follow)
