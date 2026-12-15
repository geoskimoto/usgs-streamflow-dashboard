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
_API_PREFIX = "/api/v1/ensemble-forecasts"

#: The live service caps ``limit`` at 500 while ``count`` is 512, so a single
#: default page silently omits 12 basins. Paging is mandatory, not an optimisation.
_PAGE_SIZE = 500
_MAX_PAGES = 20

#: Run statuses that must not reach the screen. "stale" is NOT one of them.
_DROP_STATUSES = {"blocking"}

_QUANTILES = ("q05", "q25", "q50", "q75", "q95")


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

    # -- configuration --------------------------------------------------------

    def available(self) -> bool:
        """True when the adapter is configured enough to try a request."""
        return bool(self._api_url)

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
            "model_label": "Product A Ensemble",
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
