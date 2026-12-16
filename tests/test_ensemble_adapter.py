"""Tests for EnsembleForecastAdapter (task B1).

The HTTP layer is mocked throughout. The happy-path body is a real response
captured from the live loopback API on 2026-12-15
(tests/fixtures/product_a_latest_cfs.json), not a hand-written guess.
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
def latest_body() -> dict:
    return _load("product_a_latest_cfs.json")


def _resp(status: int = 200, body=None) -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body if body is not None else {}
    if status >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(str(status))
    else:
        r.raise_for_status.return_value = None
    return r


def _registry_envelope(basins: list[dict], limit: int = 1000) -> dict:
    return {
        "variant": {"key": "caravan_mamba_ens"},
        "count": len(basins),
        "returned": len(basins),
        "limit": limit,
        "offset": 0,
        "basins": basins,
    }


def _adapter(monkeypatch, basins, latest=None, *, status=200) -> tuple:
    """Build an adapter with a mocked session. Returns (adapter, session_mock)."""
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    monkeypatch.setenv("ENSEMBLE_CAST_API_TOKEN", "test-token")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()

    def _get(url, **kwargs):
        if "/basins/" in url and url.rstrip("/").endswith("basins"):
            return _resp(200, _registry_envelope(basins))
        return _resp(status, latest)

    session.get.side_effect = _get
    adapter._session = session
    return adapter, session


# ---------------------------------------------------------------------------
# Configuration / unavailability
# ---------------------------------------------------------------------------

def test_returns_empty_when_api_url_unset(monkeypatch):
    for var in ("ENSEMBLE_CAST_API_URL", "PRECIP_CAST_API_URL", "RESID_CAST_API_URL"):
        monkeypatch.delenv(var, raising=False)
    adapter = EnsembleForecastAdapter()
    assert adapter.get_forecasts("12092000") == []
    assert adapter.available() is False


def test_api_url_falls_back_to_precip_then_resid(monkeypatch):
    monkeypatch.delenv("ENSEMBLE_CAST_API_URL", raising=False)
    monkeypatch.delenv("PRECIP_CAST_API_URL", raising=False)
    monkeypatch.setenv("RESID_CAST_API_URL", "http://resid:8001")
    assert EnsembleForecastAdapter()._api_url == "http://resid:8001"

    monkeypatch.setenv("PRECIP_CAST_API_URL", "http://precip:8002")
    assert EnsembleForecastAdapter()._api_url == "http://precip:8002"

    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://ens:8002")
    assert EnsembleForecastAdapter()._api_url == "http://ens:8002"


def test_trailing_slash_is_stripped_from_api_url(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002/")
    assert EnsembleForecastAdapter()._api_url == "http://127.0.0.1:8002"


# ---------------------------------------------------------------------------
# Happy path, against a real captured body
# ---------------------------------------------------------------------------

def test_happy_path_returns_one_run_with_14_rows(monkeypatch, registry_basins, latest_body):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    result = adapter.get_forecasts("12092000")

    assert len(result) == 1
    run = result[0]
    assert run["model_key"] == "caravan_mamba_ens"
    assert run["source"] == "product_a"
    assert run["model_label"] == "ECMWF-Mamba Ensemble"
    assert run["run_date"] == "2026-12-15"
    assert isinstance(run["data"], pd.DataFrame)
    assert len(run["data"]) == 14


def test_dataframe_carries_discharge_and_all_five_quantiles(
    monkeypatch, registry_basins, latest_body
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    df = adapter.get_forecasts("12092000")[0]["data"]
    assert list(df.columns) == [
        "datetime", "discharge_cfs", "q05", "q25", "q50", "q75", "q95",
        "lead", "n_members",
    ]
    assert pd.api.types.is_datetime64_any_dtype(df["datetime"])
    assert df["discharge_cfs"].notna().all()
    for q in ("q05", "q25", "q50", "q75", "q95"):
        assert df[q].notna().all()


def test_quantiles_are_monotonic_in_the_real_body(monkeypatch, registry_basins, latest_body):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    df = adapter.get_forecasts("12092000")[0]["data"]
    assert (df["q05"] <= df["q25"]).all()
    assert (df["q25"] <= df["q50"]).all()
    assert (df["q50"] <= df["q75"]).all()
    assert (df["q75"] <= df["q95"]).all()


def test_discharge_cfs_is_the_mean_not_the_median(monkeypatch, registry_basins, latest_body):
    """mean_cfs and q50_cfs differ -- the quantiles are a Vincent average."""
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    df = adapter.get_forecasts("12092000")[0]["data"]
    expected = [lead["mean_cfs"] for lead in latest_body["leads"]]
    assert df["discharge_cfs"].tolist() == pytest.approx(expected)
    assert df["discharge_cfs"].tolist() != pytest.approx(df["q50"].tolist())


# ---------------------------------------------------------------------------
# units=cfs is requested server-side and never re-derived here
# ---------------------------------------------------------------------------

def test_requests_units_cfs_explicitly(monkeypatch, registry_basins, latest_body):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.get_forecasts("12092000")
    forecast_calls = [c for c in session.get.call_args_list if "/latest/" in c.args[0]]
    assert len(forecast_calls) == 1
    assert forecast_calls[0].kwargs["params"]["units"] == "cfs"


def test_units_echoed_by_the_server_are_carried_through(
    monkeypatch, registry_basins, latest_body
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    assert adapter.get_forecasts("12092000")[0]["units"] == "cfs"


def test_values_are_passed_through_unscaled(monkeypatch, registry_basins, latest_body):
    """No area arithmetic here: the server already converted using the RUN's
    area_km2_used, which can differ from the registry area by up to 26%."""
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    df = adapter.get_forecasts("12092000")[0]["data"]
    assert df["q95"].tolist() == pytest.approx(
        [lead["q95_cfs"] for lead in latest_body["leads"]]
    )


def test_run_is_rejected_if_the_server_did_not_honour_units_cfs(
    monkeypatch, registry_basins, latest_body, caplog
):
    """If the response comes back in mm_day the keys are mean_mm_day etc.

    Silently treating those as cfs would put depth values on a discharge axis.
    """
    body = json.loads(json.dumps(latest_body))
    body["units"] = "mm_day"
    for lead in body["leads"]:
        for q in ("mean", "q05", "q25", "q50", "q75", "q95"):
            lead[f"{q}_mm_day"] = lead.pop(f"{q}_cfs")
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    with caplog.at_level(logging.WARNING, logger="resid_cast.ensemble_forecast_adapter"):
        assert adapter.get_forecasts("12092000") == []
    # Must be rejected AS A UNIT MISMATCH, not incidentally as malformed leads --
    # otherwise the operator cannot tell a unit bug from a schema bug.
    assert any(
        "units" in r.getMessage() for r in caplog.records
    ), f"expected a units warning, got {[r.getMessage() for r in caplog.records]}"


def test_units_guard_fires_even_when_the_cfs_keys_are_present(
    monkeypatch, registry_basins, latest_body, caplog
):
    """Isolates the units check from the malformed-leads KeyError handler.

    The body declares mm_day but keeps *_cfs key names, so parsing would
    SUCCEED. Only the explicit units check can reject this. Without this case
    the test above passes on the KeyError handler instead, and disabling the
    units check goes undetected.
    """
    body = json.loads(json.dumps(latest_body))
    body["units"] = "mm_day"          # keys deliberately left as *_cfs
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    with caplog.at_level(logging.WARNING, logger="resid_cast.ensemble_forecast_adapter"):
        result = adapter.get_forecasts("12092000")
    assert result == [], "a mm_day-declared run must not be served as cfs"
    assert any("units" in r.getMessage() for r in caplog.records)


def test_missing_units_field_is_rejected(monkeypatch, registry_basins, latest_body):
    body = json.loads(json.dumps(latest_body))
    body.pop("units")
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    assert adapter.get_forecasts("12092000") == []


# ---------------------------------------------------------------------------
# Self-documenting metadata surfaced, not re-derived
# ---------------------------------------------------------------------------

def test_quantile_basis_and_n_members_means_are_surfaced(
    monkeypatch, registry_basins, latest_body
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    run = adapter.get_forecasts("12092000")[0]
    assert run["quantile_basis"] == "vincent_average_over_8_checkpoints"
    assert run["n_members_means"] == (
        "weather ensemble member count, not a quantile member count"
    )
    assert run["prediction_kind"] == "quantile_vincent"


def test_adapter_does_not_invent_a_member_count_from_the_quantiles(
    monkeypatch, registry_basins, latest_body
):
    """The five quantiles are NOT five members. n_members describes the
    50-member weather ensemble and must be reported as the server gave it."""
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    run = adapter.get_forecasts("12092000")[0]
    assert set(run["data"]["n_members"]) == {50}
    assert "n_quantiles" not in run
    assert "spread" not in run["data"].columns
    assert "ensemble_spread" not in run


def test_run_and_freshness_blocks_are_carried_through(
    monkeypatch, registry_basins, latest_body
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body)
    run = adapter.get_forecasts("12092000")[0]
    assert run["run"]["area_km2_used"] == latest_body["run"]["area_km2_used"]
    assert run["run"]["issue_date"] == "2026-12-15"
    assert run["freshness"]["stale"] is False
    assert run["freshness"]["stale_threshold_days"] == 2
    assert run["basin"]["basin_key"] == "hysets_12092000"


# ---------------------------------------------------------------------------
# Staleness: rendered, not dropped
# ---------------------------------------------------------------------------

def test_stale_run_is_returned_with_freshness_intact(
    monkeypatch, registry_basins, latest_body
):
    body = json.loads(json.dumps(latest_body))
    body["freshness"].update(
        {"stale": True, "age_days": 5, "stale_reason": "no run for 5 days"}
    )
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    result = adapter.get_forecasts("12092000")

    assert len(result) == 1, "stale runs are rendered, not dropped"
    assert result[0]["freshness"]["stale"] is True
    assert result[0]["freshness"]["age_days"] == 5
    assert result[0]["freshness"]["stale_reason"] == "no run for 5 days"
    assert len(result[0]["data"]) == 14


def test_blocking_status_is_dropped(monkeypatch, registry_basins, latest_body):
    body = json.loads(json.dumps(latest_body))
    body["status"] = "blocking"
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    assert adapter.get_forecasts("12092000") == []


def test_informational_and_warning_severities_are_kept(
    monkeypatch, registry_basins, latest_body
):
    body = json.loads(json.dumps(latest_body))
    body["worst_quality_severity"] = "warning"
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    result = adapter.get_forecasts("12092000")
    assert len(result) == 1
    assert result[0]["worst_quality_severity"] == "warning"


# ---------------------------------------------------------------------------
# Negative-discharge guard (forecast-only; see ARCHITECTURE.md §5)
# ---------------------------------------------------------------------------

def test_negative_mean_drops_the_run_and_logs_a_warning(
    monkeypatch, registry_basins, latest_body, caplog
):
    body = json.loads(json.dumps(latest_body))
    body["leads"][3]["mean_cfs"] = -12.5
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    with caplog.at_level(logging.WARNING, logger="resid_cast.ensemble_forecast_adapter"):
        result = adapter.get_forecasts("12092000")

    assert result == []
    assert any(
        r.levelno == logging.WARNING and "hysets_12092000" in r.getMessage()
        for r in caplog.records
    ), f"expected a WARNING naming the basin, got {[r.getMessage() for r in caplog.records]}"


def test_negative_quantile_also_drops_the_run(
    monkeypatch, registry_basins, latest_body, caplog
):
    body = json.loads(json.dumps(latest_body))
    body["leads"][0]["q05_cfs"] = -0.001
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    with caplog.at_level(logging.WARNING, logger="resid_cast.ensemble_forecast_adapter"):
        assert adapter.get_forecasts("12092000") == []
    assert any("hysets_12092000" in r.getMessage() for r in caplog.records)


def test_zero_discharge_is_kept(monkeypatch, registry_basins, latest_body):
    """Zero flow is physically real for an intermittent stream; only
    negatives indicate a broken run."""
    body = json.loads(json.dumps(latest_body))
    for q in ("mean", "q05", "q25", "q50", "q75", "q95"):
        body["leads"][0][f"{q}_cfs"] = 0.0
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    result = adapter.get_forecasts("12092000")
    assert len(result) == 1
    assert result[0]["data"]["discharge_cfs"].iloc[0] == 0.0


# ---------------------------------------------------------------------------
# Failure modes -- all return []
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", [404, 500, 503])
def test_http_error_statuses_return_empty(
    monkeypatch, registry_basins, latest_body, status
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body, status=status)
    assert adapter.get_forecasts("12092000") == []


def test_401_returns_empty_and_logs_a_warning(
    monkeypatch, registry_basins, latest_body, caplog
):
    adapter, _ = _adapter(monkeypatch, registry_basins, latest_body, status=401)
    with caplog.at_level(logging.WARNING, logger="resid_cast.ensemble_forecast_adapter"):
        assert adapter.get_forecasts("12092000") == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.parametrize("exc", [
    requests.exceptions.Timeout("timed out"),
    requests.exceptions.ConnectionError("connection refused"),
    ValueError("not json"),
])
def test_transport_exceptions_return_empty(monkeypatch, registry_basins, exc):
    adapter, session = _adapter(monkeypatch, registry_basins, None)

    def _get(url, **kwargs):
        if url.rstrip("/").endswith("basins"):
            return _resp(200, _registry_envelope(registry_basins))
        raise exc

    session.get.side_effect = _get
    assert adapter.get_forecasts("12092000") == []


def test_empty_leads_list_returns_empty(monkeypatch, registry_basins, latest_body):
    body = json.loads(json.dumps(latest_body))
    body["leads"] = []
    adapter, _ = _adapter(monkeypatch, registry_basins, body)
    assert adapter.get_forecasts("12092000") == []


def test_registry_failure_returns_empty_without_a_forecast_call(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()
    session.get.side_effect = requests.exceptions.ConnectionError("refused")
    adapter._session = session
    assert adapter.get_forecasts("12092000") == []


# ---------------------------------------------------------------------------
# Basin resolution short-circuits the HTTP call
# ---------------------------------------------------------------------------

def test_site_id_resolves_to_basin_key_in_the_request_url(
    monkeypatch, registry_basins, latest_body
):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.get_forecasts("12092000")
    urls = [c.args[0] for c in session.get.call_args_list]
    assert any("/basins/hysets_12092000/latest/" in u for u in urls)


def test_camels_site_id_uses_its_camels_basin_key(
    monkeypatch, registry_basins, latest_body
):
    """Guards against `"hysets_" + site_id` concatenation."""
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.get_forecasts("12381400")
    urls = [c.args[0] for c in session.get.call_args_list]
    assert any("/basins/camels_12381400/latest/" in u for u in urls)
    assert not any("hysets_12381400" in u for u in urls)


def test_unknown_site_id_returns_empty_without_a_forecast_request(
    monkeypatch, registry_basins, latest_body
):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    assert adapter.get_forecasts("99999999") == []
    forecast_calls = [c for c in session.get.call_args_list if "/latest/" in c.args[0]]
    assert forecast_calls == [], "no HTTP forecast call should be made"


# ---------------------------------------------------------------------------
# Registry pagination -- the live default limit is 500 against a count of 512
# ---------------------------------------------------------------------------

def test_registry_pagination_collects_all_512_basins(monkeypatch, registry_basins):
    """A single default-limit page returns 500 of 512. The adapter must follow
    `count` or the last 12 basins silently have no forecasts."""
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()
    pages = []

    def _get(url, **kwargs):
        offset = int(kwargs.get("params", {}).get("offset", 0))
        limit = int(kwargs.get("params", {}).get("limit", 500))
        page = registry_basins[offset:offset + min(limit, 500)]
        pages.append((offset, len(page)))
        return _resp(200, {
            "count": len(registry_basins), "returned": len(page),
            "limit": min(limit, 500), "offset": offset, "basins": page,
        })

    session.get.side_effect = _get
    adapter._session = session

    assert len(adapter.basins()) == 512
    assert sum(n for _, n in pages) == 512
    assert len(pages) >= 2, "a server capping limit at 500 forces a second page"


def test_pagination_terminates_on_an_empty_page(monkeypatch, registry_basins):
    """A server that reports a count it cannot deliver must not loop forever."""
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()
    calls = []

    def _get(url, **kwargs):
        calls.append(url)
        offset = int(kwargs.get("params", {}).get("offset", 0))
        page = registry_basins[:10] if offset == 0 else []
        return _resp(200, {
            "count": 9999, "returned": len(page), "limit": 500,
            "offset": offset, "basins": page,
        })

    session.get.side_effect = _get
    adapter._session = session

    assert len(adapter.basins()) == 10
    assert len(calls) < 25, "must stop, not spin"


# ---------------------------------------------------------------------------
# Registry caching -- TTL 3600 s, in-process
# ---------------------------------------------------------------------------

def test_registry_is_fetched_once_across_two_get_forecasts_calls(
    monkeypatch, registry_basins, latest_body
):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.get_forecasts("12092000")
    adapter.get_forecasts("12092000")

    registry_calls = [
        c for c in session.get.call_args_list
        if c.args[0].rstrip("/").endswith("basins")
    ]
    assert len(registry_calls) == 1, f"registry fetched {len(registry_calls)}x"
    forecast_calls = [c for c in session.get.call_args_list if "/latest/" in c.args[0]]
    assert len(forecast_calls) == 2, "forecasts themselves are not cached"


def test_registry_is_refetched_after_the_ttl_expires(
    monkeypatch, registry_basins, latest_body
):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.basins()
    adapter._registry_cache_time -= (adapter._registry_cache_ttl + 1)
    adapter.basins()

    registry_calls = [
        c for c in session.get.call_args_list
        if c.args[0].rstrip("/").endswith("basins")
    ]
    assert len(registry_calls) == 2


def test_registry_cache_ttl_is_3600_seconds(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    assert EnsembleForecastAdapter()._registry_cache_ttl == 3600


def test_a_failed_registry_fetch_is_not_cached(monkeypatch, registry_basins):
    """Caching an empty registry would black-hole every basin for an hour."""
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()
    state = {"fail": True}

    def _get(url, **kwargs):
        if state["fail"]:
            raise requests.exceptions.ConnectionError("refused")
        return _resp(200, _registry_envelope(registry_basins))

    session.get.side_effect = _get
    adapter._session = session

    assert adapter.basins() == []
    state["fail"] = False
    assert len(adapter.basins()) == 512, "the failure must not have been cached"


# ---------------------------------------------------------------------------
# Session / transport conventions
# ---------------------------------------------------------------------------

def test_uses_a_requests_session_with_a_bearer_header(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    monkeypatch.setenv("ENSEMBLE_CAST_API_TOKEN", "super-secret")
    adapter = EnsembleForecastAdapter()
    assert isinstance(adapter._session, requests.Session)
    assert adapter._session.headers["Authorization"] == "Bearer super-secret"


def test_every_request_passes_an_explicit_timeout(
    monkeypatch, registry_basins, latest_body
):
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    adapter.get_forecasts("12092000")
    assert session.get.call_args_list
    for call in session.get.call_args_list:
        assert call.kwargs.get("timeout") == 10, f"no timeout on {call.args[0]}"


def test_token_falls_back_to_resid_cast_api_token(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    monkeypatch.delenv("ENSEMBLE_CAST_API_TOKEN", raising=False)
    monkeypatch.setenv("RESID_CAST_API_TOKEN", "fallback-token")
    adapter = EnsembleForecastAdapter()
    assert adapter._session.headers["Authorization"] == "Bearer fallback-token"


# ---------------------------------------------------------------------------
# Map-layer availability
# ---------------------------------------------------------------------------

def test_station_usgs_ids_returns_the_full_product_a_domain(
    monkeypatch, registry_basins
):
    """512 basins, not the 37 in resid_cast_stations.json."""
    adapter, _ = _adapter(monkeypatch, registry_basins, None)
    ids = adapter.station_usgs_ids()
    assert len(ids) == 512
    assert "12092000" in ids
    assert "12381400" in ids


def test_station_usgs_ids_is_empty_when_the_api_is_unreachable(monkeypatch):
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", "http://127.0.0.1:8002")
    adapter = EnsembleForecastAdapter()
    session = MagicMock()
    session.get.side_effect = requests.exceptions.ConnectionError("refused")
    adapter._session = session
    assert adapter.station_usgs_ids() == set()


def test_identity_index_is_exposed_for_the_dataops_join(monkeypatch, registry_basins):
    adapter, _ = _adapter(monkeypatch, registry_basins, None)
    idx = adapter.identity_index({"USGS": ["12092000"], "EC": [], "NOAA_RFC": []})
    assert idx.basin_key_for_site("12092000") == "hysets_12092000"
    assert len(idx.matched) == 1
