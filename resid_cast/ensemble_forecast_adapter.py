"""Adapter for Product A ensemble forecasts from precip-runoff-cast (task B1).

Calls ``GET /api/v1/ensemble-forecasts/basins/{basin_key}/latest/?units=cfs`` and
reshapes the response into the same list-of-runs shape ``ResidCastAdapter``,
``PrecipRunoffAdapter`` and ``BlendedForecastAdapter`` return, so ``viz_manager``
needs no special-casing::

    [{run_date, model_label, model_key, source, data (DataFrame)}]

The DataFrame additionally carries ``q05 q25 q50 q75 q95`` so the caller can draw
a quantile fan, plus ``lead`` and ``n_members``.

Deliberate differences from the two adapters it is modelled on
(``precip_runoff_adapter.py``, ``blended_forecast_adapter.py``):

* A :class:`requests.Session` with an explicit per-call timeout, rather than bare
  ``requests.get`` -- this adapter makes a registry call plus a per-basin call,
  so connection pooling is worth having. The other two are left alone.
* Basin availability is discovered from ``GET /basins/``, **not** from
  ``config/resid_cast_stations.json``. That file is excluded from ``deploy.sh``
  and has measurably drifted (dev 37 ``ealstm_available: true``, production 0),
  and it covers 263 stations against Product A's 512 basins.
* ``?units=cfs`` is requested **once** and the values are used as given. The
  conversion is server-side, using the *run's* ``area_km2_used``; 176 of 512
  registered areas moved by >1% during a correction (worst 26%), so repeating the
  arithmetic here against the registry area would be wrong for a third of the
  domain and look plausible. ``units.py`` on the server is the only copy.
* ``quantile_basis`` and ``n_members_means`` are surfaced verbatim, never
  re-derived. The five quantiles are a Vincent average over 8 checkpoints, **not
  an ensemble** -- they must never be rendered as members, and no spread or
  member count may be computed from them. ``n_members`` describes the 50-member
  *weather* ensemble.
* ``run`` and ``freshness`` are carried through to the caller so the UI can
  render staleness. Stale runs are returned; only *absent* and *blocking* runs
  are dropped.

Guard: a run containing any negative discharge is dropped with a WARNING naming
the basin. This is forecast-only and must not be reused on any observed-data
path -- negative *observed* means are real, and validation rules that dropped
them destroyed real flood peaks (ARCHITECTURE.md section 5).

Returns ``[]`` on every failure mode, matching both existing adapters.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Iterable, Mapping

import pandas as pd
import requests

from .basin_identity import BasinIdentityIndex

logger = logging.getLogger(__name__)

_TIMEOUT = 10
#: The bulk summary is ~97 KB for 512 basins; give it more room than a single
#: basin's forecast without letting a hung service block a page render.
_SUMMARY_TIMEOUT = 30
_API_PREFIX = "/api/v1/ensemble-forecasts"

#: The live service caps ``limit`` at 500 while ``count`` is 512, so a single
#: default page silently omits 12 basins. Paging is mandatory, not an optimisation.
_PAGE_SIZE = 500
_MAX_PAGES = 20

#: Run statuses that must not reach the screen. "stale" is NOT one of them.
_DROP_STATUSES = {"blocking"}

_QUANTILES = ("q05", "q25", "q50", "q75", "q95")

#: Legend/badge vocabulary for this product. Kept in step with
#: ``usgs_dashboard.utils.config.ENSEMBLE_MODEL_NAME`` by a test rather than by
#: an import, so the data layer does not depend on the UI layer. ``model_key``,
#: ``source`` and the routes are internals and keep their own names.
MODEL_LABEL = "ECMWF-Mamba Ensemble"


class EnsembleForecastAdapter:
    """Fetches Product A ensemble forecasts from precip-runoff-cast.

    Returns data in the same shape as the other forecast adapters, with the
    quantile columns and the ``run``/``freshness`` metadata added. Returns ``[]``
    on all failure modes.
    """

    def __init__(self) -> None:
        self._api_url = (
            os.environ.get("ENSEMBLE_CAST_API_URL")
            or os.environ.get("PRECIP_CAST_API_URL")
            or os.environ.get("RESID_CAST_API_URL")
            or ""
        ).rstrip("/")
        self._token = (
            os.environ.get("ENSEMBLE_CAST_API_TOKEN")
            or os.environ.get("RESID_CAST_API_TOKEN")
            or ""
        )

        self._session = requests.Session()
        if self._token:
            self._session.headers["Authorization"] = f"Bearer {self._token}"
        self._session.headers["Accept"] = "application/json"

        # In-process basin registry cache, following data_manager.py:88-90's
        # _wyv_cache idiom (plain dict + monotonic timestamp + TTL).
        self._registry_cache: list[dict[str, Any]] | None = None
        self._registry_cache_time: float = 0.0
        self._registry_cache_ttl: int = 3600
        self._identity_index: BasinIdentityIndex | None = None

        # Bulk /latest/?summary=true cache. Shorter TTL than the registry: the
        # registry changes when basins are added, this changes every issue.
        self._summary_cache: list[dict[str, Any]] | None = None
        self._summary_cache_time: float = 0.0
        self._summary_cache_ttl: int = 900

        # The service's self-describing variant block. Changes with the model
        # version, not with each run, so it shares the registry's hour.
        self._variant_cache: dict[str, Any] | None = None
        self._variant_cache_time: float = 0.0
        self._variant_cache_ttl: int = 3600

    # -- configuration --------------------------------------------------------

    def available(self) -> bool:
        """True when the adapter is configured enough to try a request."""
        return bool(self._api_url)

    # -- the service's own description of itself -----------------------------

    def variant_metadata(self) -> dict[str, Any]:
        """What the service says about the variant it is serving.

        Two of these fields exist so a client does not have to describe the
        quantiles in its own words:

        * ``quantile_basis``  -- ``"vincent_average_over_8_checkpoints"``
        * ``n_members_means`` -- ``"weather ensemble member count, not a
          quantile member count"``

        They are returned for the UI to render **verbatim**. A paraphrase in the
        dashboard is a second copy of the truth and drifts the first time the
        service changes its basis.

        Measured on the live service 2026-12-15: ``/basins/`` and the bulk
        ``/latest/?summary=true`` both carry the ``variant`` block but **not**
        ``n_members_means``, which appears only on a per-basin ``/latest/``. So
        one basin is probed for it. Both calls are small (``limit=1``) and the
        result is cached for an hour, because this changes when the model
        version changes, not when a run is issued.

        Returns ``{}`` on any failure and does **not** cache that: the caller is
        expected to say the service is reporting nothing rather than substitute
        wording of its own.
        """
        if not self._api_url:
            return {}

        now = time.time()
        if (
            self._variant_cache is not None
            and now - self._variant_cache_time < self._variant_cache_ttl
        ):
            return self._variant_cache

        try:
            resp = self._session.get(
                f"{self._api_url}{_API_PREFIX}/basins/",
                params={"limit": 1},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            payload = resp.json() or {}
            meta: dict[str, Any] = dict(payload.get("variant") or {})

            basins = payload.get("basins") or []
            basin_key = (basins[0] or {}).get("basin_key") if basins else None
            if basin_key:
                latest = self._session.get(
                    f"{self._api_url}{_API_PREFIX}/basins/{basin_key}/latest/",
                    timeout=_TIMEOUT,
                )
                latest.raise_for_status()
                body = latest.json() or {}
                for field in ("quantile_basis", "n_members_means",
                              "prediction_kind"):
                    if body.get(field):
                        meta[field] = body[field]
        except Exception as exc:
            logger.warning(
                "EnsembleForecastAdapter variant metadata failed: %s", exc)
            return {}

        if not meta:
            logger.warning(
                "EnsembleForecastAdapter: the service reported no variant "
                "metadata; the UI will say so rather than describe the "
                "quantiles in its own words")
            return {}

        self._variant_cache = meta
        self._variant_cache_time = now
        return meta

    # -- the basin registry ---------------------------------------------------

    def basins(self) -> list[dict[str, Any]]:
        """Return the Product A basin registry, cached in-process for 1 hour.

        Returns ``[]`` on failure, and does **not** cache that failure -- caching
        an empty registry would black-hole every basin for an hour.
        """
        if not self._api_url:
            return []

        now = time.time()
        if (
            self._registry_cache is not None
            and now - self._registry_cache_time < self._registry_cache_ttl
        ):
            return self._registry_cache

        url = f"{self._api_url}{_API_PREFIX}/basins/"
        collected: list[dict[str, Any]] = []
        offset = 0
        try:
            for _ in range(_MAX_PAGES):
                resp = self._session.get(
                    url,
                    params={"limit": _PAGE_SIZE, "offset": offset},
                    timeout=_TIMEOUT,
                )
                resp.raise_for_status()
                payload = resp.json() or {}
                page = payload.get("basins") or []
                if not page:
                    break
                collected.extend(page)
                total = payload.get("count")
                if not isinstance(total, int) or len(collected) >= total:
                    break
                offset += len(page)
            else:
                logger.warning(
                    "EnsembleForecastAdapter: basin registry paging hit the "
                    "%d-page cap at %d basins; list may be truncated",
                    _MAX_PAGES,
                    len(collected),
                )
        except Exception as exc:
            logger.warning("EnsembleForecastAdapter basin registry failed: %s", exc)
            return []

        if not collected:
            logger.warning("EnsembleForecastAdapter: basin registry came back empty")
            return []

        self._registry_cache = collected
        self._registry_cache_time = now
        self._identity_index = None
        return collected

    def _basin_index(self) -> BasinIdentityIndex | None:
        """A registry-only identity index (no DataOps side), for key lookup."""
        registry = self.basins()
        if not registry:
            return None
        if self._identity_index is None:
            self._identity_index = BasinIdentityIndex(registry, {})
        return self._identity_index

    def identity_index(
        self, dataops_stations: Mapping[str, Iterable[str]]
    ) -> BasinIdentityIndex:
        """Resolve the registry against a DataOps ``{agency: [codes]}`` mapping."""
        return BasinIdentityIndex(self.basins(), dataops_stations)

    def station_usgs_ids(self) -> set[str]:
        """Every gauge code Product A covers -- the map-layer filter set.

        Matches the ``station_usgs_ids()`` name the other adapters expose, but
        sourced from the API rather than ``resid_cast_stations.json``, so it is
        the full 512-basin domain rather than 37 stations.
        """
        registry = self.basins()
        if not registry:
            return set()
        return {
            str(b["agency_code"]) for b in registry if b.get("agency_code")
        }

    # -- the bulk current-forecast summary (the map layer) --------------------

    def latest_summary(self) -> list[dict[str, Any]]:
        """Every basin's current run in one request, cached in-process.

        ``GET /latest/?units=cfs&summary=true`` returns all 512 basins in 97 KB
        as ``{basin_key, issue_date, age_days, stale, stale_reason, status,
        summary_lead, area_km2_used, mean_cfs}``. Colouring 512 map points is
        one request, not 512.

        ``?units=cfs`` for the same reason as the per-basin call: the server
        converts with the *run's own* ``area_km2_used``, which is a per-run
        snapshot. A client converting locally against the current registry area
        would silently rewrite historical runs whenever the registry changes,
        because it cannot know what area a past run was produced against.

        Returns ``[]`` on failure and does **not** cache that failure -- caching
        an empty summary would black-hole the whole map layer for the TTL.
        """
        if not self._api_url:
            return []

        now = time.time()
        if (
            self._summary_cache is not None
            and now - self._summary_cache_time < self._summary_cache_ttl
        ):
            return self._summary_cache

        url = f"{self._api_url}{_API_PREFIX}/latest/"
        try:
            resp = self._session.get(
                url,
                params={"units": "cfs", "summary": "true"},
                timeout=_SUMMARY_TIMEOUT,
            )
            resp.raise_for_status()
            payload = resp.json() or {}
        except Exception as exc:
            logger.warning("EnsembleForecastAdapter latest summary failed: %s", exc)
            return []

        basins = payload.get("basins") or []
        if not basins:
            logger.warning("EnsembleForecastAdapter: latest summary came back empty")
            return []

        # This endpoint is not paginated and ignores ?limit, so a short body
        # cannot be paged around -- it has to be said out loud. The /basins/
        # route returns 500 of 512 with a 200 OK, and the same silent shortfall
        # here would drop basins off the map with nothing reported.
        total = payload.get("count")
        if isinstance(total, int) and len(basins) < total:
            logger.warning(
                "EnsembleForecastAdapter: latest summary returned %d of %d "
                "basins it reports; %d basins will have no map coverage",
                len(basins), total, total - len(basins),
            )

        units = payload.get("units")
        if units != "cfs":
            logger.warning(
                "EnsembleForecastAdapter: latest summary returned units=%r, "
                "expected 'cfs'; dropping rather than mislabelling values",
                units,
            )
            return []

        self._summary_cache = basins
        self._summary_cache_time = now
        return basins

    def forecast_site_ids(self) -> set[str]:
        """Gauge codes that have a *current, renderable* Product A forecast.

        This is the map-filter set, and it is narrower than
        :meth:`station_usgs_ids` (the registry): a basin is only offered if its
        current run has an ``issue_date``, a non-blocking status and a
        non-negative mean.

        Stale runs ARE included -- they render with their age. Hiding them is
        precisely what let a three-month-old forecast pass as current.

        ``basin_key`` -> gauge code goes through the registry, never through
        string surgery on the key: 5 of 512 keys are ``camels_`` rather than
        ``hysets_``, and that namespace has already broken one consumer.
        """
        summary = self.latest_summary()
        if not summary:
            return set()

        registry = self.basins()
        if not registry:
            logger.warning(
                "EnsembleForecastAdapter: have %d current forecasts but no basin "
                "registry to resolve their gauge codes; map layer will be empty",
                len(summary),
            )
            return set()

        code_by_key = {
            str(b.get("basin_key")): str(b.get("agency_code"))
            for b in registry
            if b.get("basin_key") and b.get("agency_code")
        }

        site_ids: set[str] = set()
        unknown_keys: list[str] = []
        negative_keys: list[str] = []
        for row in summary:
            key = str(row.get("basin_key") or "")
            if row.get("status") in _DROP_STATUSES:
                continue
            if not row.get("issue_date"):
                continue
            mean = row.get("mean_cfs")
            if isinstance(mean, (int, float)) and mean < 0:
                negative_keys.append(key)
                continue
            code = code_by_key.get(key)
            if code is None:
                unknown_keys.append(key)
                continue
            site_ids.add(code)

        if negative_keys:
            logger.warning(
                "EnsembleForecastAdapter: %d basin(s) excluded from the map -- "
                "negative mean discharge in the current run: %s",
                len(negative_keys), ", ".join(sorted(negative_keys)[:10]),
            )
        if unknown_keys:
            logger.warning(
                "EnsembleForecastAdapter: %d basin_key(s) in the current summary "
                "are absent from the basin registry: %s",
                len(unknown_keys), ", ".join(sorted(unknown_keys)[:10]),
            )
        return site_ids

    def basin_key_for_site(self, site_id: str | int, agency: str = "USGS") -> str | None:
        """Map a dashboard site id to a Product A ``basin_key``, or None."""
        index = self._basin_index()
        if index is None:
            return None
        return index.basin_key_for_site(site_id, agency=agency)

    # -- forecasts ------------------------------------------------------------

    def get_forecasts(
        self, site_id: str, num_runs: int = 1, agency: str = "USGS"
    ) -> list[dict[str, Any]]:
        """Return the current Product A run for a gauge as a single-entry list.

        ``num_runs`` is accepted for interface parity with the other adapters.
        The ``latest/`` endpoint serves one current run per basin, so this
        returns 0 or 1 entries.
        """
        if not self._api_url:
            return []

        basin_key = self.basin_key_for_site(site_id, agency=agency)
        if not basin_key:
            # Not a Product A basin -- skip the request rather than fetch a 404.
            return []

        url = f"{self._api_url}{_API_PREFIX}/basins/{basin_key}/latest/"
        try:
            resp = self._session.get(
                url, params={"units": "cfs"}, timeout=_TIMEOUT
            )
            if resp.status_code == 404:
                return []
            resp.raise_for_status()
            body = resp.json() or {}
        except Exception as exc:
            logger.warning(
                "EnsembleForecastAdapter failed for %s: %s", basin_key, exc
            )
            return []

        return self._to_run(basin_key, body)

    def _to_run(self, basin_key: str, body: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Reshape one ``latest/`` body into the shared run shape, or ``[]``."""
        status = body.get("status")
        if status in _DROP_STATUSES:
            logger.warning(
                "EnsembleForecastAdapter: dropping %s, run status=%s",
                basin_key,
                status,
            )
            return []

        leads = body.get("leads") or []
        if not leads:
            return []

        # The server renames the value keys to match the requested units. If it
        # did not honour ?units=cfs, treating depth as discharge would put
        # mm/day values on a cfs axis -- refuse instead.
        units = body.get("units")
        if units != "cfs":
            logger.warning(
                "EnsembleForecastAdapter: %s returned units=%r, expected 'cfs'; "
                "dropping run rather than mislabelling values",
                basin_key,
                units,
            )
            return []

        try:
            rows = sorted(leads, key=lambda r: r["lead"])
            frame = {
                "datetime": pd.to_datetime([r["valid_date"] for r in rows]),
                "discharge_cfs": [float(r["mean_cfs"]) for r in rows],
            }
            for q in _QUANTILES:
                frame[q] = [float(r[f"{q}_cfs"]) for r in rows]
            frame["lead"] = [int(r["lead"]) for r in rows]
            frame["n_members"] = [r.get("n_members") for r in rows]
            df = pd.DataFrame(frame)
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "EnsembleForecastAdapter: malformed leads for %s: %s",
                basin_key,
                exc,
            )
            return []

        value_cols = ["discharge_cfs", *_QUANTILES]
        if (df[value_cols] < 0).any().any():
            logger.warning(
                "EnsembleForecastAdapter: dropping run for %s -- negative "
                "discharge in the forecast (min %.4f cfs)",
                basin_key,
                float(df[value_cols].min().min()),
            )
            return []

        run = body.get("run") or {}
        return [{
            "run_date": str(run.get("issue_date") or "")[:10],
            "model_label": MODEL_LABEL,
            "model_key": (body.get("variant") or {}).get("key", "caravan_mamba_ens"),
            "source": "product_a",
            "data": df,
            # Carried through, not re-derived.
            "units": units,
            "basin": body.get("basin") or {},
            "variant": body.get("variant") or {},
            "run": run,
            "freshness": body.get("freshness") or {},
            "prediction_kind": body.get("prediction_kind"),
            "quantile_basis": body.get("quantile_basis"),
            "n_members_means": body.get("n_members_means"),
            "worst_quality_severity": body.get("worst_quality_severity"),
            "status": status,
        }]
