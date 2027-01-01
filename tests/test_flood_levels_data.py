"""USGSDataManager.get_flood_levels: G1-G5
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md).

The manager runs its real __init__ with the adapters mocked (the fixture of
test_flood_data_manager.py). nwps_client.fetch_levels and fetch_gauges are always patched, and the
manager must call them through the module: no network. Time is moved with the `now` argument.
"""
import copy
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from tests.flood_helpers import NO_FORECAST_TIME, noaa_gauge
from tests.test_flood_data_manager import new_manager  # noqa: F401  (fixture)

GAUGE_MAP = {"1": {"lid": "AAAA1", "has_flood_level": True},
             "2": {"lid": "BBBB1", "has_flood_level": False},
             "3": {"lid": "CCCC1", "has_flood_level": True}}
ROWS = [{"stage": 10, "flow": 1000}, {"stage": 20, "flow": 11000}]
KEYS = {"state", "lid", "levels", "impacts", "now", "forecast"}
NO_DATA = {"class": "no_data", "stage_ft": None, "time": None}


def reply(minor_stage=12):
    missing = {"stage": -9999, "flow": -9999}
    return {"detail": {"lid": "AAAA1", "usgsId": "1", "flood": {
        "stageUnits": "ft", "flowUnits": "cfs",
        "categories": {"action": missing, "minor": {"stage": minor_stage, "flow": -9999},
                       "moderate": {"stage": 25, "flow": -9999}, "major": missing},
        "impacts": [{"stage": 18, "statement": "Roads flood."}]}}, "rating": ROWS}


@pytest.fixture
def mgr(new_manager):  # noqa: F811
    manager = new_manager()
    manager._flood_gauge_map = GAUGE_MAP
    return manager


@pytest.fixture
def fetch(monkeypatch):
    from usgs_dashboard.data import nwps_client
    mock = MagicMock(side_effect=lambda *a, **k: reply())
    monkeypatch.setattr(nwps_client, "fetch_levels", mock, raising=False)
    return mock


@pytest.fixture
def gauges(monkeypatch):
    """Set NOAA's 15-minute list and read it into the manager."""
    from usgs_dashboard.data import nwps_client

    def load(manager, *items):
        monkeypatch.setattr(nwps_client, "fetch_gauges", MagicMock(return_value=list(items)))
        assert manager.refresh_flood_status() is True
    return load


@pytest.fixture
def t0():
    return datetime.now(timezone.utc)


def minor_stage(info):
    return next(item["stage_ft"] for item in info["levels"] if item["level"] == "minor")


def same_moment(text, expected):
    return datetime.fromisoformat(text) == datetime.fromisoformat(expected)


def test_levels_are_built_from_the_detail_and_the_curve(mgr, fetch):
    out = mgr.get_flood_levels("1")
    assert set(out) == KEYS
    assert (out["state"], out["lid"]) == ("ok", "AAAA1")
    assert out["levels"] == [
        {"level": "minor", "stage_ft": 12, "flow_cfs": pytest.approx(3000), "note": None},
        {"level": "moderate", "stage_ft": 25, "flow_cfs": None, "note": "outside_rating"}]
    fetch.assert_called_once()
    assert "AAAA1" in (*fetch.call_args.args, *fetch.call_args.kwargs.values())


def test_impacts_are_passed_on_in_the_shape_impact_for_reads(mgr, fetch):
    from usgs_dashboard.utils.flood_levels import impact_for
    out = mgr.get_flood_levels("1")
    assert impact_for(out["impacts"], 19) == {"stage_ft": 18, "statement": "Roads flood."}


# ------------------------------------------------------------------ G1
@pytest.mark.parametrize("site", ["2", "nope", None])
def test_g1_no_known_level_makes_no_request(mgr, fetch, site):
    out = mgr.get_flood_levels(site)
    assert set(out) == KEYS
    assert (out["state"], out["levels"], out["impacts"]) == ("no_level", [], [])
    fetch.assert_not_called()


@pytest.mark.parametrize("gauge_map", [None, {}])
def test_g1_missing_gauge_map(mgr, fetch, gauge_map):
    mgr._flood_gauge_map = gauge_map
    assert mgr.get_flood_levels("1")["state"] == "no_level"
    fetch.assert_not_called()


# ------------------------------------------------------------------ G2
def test_g2_kept_for_24_hours(mgr, fetch, t0):
    for hours in (0, 1, 23.9):
        assert mgr.get_flood_levels("1", now=t0 + timedelta(hours=hours))["state"] == "ok"
    fetch.assert_called_once()


def test_g2_read_again_after_24_hours(mgr, fetch, t0):
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = lambda *a, **k: reply(minor_stage=13)
    out = mgr.get_flood_levels("1", now=t0 + timedelta(hours=24.1))
    assert fetch.call_count == 2
    assert minor_stage(out) == 13


@pytest.mark.parametrize("days", [1.1, 3, 6.9])
def test_g2_old_levels_are_used_while_noaa_fails(mgr, fetch, t0, days):
    good = mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = RuntimeError("down")
    out = mgr.get_flood_levels("1", now=t0 + timedelta(days=days))
    assert fetch.call_count == 2
    assert out["state"] == "ok"
    assert (out["levels"], out["impacts"]) == (good["levels"], good["impacts"])


def test_g2_too_old_levels_are_unavailable(mgr, fetch, t0):
    # READING: 7 days may count from the read or from the end of the 24 h; 8.1 days is past both.
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = RuntimeError("down")
    out = mgr.get_flood_levels("1", now=t0 + timedelta(days=8.1))
    assert set(out) == KEYS
    assert (out["state"], out["levels"]) == ("unavailable", [])


def test_g2_failed_reads_do_not_make_old_levels_look_newer(mgr, fetch, t0):
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = RuntimeError("down")
    for day in range(1, 8):
        mgr.get_flood_levels("1", now=t0 + timedelta(days=day, hours=-1))
    assert mgr.get_flood_levels("1", now=t0 + timedelta(days=8.1))["state"] == "unavailable"


def test_g2_gauges_are_kept_apart(mgr, fetch, t0):
    fetch.side_effect = lambda lid, *a, **k: reply(12 if lid == "AAAA1" else 14)
    assert minor_stage(mgr.get_flood_levels("1", now=t0)) == 12
    assert minor_stage(mgr.get_flood_levels("3", now=t0)) == 14
    assert minor_stage(mgr.get_flood_levels("1", now=t0)) == 12
    assert fetch.call_count == 2


# ------------------------------------------------------------------ G3
@pytest.mark.parametrize("error", [RuntimeError("x"), TimeoutError(), ValueError("json"), KeyError("k")])
def test_g3_failure_without_old_levels_is_unavailable_and_waits_two_minutes(mgr, fetch, t0, error):
    fetch.side_effect = error
    out = mgr.get_flood_levels("1", now=t0)
    assert set(out) == KEYS
    assert (out["state"], out["levels"]) == ("unavailable", [])
    assert mgr.get_flood_levels("1", now=t0 + timedelta(seconds=115))["state"] == "unavailable"
    fetch.assert_called_once()
    fetch.side_effect = lambda *a, **k: reply()
    assert mgr.get_flood_levels("1", now=t0 + timedelta(seconds=125))["state"] == "ok"
    assert fetch.call_count == 2


def test_g3_the_wait_also_applies_while_old_levels_are_shown(mgr, fetch, t0):
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = RuntimeError("down")
    later = t0 + timedelta(hours=30)
    for seconds in (0, 60, 115):
        assert mgr.get_flood_levels("1", now=later + timedelta(seconds=seconds))["state"] == "ok"
    assert fetch.call_count == 2
    mgr.get_flood_levels("1", now=later + timedelta(seconds=125))
    assert fetch.call_count == 3


def test_g3_the_wait_is_per_gauge(mgr, fetch, t0):
    fetch.side_effect = RuntimeError("down")
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = lambda *a, **k: reply()
    assert mgr.get_flood_levels("3", now=t0)["state"] == "ok"


# ------------------------------------------------------------------ G4
def test_g4_now_and_forecast_come_from_the_list(mgr, fetch, gauges):
    item = noaa_gauge("AAAA1", "action", "moderate")
    item["status"]["forecast"]["primary"] = 51.2
    gauges(mgr, noaa_gauge("CCCC1"), item)
    out = mgr.get_flood_levels("1")
    assert (out["now"]["class"], out["now"]["stage_ft"]) == ("action", 46.5)
    assert (out["forecast"]["class"], out["forecast"]["stage_ft"]) == ("moderate", 51.2)
    assert same_moment(out["now"]["time"], "2026-12-31T23:15:00+00:00")
    assert same_moment(out["forecast"]["time"], "2027-01-02T06:00:00+00:00")


def test_g4_nothing_before_the_first_list(mgr, fetch):
    out = mgr.get_flood_levels("1")
    assert out["state"] == "ok"
    assert (out["now"], out["forecast"]) == (NO_DATA, NO_DATA)


@pytest.mark.parametrize("hours,shown", [(0.5, True), (2, True), (4, False)])
def test_g4_same_age_rules_as_the_map(mgr, fetch, gauges, hours, shown):
    gauges(mgr, noaa_gauge("AAAA1", "minor", "major"))
    out = mgr.get_flood_levels("1", now=datetime.now(timezone.utc) + timedelta(hours=hours))
    assert out["state"] == "ok"
    if shown:
        assert (out["now"]["class"], out["forecast"]["class"]) == ("minor", "major")
        assert out["now"]["stage_ft"] == 46.5
    else:
        assert (out["now"], out["forecast"]) == (NO_DATA, NO_DATA)


@pytest.mark.parametrize("placeholder", [-999, -9999, None])
def test_g4_placeholder_stage_is_none(mgr, fetch, gauges, placeholder):
    item = noaa_gauge("AAAA1", "minor", "fcst_not_current")
    for side in item["status"].values():
        side["primary"] = placeholder
    gauges(mgr, item)
    out = mgr.get_flood_levels("1")
    assert out["now"]["class"] == "minor"
    assert out["now"]["stage_ft"] is None and out["forecast"]["stage_ft"] is None


@pytest.mark.parametrize("placeholder", [NO_FORECAST_TIME, "", None])
def test_g4_placeholder_time_is_none(mgr, fetch, gauges, placeholder):
    item = noaa_gauge("AAAA1", "minor", "fcst_not_current")
    item["status"]["forecast"]["validTime"] = placeholder
    gauges(mgr, item)
    out = mgr.get_flood_levels("1")
    assert out["forecast"]["class"] == "no_data"
    assert out["forecast"]["time"] is None
    assert out["now"]["time"] is not None


def test_g4_a_primary_value_that_is_not_feet_is_not_a_stage(mgr, fetch, gauges):
    # READING: L5's "never converted by guess" holds for the list too.
    item = noaa_gauge("AAAA1", "minor", "minor")
    item["status"]["observed"].update(primary=3.1, primaryUnit="kcfs")
    gauges(mgr, item)
    out = mgr.get_flood_levels("1")
    assert (out["now"]["class"], out["now"]["stage_ft"]) == ("minor", None)
    assert out["forecast"]["stage_ft"] == 46.5


def test_g4_gauge_missing_from_the_list(mgr, fetch, gauges):
    gauges(mgr, noaa_gauge("CCCC1"))
    out = mgr.get_flood_levels("1")
    assert (out["now"], out["forecast"]) == (NO_DATA, NO_DATA)


def test_g4_readings_stay_current_while_the_levels_are_kept(mgr, fetch, gauges):
    gauges(mgr, noaa_gauge("AAAA1", "no_flooding", "no_flooding"))
    mgr.get_flood_levels("1")
    gauges(mgr, noaa_gauge("AAAA1", "major", "major"))
    assert mgr.get_flood_levels("1")["now"]["class"] == "major"
    fetch.assert_called_once()


def test_g4_readings_are_given_when_the_levels_are_unavailable(mgr, fetch, gauges):
    gauges(mgr, noaa_gauge("AAAA1", "minor", "major"))
    fetch.side_effect = RuntimeError("down")
    out = mgr.get_flood_levels("1")
    assert out["state"] == "unavailable"
    assert (out["now"]["class"], out["forecast"]["class"]) == ("minor", "major")


# ------------------------------------------------------------------ G5 and "never raises"
def _malformed():
    no_flood, bad_cats, bad_impacts = reply(), reply(), reply()
    no_flood["detail"]["flood"] = None
    bad_cats["detail"]["flood"]["categories"] = ["text"]
    bad_impacts["detail"]["flood"]["impacts"] = None
    return [None, {}, "text", {"detail": {}, "rating": []}, no_flood, bad_cats, bad_impacts]


@pytest.mark.parametrize("value", _malformed())
def test_a_malformed_reply_never_raises(mgr, fetch, value):
    fetch.side_effect = lambda *a, **k: copy.deepcopy(value)
    out = mgr.get_flood_levels("1")
    assert set(out) == KEYS
    assert out["state"] in ("ok", "no_level", "unavailable")
    assert isinstance(out["levels"], list) and isinstance(out["impacts"], list)


@pytest.mark.parametrize("items", [
    [None], [{"lid": "AAAA1"}], [{"lid": "AAAA1", "status": "broken"}],
    [{"lid": "AAAA1", "status": {"observed": "broken", "forecast": []}}],
    [{"lid": "AAAA1", "status": {"observed": {"floodCategory": "minor", "primary": "x",
                                              "primaryUnit": "ft", "validTime": "x"}}}]])
def test_a_malformed_list_never_raises(mgr, fetch, gauges, items):
    gauges(mgr, *items)
    out = mgr.get_flood_levels("1")
    assert out["state"] == "ok" and len(out["levels"]) == 2
    for side in (out["now"], out["forecast"]):
        assert side["class"] != "none"
        assert (side["stage_ft"], side["time"]) == (None, None)


def test_g5_a_slow_answer_for_one_gauge_does_not_hold_up_others(mgr, fetch):
    started, release = threading.Event(), threading.Event()

    def answer(lid, *args, **kwargs):
        if lid == "AAAA1":
            started.set()
            release.wait(10)
        return reply()

    fetch.side_effect = answer
    slow = threading.Thread(target=mgr.get_flood_levels, args=("1",), daemon=True)
    slow.start()
    done = []
    try:
        assert started.wait(3), "the levels were never requested"
        other = threading.Thread(daemon=True, target=lambda: done.extend(
            [mgr.get_flood_levels("3")["state"], mgr.get_flood_status()["state"]]))
        other.start()
        other.join(2)
        assert done == ["ok", "waiting"], "a lock is held while waiting for NOAA"
    finally:
        release.set()
        slow.join(3)
