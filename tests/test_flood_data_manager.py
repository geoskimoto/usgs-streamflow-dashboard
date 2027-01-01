"""USGSDataManager flood status: A2, A4, and "never blocks, never raises"
(docs/superpowers/plans/2027-01-01-flood-map-mode.md).

The manager runs its real __init__ with the adapters replaced by mocks, so any attribute the
feature sets up there exists. nwps_client.fetch_gauges is always patched: no network.
"""
import inspect
import json
import threading
import time
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from tests.flood_helpers import hours, noaa_gauge

GAUGE_MAP = {"1": {"lid": "AAAA1", "has_flood_level": True},
             "2": {"lid": "BBBB1", "has_flood_level": False}}
GAUGES = [noaa_gauge("AAAA1", "no_flooding", "moderate"), noaa_gauge("BBBB1")]
GREY = {"1": {"now": "no_data", "forecast": "no_data"},
        "2": {"now": "no_level", "forecast": "no_level"}}


@pytest.fixture
def new_manager(monkeypatch, tmp_path):
    from usgs_dashboard.data import data_manager as dm
    monkeypatch.setattr(dm, "get_adapter", MagicMock())
    monkeypatch.setattr(dm, "EnsembleForecastAdapter", MagicMock())
    monkeypatch.setattr(dm, "RecentVerificationClient", MagicMock())
    monkeypatch.setattr(dm, "_USE_RESID_CAST", False)
    monkeypatch.setattr(dm, "_USE_BLENDED_FORECAST", False)
    return lambda: dm.USGSDataManager(cache_dir=str(tmp_path))


@pytest.fixture
def mgr(new_manager):
    manager = new_manager()
    manager._flood_gauge_map = GAUGE_MAP
    return manager


@pytest.fixture
def fetch(monkeypatch):
    """Patches nwps_client.fetch_gauges, which the manager must call through the module."""
    from usgs_dashboard.data import nwps_client
    mock = MagicMock(return_value=GAUGES)
    monkeypatch.setattr(nwps_client, "fetch_gauges", mock)
    return mock


def _later(n):
    return datetime.now(timezone.utc) + hours(n)


def _wait(condition, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_the_committed_gauge_map_is_loaded(new_manager):
    assert new_manager()._flood_gauge_map["12149000"]["lid"] == "CRNW1"


def test_a2_waiting_before_the_first_fetch_and_no_request_is_made(mgr, fetch):
    out = mgr.get_flood_status()
    assert (out["state"], out["fetched_at"], out["sites"]) == ("waiting", None, GREY)
    fetch.assert_not_called()


def test_refresh_stores_the_categories(mgr, fetch):
    before = datetime.now(timezone.utc)
    assert mgr.refresh_flood_status() is True
    fetch.assert_called_once()
    out = mgr.get_flood_status()
    assert out["state"] == "fresh"
    assert out["sites"] == {"1": {"now": "none", "forecast": "moderate"},
                            "2": {"now": "none", "forecast": "none"}}
    assert before <= datetime.fromisoformat(out["fetched_at"]) <= datetime.now(timezone.utc)
    json.dumps(out)                                  # it goes into a dcc.Store
    fetch.assert_called_once()                       # reading never fetches


@pytest.mark.parametrize("age,state", [(0.5, "fresh"), (2, "late"), (4, "expired")])
def test_age_uses_the_now_argument(mgr, fetch, age, state):
    mgr.refresh_flood_status()
    assert mgr.get_flood_status(now=_later(age))["state"] == state


def test_a2_expired_data_is_not_colored(mgr, fetch):
    mgr.refresh_flood_status()
    assert mgr.get_flood_status(now=_later(4))["sites"] == GREY


@pytest.mark.parametrize("error", [RuntimeError("x"), ValueError("empty"), TimeoutError(), KeyError("k")])
def test_a4_failed_refresh_keeps_data_and_original_time(mgr, fetch, error):
    mgr.refresh_flood_status()
    good = mgr.get_flood_status()
    fetch.side_effect = error
    assert mgr.refresh_flood_status() is False
    after = mgr.get_flood_status()
    assert (after["fetched_at"], after["sites"]) == (good["fetched_at"], good["sites"])


def test_a4_repeated_failures_still_expire(mgr, fetch):
    mgr.refresh_flood_status()
    fetch.side_effect = RuntimeError("down")
    for _ in range(3):
        mgr.refresh_flood_status()
    out = mgr.get_flood_status(now=_later(3.1))
    assert out["state"] == "expired" and out["sites"] == GREY


def test_failure_before_any_success_stays_waiting(mgr, fetch):
    fetch.side_effect = RuntimeError("down")
    assert mgr.refresh_flood_status() is False
    out = mgr.get_flood_status()
    assert (out["state"], out["sites"]) == ("waiting", GREY)


def test_success_after_a_failure_replaces_the_data(mgr, fetch):
    fetch.side_effect = RuntimeError("down")
    mgr.refresh_flood_status()
    fetch.side_effect = None
    fetch.return_value = [noaa_gauge("AAAA1", "major", "major")]
    assert mgr.refresh_flood_status() is True
    assert mgr.get_flood_status()["sites"]["1"] == {"now": "major", "forecast": "major"}


def test_reading_does_not_block_while_a_refresh_is_running(mgr, fetch):
    started, release = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(10)
        return GAUGES

    fetch.side_effect = slow
    refresher = threading.Thread(target=mgr.refresh_flood_status, daemon=True)
    refresher.start()
    result = []
    try:
        assert started.wait(3)
        reader = threading.Thread(target=lambda: result.append(mgr.get_flood_status()), daemon=True)
        reader.start()
        reader.join(1)
        assert result and result[0]["state"] == "waiting", "get_flood_status waited for the fetch"
    finally:
        release.set()
        refresher.join(3)


@pytest.mark.parametrize("gauges", [
    [None], ["text"], [{}], [{"lid": "AAAA1"}], [{"lid": "AAAA1", "status": "broken"}],
    [{"lid": "AAAA1", "status": {"observed": "broken", "forecast": []}}], {"not": "a list"}])
def test_malformed_reply_never_raises_and_never_reads_as_no_flooding(mgr, fetch, gauges):
    fetch.return_value = gauges
    assert mgr.refresh_flood_status() in (True, False)
    out = mgr.get_flood_status()
    assert {"state", "fetched_at", "sites"} <= set(out)
    assert all(cls != "none" for site in out["sites"].values() for cls in site.values())


@pytest.mark.parametrize("gauge_map", [None, {}])
def test_missing_gauge_map_never_raises(mgr, fetch, gauge_map):
    mgr._flood_gauge_map = gauge_map
    mgr.refresh_flood_status()
    assert mgr.get_flood_status()["sites"] == {}


# --------------------------------------------------------- background refresh
def test_a4_default_intervals_are_15_and_2_minutes(mgr):
    params = inspect.signature(mgr.start_flood_background_refresh).parameters
    assert params["interval_seconds"].default == 900
    assert params["retry_seconds"].default == 120


def test_a4_failures_use_the_short_wait_and_success_the_long_one(mgr, fetch):
    fetch.side_effect = [RuntimeError("1"), RuntimeError("2"), GAUGES] + [GAUGES] * 50
    mgr.start_flood_background_refresh(interval_seconds=3600, retry_seconds=0.05)
    assert _wait(lambda: fetch.call_count >= 3), "failed fetches were not retried promptly"
    time.sleep(0.3)
    assert fetch.call_count == 3
    assert mgr.get_flood_status()["state"] == "fresh"


def test_starting_the_refresh_returns_at_once_and_uses_a_daemon_thread(mgr, fetch):
    release = threading.Event()
    fetch.side_effect = lambda *a, **k: (release.wait(10), GAUGES)[1]
    before = set(threading.enumerate())
    try:
        start = time.monotonic()
        mgr.start_flood_background_refresh(interval_seconds=3600, retry_seconds=3600)
        assert time.monotonic() - start < 1
        assert _wait(lambda: fetch.call_count == 1), "no fetch at start-up"
        new = set(threading.enumerate()) - before
        assert new and all(t.daemon for t in new)
    finally:
        release.set()
