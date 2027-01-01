"""N7: NOAA forecasts a peak stage without a flow, and the "If the river reaches N ft:" wording
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md).

The manager runs its real __init__ with mocked adapters; NOAA is always patched, so no network.
The plan doesn't quote the warning, so it is recognised as a sentence naming NWRFC and the peak.
"""
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.flood_helpers import NO_FORECAST_TIME, noaa_gauge
from tests.test_flood_levels_data import (  # noqa: F401  (fixtures)
    KEYS, fetch, gauges, mgr, new_manager)
from tests.test_flood_levels_panel import IMPACTS, NOTHING, build, info, panel_of, side, text  # noqa: F401
from tests.test_flood_levels_plot import SITE, cache_dir, level, run_callback  # noqa: F401

ABSENT = object()
MISSING = [-999, -9999, None, ABSENT]
MISSING_IDS = ["-999", "-9999", "None", "absent"]


@pytest.fixture(autouse=True)
def no_network(monkeypatch, fetch):  # noqa: F811
    """`fetch` patches the levels; this patches the 15-minute list until `gauges` replaces it."""
    from usgs_dashboard.data import nwps_client
    monkeypatch.setattr(nwps_client, "fetch_gauges", MagicMock(side_effect=RuntimeError("no network")))


def peak(secondary=-999, stage=17.98, category="moderate", lid="AAAA1"):
    """A list item whose forecast peak has the given flow; the observed side has both values."""
    item = noaa_gauge(lid, "action", category)
    forecast = item["status"]["forecast"]
    forecast["primary"] = stage
    if secondary is ABSENT:
        del forecast["secondary"]
    else:
        forecast["secondary"] = secondary
    return item


def later(hours):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


# ------------------------------------------------------------------ the flag
@pytest.mark.parametrize("secondary", MISSING, ids=MISSING_IDS)
def test_n7_stage_without_a_flow_is_reported(mgr, gauges, secondary):  # noqa: F811
    gauges(mgr, noaa_gauge("CCCC1"), peak(secondary))
    assert mgr.flood_peak_flow_missing("1") is True
    assert mgr.flood_peak_flow_missing("3") is False         # its own forecast has a flow


@pytest.mark.parametrize("secondary", [0.01, 3.11, 250])
def test_n7_stage_with_a_flow_is_not_reported(mgr, gauges, secondary):  # noqa: F811
    gauges(mgr, peak(secondary))
    assert mgr.flood_peak_flow_missing("1") is False


@pytest.mark.parametrize("stage", [-999, -9999, None])
def test_n7_no_stage_either_is_not_reported(mgr, gauges, stage):  # noqa: F811
    gauges(mgr, peak(-999, stage=stage))
    assert mgr.flood_peak_flow_missing("1") is False


def test_n7_only_the_forecast_side_counts(mgr, gauges):  # noqa: F811
    item = peak(3.11)
    item["status"]["observed"]["secondary"] = -999
    gauges(mgr, item)
    assert mgr.flood_peak_flow_missing("1") is False


@pytest.mark.parametrize("stage", [17.98, -999])
def test_n7_forecast_not_current(mgr, gauges, stage):  # noqa: F811
    item = peak(-999, stage=stage, category="fcst_not_current")
    item["status"]["forecast"]["validTime"] = NO_FORECAST_TIME
    gauges(mgr, item)
    assert mgr.flood_peak_flow_missing("1") is False


def test_n7_waiting_for_the_first_list(mgr):  # noqa: F811
    assert mgr.flood_peak_flow_missing("1") is False


@pytest.mark.parametrize("hours,expected", [(0.5, True), (2, True), (2.9, True), (3.1, False), (48, False)])
def test_n7_list_expires_after_three_hours(mgr, gauges, hours, expected):  # noqa: F811
    gauges(mgr, peak())
    assert mgr.flood_peak_flow_missing("1", now=later(hours)) is expected


@pytest.mark.parametrize("site", ["nope", "", None])
def test_n7_unknown_gauge(mgr, gauges, site):  # noqa: F811
    gauges(mgr, peak())
    assert mgr.flood_peak_flow_missing(site) is False


def test_n7_gauge_missing_from_the_list(mgr, gauges):  # noqa: F811
    gauges(mgr, peak(lid="CCCC1"))
    assert mgr.flood_peak_flow_missing("1") is False


@pytest.mark.parametrize("gauge_map", [None, {}, {"1": None}, {"1": {}}, {"1": "text"}])
def test_n7_bad_gauge_map(mgr, gauges, gauge_map):  # noqa: F811
    gauges(mgr, peak())
    mgr._flood_gauge_map = gauge_map
    assert mgr.flood_peak_flow_missing("1") is False


@pytest.mark.parametrize("items", [
    [None], ["text"], [{"lid": "AAAA1"}], [{"lid": "AAAA1", "status": None}],
    [{"lid": "AAAA1", "status": "broken"}], [{"lid": "AAAA1", "status": {"forecast": []}}],
    [{"lid": "AAAA1", "status": {"forecast": None}}], [{"lid": "AAAA1", "status": {"forecast": {}}}],
    [peak(-999, stage="x")]])
def test_n7_malformed_list(mgr, gauges, items):  # noqa: F811
    gauges(mgr, *items)
    assert mgr.flood_peak_flow_missing("1") is False


JUNK = st.recursive(
    st.none() | st.booleans() | st.integers(-10000, 10000) | st.floats() | st.text(max_size=5),
    lambda inner: st.lists(inner, max_size=2) | st.dictionaries(st.text(max_size=5), inner, max_size=2),
    max_leaves=4)


@settings(max_examples=60, deadline=None, derandomize=True,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(values=st.fixed_dictionaries({}, optional={
    key: JUNK for key in ("primary", "primaryUnit", "secondary", "secondaryUnit", "floodCategory", "validTime")}))
def test_n7_never_raises(mgr, values):  # noqa: F811
    from usgs_dashboard.data import nwps_client
    item = peak()
    item["status"]["forecast"].update(values)
    nwps_client.fetch_gauges = MagicMock(return_value=[item])     # undone by no_network's monkeypatch
    mgr.refresh_flood_status()
    assert mgr.flood_peak_flow_missing("1") in (True, False)


def test_n7_get_flood_levels_is_unchanged(mgr, gauges):  # noqa: F811
    gauges(mgr, peak())
    out = mgr.get_flood_levels("1")
    assert set(out) == KEYS
    assert set(out["forecast"]) == {"class", "stage_ft", "time"}
    assert out["forecast"]["stage_ft"] == 17.98


# ------------------------------------------------------------------ the panel
def warns(component):
    return bool(re.search(r"NWRFC[^.]*peak|peak[^.]*NWRFC", text(component), re.IGNORECASE))


def flood_info():
    return info(level("minor", 500), now=side("none", 9.5), forecast=side("moderate", 17.98))


def test_n7_panel_warns_with_the_flag(build):  # noqa: F811
    panel = build(flood_info(), peak_flow_missing=True)
    assert panel.id == "flood-levels-panel"
    assert warns(panel)
    assert "Minor flood" in text(panel) and "17.98" in text(panel)


@pytest.mark.parametrize("kwargs", [{}, {"peak_flow_missing": False}])
def test_n7_panel_is_silent_without_the_flag(build, kwargs):  # noqa: F811
    assert "NWRFC" not in text(build(flood_info(), **kwargs))


# ------------------------------------------------------------------ "If the river reaches N ft:"
def lead(stage, reached):
    start = "At" if reached else "If the river reaches"
    return rf"{start} {stage}(\.0+)? ft:"


def test_n7_wording_for_a_stage_above_now_and_the_forecast(build):  # noqa: F811
    out = text(build(info(level("minor", 500), impacts=IMPACTS, now=side("none", 3.5),
                          forecast=side("none", 4.5))))
    assert re.search(lead(14, False) + r"\s*Banks are full\.", out)
    assert not re.search(lead(14, True), out)


@pytest.mark.parametrize("now,forecast", [(15, 3.5), (3.5, 15), (14, 3.5), (3.5, 14)])
def test_n7_wording_for_a_stage_reached_by_either(build, now, forecast):  # noqa: F811
    out = text(build(info(level("minor", 500), impacts=IMPACTS, now=side("none", now),
                          forecast=side("none", forecast))))
    assert re.search(lead(14, True) + r"\s*Banks are full\.", out)
    assert "If the river reaches" not in out


@settings(max_examples=60, deadline=None, derandomize=True,
          suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(stage=st.integers(1, 60), now=st.none() | st.integers(1, 60), forecast=st.integers(1, 60))
def test_n7_wording_follows_the_higher_of_the_two(build, stage, now, forecast):  # noqa: F811
    out = text(build(info(level("minor", 500), impacts=[{"stage": stage, "statement": "Roads flood."}],
                          now=NOTHING if now is None else side("none", now),
                          forecast=side("none", forecast))))
    reached = max(now or 0, forecast) >= stage
    assert re.search(lead(stage, reached), out)
    assert not re.search(lead(stage, not reached), out)


# ------------------------------------------------------------------ the plot callback
@pytest.mark.parametrize("mode", ["current", "all"])
@pytest.mark.parametrize("missing", [True, False])
def test_n7_callback_shows_the_warning(cache_dir, mode, missing):  # noqa: F811
    children, dm = run_callback(flood_info(), mode=mode, dm_changes={"flood_peak_flow_missing": missing})
    assert warns(panel_of(children)) is missing
    assert dm.flood_peak_flow_missing.call_args.args[0] == SITE


def test_n7_callback_follows_the_flag_on_a_cached_plot(cache_dir):  # noqa: F811
    run_callback(flood_info(), dm_changes={"flood_peak_flow_missing": False})
    children, dm = run_callback(flood_info(), dm_changes={"flood_peak_flow_missing": True})
    assert dm.cache_meta["cached"] is True
    assert warns(panel_of(children))


def test_n7_callback_warns_with_the_lines_switched_off(cache_dir):  # noqa: F811
    children, _ = run_callback(flood_info(), flood_levels_option=[],
                               dm_changes={"flood_peak_flow_missing": True})
    assert warns(panel_of(children))
