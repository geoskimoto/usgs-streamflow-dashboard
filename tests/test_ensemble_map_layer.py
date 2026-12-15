"""Product A map layer tests (task B5).

The layer this replaces renders an **empty map in production today**: prod has
``USE_RESID_CAST=true`` and zero ``ealstm_available: true`` entries, so
``get_ealstm_station_ids()`` returns an empty set and the filter falls through
to ``filtered_gauges = pd.DataFrame()``. The acceptance test for the
replacement is therefore that it renders **non-empty**, which the old one does
not -- "it looks the same as before" would miss exactly that.

Per the controller ruling the available-basin set comes from the bulk
``GET /latest/?units=cfs&summary=true`` endpoint -- 512 basins in 97 KB, one
request instead of 512 -- and never from ``config/resid_cast_stations.json``.

The HTTP layer is mocked; the summary body is a real response captured from the
live loopback API on 2026-12-15.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests

from resid_cast.ensemble_forecast_adapter import EnsembleForecastAdapter

_FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load(name: str):
    with open(_FIXTURES / name) as f:
        return json.load(f)


@pytest.fixture
def registry_basins() -> list[dict]:
    return _load("product_a_basins_512.json")["basins"]


@pytest.fixture
def summary_body() -> dict:
    return _load("product_a_latest_summary_cfs.json")


def _resp(status: int = 200, body=None) -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body if body is not None else {}
    if status >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(str(status))
    else:
        r.raise_for_status.return_value = None
    return r


def _registry_envelope(basins: list[dict]) -> dict:
    return {"count": len(basins), "returned": len(basins), "limit": 1000,
            "offset": 0, "basins": basins}


def _adapter(monkeypatch, basins, summary, *, summary_status=200,
             registry_status=200) -> tuple:
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    monkeypatch.setenv("ENSEMBLE_CAST_API_TOKEN", "test-token")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()

    def _get(url, **kwargs):
        if url.rstrip("/").endswith("/basins"):
            return _resp(registry_status, _registry_envelope(basins))
        if url.rstrip("/").endswith("/latest"):
            return _resp(summary_status, summary)
        return _resp(404, {})

    session.get.side_effect = _get
    adapter._session = session
    return adapter, session


# ---------------------------------------------------------------------------
# One bulk request, not 512
# ---------------------------------------------------------------------------

def test_latest_summary_makes_exactly_one_forecast_request(monkeypatch, registry_basins,
                                                           summary_body):
    adapter, session = _adapter(monkeypatch, registry_basins, summary_body)
    rows = adapter.latest_summary()
    assert len(rows) == summary_body["count"]
    latest_calls = [c for c in session.get.call_args_list
                    if str(c.args[0]).rstrip("/").endswith("/latest")]
    assert len(latest_calls) == 1


def test_latest_summary_asks_for_cfs_and_summary(monkeypatch, registry_basins,
                                                 summary_body):
    """?units=cfs: the server converts with the run's own area_km2_used.

    area_km2_used is a PER-RUN snapshot. Converting locally against the registry
    would silently rewrite historical runs whenever the registry changes; the
    client does not know what area a past run was produced against.
    """
    adapter, session = _adapter(monkeypatch, registry_basins, summary_body)
    adapter.latest_summary()
    call = next(c for c in session.get.call_args_list
                if str(c.args[0]).rstrip("/").endswith("/latest"))
    params = call.kwargs["params"]
    assert params["units"] == "cfs"
    assert params["summary"] in ("true", True)


def test_latest_summary_passes_an_explicit_timeout(monkeypatch, registry_basins,
                                                   summary_body):
    adapter, session = _adapter(monkeypatch, registry_basins, summary_body)
    adapter.latest_summary()
    call = next(c for c in session.get.call_args_list
                if str(c.args[0]).rstrip("/").endswith("/latest"))
    assert call.kwargs.get("timeout")


def test_latest_summary_is_cached_in_process(monkeypatch, registry_basins, summary_body):
    adapter, session = _adapter(monkeypatch, registry_basins, summary_body)
    adapter.latest_summary()
    adapter.latest_summary()
    latest_calls = [c for c in session.get.call_args_list
                    if str(c.args[0]).rstrip("/").endswith("/latest")]
    assert len(latest_calls) == 1


def test_a_failed_summary_fetch_is_not_cached(monkeypatch, registry_basins, summary_body):
    """Caching an empty summary would black-hole the whole layer for an hour."""
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body, summary_status=500)
    assert adapter.latest_summary() == []
    assert adapter._summary_cache is None


def test_latest_summary_returns_empty_when_unconfigured(monkeypatch):
    for var in ("ENSEMBLE_CAST_API_URL", "PRECIP_CAST_API_URL", "RESID_CAST_API_URL"):
        monkeypatch.delenv(var, raising=False)
    assert EnsembleForecastAdapter().latest_summary() == []


def test_a_summary_that_ignored_units_cfs_is_dropped(monkeypatch, registry_basins,
                                                     summary_body, caplog):
    """mm/day map values would look like a plausible, tiny discharge.

    This guard caught two of this module's own fixtures during development --
    exactly the "my test passed on an unrelated guard" failure mode, so it is
    pinned explicitly rather than left to be hit by accident.
    """
    wrong = dict(summary_body, units="mm_day")
    adapter, _ = _adapter(monkeypatch, registry_basins, wrong)
    with caplog.at_level(logging.WARNING):
        assert adapter.latest_summary() == []
    assert "units" in caplog.text.lower()


def test_a_short_summary_against_its_own_count_is_reported(monkeypatch, registry_basins,
                                                           summary_body, caplog):
    """The /basins/ truncation trap, one endpoint over.

    A 200 OK that quietly returns fewer basins than it claims would drop those
    basins from the map with nothing said. /latest/ ignores `limit`, so the
    shortfall cannot be paged around -- it has to be logged.
    """
    short = dict(summary_body, count=512)
    adapter, _ = _adapter(monkeypatch, registry_basins, short)
    with caplog.at_level(logging.WARNING):
        rows = adapter.latest_summary()
    assert len(rows) == len(summary_body["basins"])
    assert "512" in caplog.text


# ---------------------------------------------------------------------------
# basin_key -> site id goes through the registry
# ---------------------------------------------------------------------------

def test_forecast_site_ids_covers_every_basin_in_the_summary(monkeypatch,
                                                             registry_basins,
                                                             summary_body):
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body)
    ids = adapter.forecast_site_ids()
    assert len(ids) == len(summary_body["basins"])


def test_forecast_site_ids_resolves_camels_basins(monkeypatch, registry_basins,
                                                  summary_body):
    """basin_key is {dataset}_{agency_code} and 5 of 512 are camels_.

    Anything that assumed a 'hysets_' prefix would lose these five.
    """
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body)
    ids = adapter.forecast_site_ids()
    camels = [b["basin_key"] for b in summary_body["basins"]
              if b["basin_key"].startswith("camels_")]
    assert camels, "fixture must contain camels_ basins for this test to mean anything"
    for key in camels:
        assert key.split("_", 1)[1] in ids


def test_forecast_site_ids_is_empty_when_the_registry_is_unavailable(monkeypatch,
                                                                    registry_basins,
                                                                    summary_body,
                                                                    caplog):
    """No registry means no basin_key -> agency_code mapping.

    Guessing by stripping the prefix is how the camels_ namespace bit the
    consumer; returning nothing and saying so is the honest failure.

    The empty return alone does **not** discriminate: without the early guard
    the lookup table is simply empty, every key misses it, and the result is
    the same empty set -- but the warning becomes "512 basin_key(s) ... are
    absent from the basin registry", which reads as catastrophic data
    corruption rather than "the registry call failed". An outage and a genuine
    inconsistency between the two stores are different incidents and must not
    share a message, so the two log assertions below are load-bearing. (Same
    shape as the missing-quantile guard in the overlay: a broad downstream
    fallback makes a narrow upstream guard invisible by outcome.)
    """
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body,
                          registry_status=500)
    with caplog.at_level(logging.WARNING):
        assert adapter.forecast_site_ids() == set()
    assert "no basin registry" in caplog.text
    assert "absent from the basin registry" not in caplog.text


def test_an_empty_summary_body_is_not_cached(monkeypatch, registry_basins, caplog):
    """A 200 OK carrying zero basins must not be cached either.

    Distinct from the HTTP-failure path above: here the request succeeded, so
    without the guard the empty list is written to the cache and the whole map
    layer is black-holed for the full TTL. `latest_summary()` returns `[]`
    with or without the guard, so the cache state is what discriminates.
    """
    adapter, _ = _adapter(monkeypatch, registry_basins,
                          {"count": 0, "units": "cfs", "summary": True, "basins": []})
    with caplog.at_level(logging.WARNING):
        assert adapter.latest_summary() == []
    assert adapter._summary_cache is None
    assert "empty" in caplog.text.lower()


def test_forecast_site_ids_matches_the_registry_codes(monkeypatch, registry_basins,
                                                      summary_body):
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body)
    by_key = {b["basin_key"]: str(b["agency_code"]) for b in registry_basins}
    expected = {by_key[b["basin_key"]] for b in summary_body["basins"]}
    assert adapter.forecast_site_ids() == expected


def test_canadian_basin_codes_are_included_not_only_usgs(monkeypatch, registry_basins):
    """69 of the 512 basins are BC/WSC gauges.

    config/resid_cast_stations.json is keyed by USGS id and structurally cannot
    represent them, which is one reason the filter set comes from the API.
    """
    wsc = [b for b in registry_basins if b.get("agency") == "WSC"][:3]
    assert wsc
    summary = {"count": len(wsc), "units": "cfs", "summary": True, "basins": [
        {"basin_key": b["basin_key"], "issue_date": "2026-12-15", "age_days": 0,
         "stale": False, "stale_reason": None, "status": "ok", "summary_lead": 1,
         "area_km2_used": 100.0, "mean_cfs": 10.0}
        for b in wsc
    ]}
    adapter, _ = _adapter(monkeypatch, registry_basins, summary)
    assert adapter.forecast_site_ids() == {str(b["agency_code"]) for b in wsc}


# ---------------------------------------------------------------------------
# What must not reach the map
# ---------------------------------------------------------------------------

def _summary_of(basin_key: str, **overrides) -> dict:
    row = {"basin_key": basin_key, "issue_date": "2026-12-15", "age_days": 0,
           "stale": False, "stale_reason": None, "status": "ok",
           "summary_lead": 1, "area_km2_used": 240.347, "mean_cfs": 705.5}
    row.update(overrides)
    return {"count": 1, "units": "cfs", "summary": True, "basins": [row]}


def test_a_basin_with_no_issue_date_is_not_offered_as_having_a_forecast(
        monkeypatch, registry_basins):
    adapter, _ = _adapter(monkeypatch, registry_basins,
                          _summary_of("hysets_12092000", issue_date=None))
    assert adapter.forecast_site_ids() == set()


def test_a_blocking_status_is_excluded(monkeypatch, registry_basins):
    adapter, _ = _adapter(monkeypatch, registry_basins,
                          _summary_of("hysets_12092000", status="blocking"))
    assert adapter.forecast_site_ids() == set()


def test_a_negative_mean_is_excluded_and_logged(monkeypatch, registry_basins, caplog):
    """Product A's data is clean (0 negatives in 14,336 values) and the database
    has CHECK constraints -- but the endpoint next door has 100,504 of 106,218
    predictions negative, and a view that would happily present one as real is
    how that went unnoticed for three months.
    """
    adapter, _ = _adapter(monkeypatch, registry_basins,
                          _summary_of("hysets_12092000", mean_cfs=-50.0))
    with caplog.at_level(logging.WARNING):
        assert adapter.forecast_site_ids() == set()
    assert "negative" in caplog.text.lower()


def test_a_stale_basin_is_still_offered(monkeypatch, registry_basins):
    """Stale is rendered with its age, not hidden. Hiding it is what makes a
    three-month-old forecast invisible rather than obvious.
    """
    adapter, _ = _adapter(monkeypatch, registry_basins,
                          _summary_of("hysets_12092000", stale=True, age_days=92,
                                      stale_reason="92 days behind expected"))
    assert adapter.forecast_site_ids() == {"12092000"}


def test_an_ok_basin_is_offered(monkeypatch, registry_basins):
    """Pins that the exclusions above are not excluding everything."""
    adapter, _ = _adapter(monkeypatch, registry_basins, _summary_of("hysets_12092000"))
    assert adapter.forecast_site_ids() == {"12092000"}


def test_a_basin_key_absent_from_the_registry_is_skipped(monkeypatch, registry_basins,
                                                         caplog):
    adapter, _ = _adapter(monkeypatch, registry_basins, _summary_of("hysets_00000000"))
    with caplog.at_level(logging.WARNING):
        assert adapter.forecast_site_ids() == set()


# ---------------------------------------------------------------------------
# data_manager accessor
# ---------------------------------------------------------------------------

def _manager_with(adapter):
    from usgs_dashboard.data.data_manager import USGSDataManager
    dm = USGSDataManager.__new__(USGSDataManager)
    dm._ensemble_forecast = adapter
    return dm


def test_data_manager_exposes_the_product_a_station_ids(monkeypatch, registry_basins,
                                                        summary_body):
    adapter, _ = _adapter(monkeypatch, registry_basins, summary_body)
    assert _manager_with(adapter).get_product_a_station_ids() == adapter.forecast_site_ids()


def test_data_manager_returns_an_empty_set_when_the_adapter_raises():
    adapter = MagicMock()
    adapter.forecast_site_ids.side_effect = RuntimeError("boom")
    assert _manager_with(adapter).get_product_a_station_ids() == set()


def test_data_manager_returns_an_empty_set_when_the_adapter_is_absent():
    dm = _manager_with(None)
    assert dm.get_product_a_station_ids() == set()


def test_the_station_ids_do_not_come_from_resid_cast_stations_json(monkeypatch,
                                                                   registry_basins,
                                                                   summary_body):
    """The file is excluded from deploy.sh, has drifted between trees (dev 37
    ealstm_available vs production 0), covers 263 stations against 512 basins
    and is keyed by USGS id so it cannot hold the 69 BC basins.
    """
    adapter, session = _adapter(monkeypatch, registry_basins, summary_body)
    ids = adapter.forecast_site_ids()
    assert ids
    config_path = Path(__file__).resolve().parent.parent / "config" / "resid_cast_stations.json"
    with open(config_path) as f:
        legacy = json.load(f)
    legacy_available = {k for k, v in legacy.items() if v.get("ealstm_available")}
    assert ids != legacy_available


# ---------------------------------------------------------------------------
# The map filter itself
# ---------------------------------------------------------------------------

def _gauges() -> pd.DataFrame:
    return pd.DataFrame({
        "site_id": ["12092000", "12381400", "99999999"],
        "station_name": ["PUYALLUP", "CAMELS ONE", "NOT IN PRODUCT A"],
        "latitude": [46.9, 47.9, 45.0],
        "longitude": [-122.0, -116.0, -120.0],
    })


def test_filter_narrows_to_exactly_the_matched_basins():
    import app as app_module
    out = app_module.apply_product_a_filter(_gauges(), {"12092000", "12381400"})
    assert set(out["site_id"]) == {"12092000", "12381400"}


def test_filter_with_an_empty_set_narrows_to_nothing():
    """An empty set must NOT pass everything through.

    It is also the state production is in right now for the layer this
    replaces: zero ealstm_available entries, so the EA-LSTM toggle empties the
    map. The replacement has to be verified non-empty separately -- see
    test_forecast_site_ids_covers_every_basin_in_the_summary.
    """
    import app as app_module
    assert len(app_module.apply_product_a_filter(_gauges(), set())) == 0


def test_filter_keeps_the_gauge_columns_intact():
    import app as app_module
    out = app_module.apply_product_a_filter(_gauges(), {"12092000"})
    assert list(out.columns) == list(_gauges().columns)


def test_the_ealstm_filter_is_gone():
    """Superseded, not repaired. Its id must not linger in the layout or the
    map callback, or a dead toggle keeps shipping.
    """
    import app as app_module
    import inspect
    src = inspect.getsource(app_module.update_map_with_simplified_filters)
    assert "ealstm" not in src
    assert "product_a" in src


def test_the_filter_panel_offers_product_a_and_not_ealstm():
    from usgs_dashboard.components.filter_panel import SimplifiedFilterPanel

    def _ids(node, acc):
        if node is None or isinstance(node, (str, int, float, bool, dict)):
            return acc
        if isinstance(node, (list, tuple)):
            for item in node:
                _ids(item, acc)
            return acc
        cid = getattr(node, "id", None)
        if isinstance(cid, str):
            acc.add(cid)
        _ids(getattr(node, "children", None), acc)
        return acc

    ids = _ids(SimplifiedFilterPanel().create_filter_panel(), set())
    assert "product-a-filter" in ids
    assert "ealstm-filter" not in ids
