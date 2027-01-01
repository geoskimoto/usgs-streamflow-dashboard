"""Flood levels, the fixes after the independent review: R1-R8
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md, "Added after the independent review"),
and three gaps a mutation run found.

Gauge values are NOAA's, read 2027-01-01; statements are made up. No real network: name lookups
other than the local machine fail, and the R8 tests send every request to a local server.
"""
import copy
import inspect
import json
import re
import socket
import socketserver
import threading
import time
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
import requests
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.flood_helpers import noaa_gauge
from tests.test_flood_levels_data import (  # noqa: F401  (fixtures)
    KEYS, fetch, gauges, mgr, new_manager, t0)
from tests.test_flood_levels_panel import NOTHING, build, info, side, text  # noqa: F401
from tests.test_flood_levels_plot import level
from usgs_dashboard.utils import flood_levels as fl

NAMES = ("action", "minor", "moderate", "major")


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    real = socket.getaddrinfo

    def lookup(host, *args, **kwargs):
        if host not in ("127.0.0.1", "localhost"):
            raise OSError(f"no network in tests: {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


# ------------------------------------------------------------------ builders
def detail(stages, flows, impacts, units=("ft", "cfs")):
    """NOAA's detail reply; None is written the way NOAA does, as -9999."""
    def value(v):
        return -9999 if v is None else v
    return {"lid": "AAAA1", "flood": {
        "stageUnits": units[0], "flowUnits": units[1],
        "categories": {n: {"stage": value(s), "flow": value(f)} for n, s, f in zip(NAMES, stages, flows)},
        "impacts": [{"stage": v, "statement": f"Statement {v}."} for v in impacts]}}


NO_STAGE = (None,) * 4
WRAW1 = detail(NO_STAGE, (5500, 7500, 10000, 12000), (12000, 10000, 7500))
EMIU1 = detail((1.9, 2, 2.2, 2.4), (106, 130, 169, 217), (210, 169, 130))
MUDN2 = detail((24.5, None, None, None), (1355, 2500, 3500, 5500),
               (17300, 8600, 5500, 4800, 3500, 2500, 1400, 45.43, 36.28, 32.5, 31.9, 30, 28, 24.5))
MFTC1 = detail((4851, 4852.5, 4853.5, 4855.5), (2829, 4800, 6500, 11000),
               (4856.5, 4855.5, 4853.5, 4852.5, 4851))


def units_of(impacts):
    return ["cfs" if "flow" in i else "ft" for i in impacts]


def values_of(impacts):
    return [i.get("flow", i.get("stage")) for i in impacts]


def cfs_items(*flows):
    return [{"flow": f, "statement": f"Statement {f}."} for f in flows]


def ft_items(*stages):
    return [{"stage": s, "statement": f"Statement {s}."} for s in stages]


def reading(cls, stage, flow=None, **kwargs):
    out = side(cls, stage, **kwargs)
    return out if flow is None else {**out, "flow_cfs": flow}


def listed(observed=None, forecast=None, lid="AAAA1", category="action"):
    """A list item; each side is (primary, unit, secondary, unit)."""
    item = noaa_gauge(lid, category, category)
    for name, values in (("observed", observed), ("forecast", forecast)):
        if values:
            item["status"][name].update(
                zip(("primary", "primaryUnit", "secondary", "secondaryUnit"), values))
    return item


# ------------------------------------------------------------------ R1
@pytest.mark.parametrize("gauge,expected", [
    (WRAW1, ["cfs"] * 3), (EMIU1, ["cfs"] * 3), (MUDN2, ["cfs"] * 7 + ["ft"] * 7), (MFTC1, ["ft"] * 5)],
    ids=["WRAW1", "EMIU1", "MUDN2", "MFTC1"])
def test_r1_unit_at_real_gauges(gauge, expected):
    given_items = gauge["flood"]["impacts"]
    before = copy.deepcopy(gauge)
    out = fl.impacts_with_units(gauge)
    assert units_of(out) == expected
    assert values_of(out) == values_of(given_items)
    assert [i["statement"] for i in out] == [i["statement"] for i in given_items]
    assert not any("stage" in i for i in out if "flow" in i)
    assert [o for o in out if "stage" in o] == [g for o, g in zip(out, given_items) if "stage" in o]
    assert gauge == before, "the input was changed"


@pytest.mark.parametrize("stage,flow,value", [(2, 8, 4), (100, 100, 150)])
def test_r1_equal_distance_is_feet(stage, flow, value):
    gauge = detail((stage, None, None, None), (flow, None, None, None), (value,))
    assert units_of(fl.impacts_with_units(gauge)) == ["ft"]


@pytest.mark.parametrize("flow", [None, 0])
def test_r1_no_published_flow_is_feet(flow):
    gauge = detail((15, 16, 18, 20), (flow,) * 4, (12000, 18))
    assert fl.impacts_with_units(gauge) == gauge["flood"]["impacts"]


def test_r1_distance_is_a_ratio_not_a_difference():
    # 200 is 190 from the stage and 800 from the flow, but 20 times one and a fifth of the other.
    gauge = detail((10, None, None, None), (1000, None, None, None), (200,))
    assert units_of(fl.impacts_with_units(gauge)) == ["cfs"]


@pytest.mark.parametrize("units,expected", [(("ft", "kcfs"), "ft"), (("m", "cfs"), "cfs")])
def test_r1_levels_in_other_units_are_missing(units, expected):
    # 20 is nearest to a stage; without usable stages only the flows are left.
    gauge = detail((15, 16, 18, 20), (100, 200, 300, 400), (20, 300), units)
    assert units_of(fl.impacts_with_units(gauge)) == [expected] * 2


def test_r1_unusable_items_are_returned_unchanged():
    gauge = copy.deepcopy(WRAW1)
    odd = [None, "text", 5, {"statement": "no value"}, {"stage": None, "statement": "x"},
           {"stage": -9999, "statement": "x"}, {"stage": 0, "statement": "x"}]
    gauge["flood"]["impacts"] = odd + [{"stage": 7500, "statement": "Roads."}]
    out = fl.impacts_with_units(gauge)
    assert out[:-1] == odd
    assert out[-1]["flow"] == 7500 and "stage" not in out[-1]


@pytest.mark.parametrize("value", [
    None, "text", {"flood": None}, {"flood": {"impacts": None}}])
def test_r1_missing_impacts_give_an_empty_list(value):
    assert fl.impacts_with_units(value) == []


@pytest.mark.parametrize("categories", [None, ["text"], {"minor": {"flow": "x"}}])
def test_r1_odd_levels_leave_the_items_in_feet(categories):
    impacts = ft_items(7500, 18)
    gauge = {"flood": {"stageUnits": "ft", "flowUnits": "cfs", "categories": categories, "impacts": impacts}}
    assert fl.impacts_with_units(gauge) == impacts


POSITIVE = st.floats(0.1, 1e6)


@settings(max_examples=100, deadline=None, derandomize=True)
@given(stages=st.tuples(*[st.none() | POSITIVE] * 4), flows=st.tuples(*[st.none() | POSITIVE] * 4),
       values=st.lists(POSITIVE, max_size=6))
def test_r1_values_and_order_are_always_kept(stages, flows, values):
    out = fl.impacts_with_units(detail(stages, flows, values))
    assert values_of(out) == values
    assert all(("flow" in i) != ("stage" in i) for i in out)


# ------------------------------------------------------------------ R2
def test_r2_get_flood_levels_returns_the_items_with_units(mgr, fetch):  # noqa: F811
    fetch.side_effect = lambda *a, **k: {"detail": copy.deepcopy(MUDN2), "rating": []}
    out = mgr.get_flood_levels("1")
    assert set(out) == KEYS
    assert units_of(out["impacts"]) == ["cfs"] * 7 + ["ft"] * 7
    assert values_of(out["impacts"]) == values_of(MUDN2["flood"]["impacts"])


# ------------------------------------------------------------------ R3
@pytest.mark.parametrize("flow,expected", [
    (12000, 12000), (11999, 10000), (6217, 7500)])
def test_r3_highest_cfs_item_reached_or_the_lowest(flow, expected):
    # The stage (ft) must not be compared with the cfs items.
    out = fl.impact_to_show(cfs_items(12000, 7500, 10000), 115.6, flow)
    assert out == {"flow_cfs": expected, "statement": f"Statement {expected}."}


@pytest.mark.parametrize("stage,expected", [(30.5, 30), (20, 24.5)])
def test_r3_feet_items_work_as_before(stage, expected):
    out = fl.impact_to_show(ft_items(30, 24.5, 32.5), stage, 99999)
    assert out == {"stage_ft": expected, "statement": f"Statement {expected}."}


@pytest.mark.parametrize("flow,expected", [(5000, {"flow_cfs": 4800}), (None, {"stage_ft": 30})])
def test_r3_mixed_gauge_uses_cfs_only_when_the_flow_is_known(flow, expected):
    mixed = cfs_items(8600, 4800, 1400) + ft_items(36.28, 30, 24.5)
    out = fl.impact_to_show(mixed, 31, flow)
    assert {k: v for k, v in out.items() if k != "statement"} == expected


def test_r3_only_cfs_items_and_no_flow_gives_the_lowest():
    out = fl.impact_to_show(cfs_items(12000, 7500, 10000), 115.6, None)
    assert out == {"flow_cfs": 7500, "statement": "Statement 7500."}


@pytest.mark.parametrize("impacts", [None, [None, "text", {}, {"stage": -9999, "statement": "x"}]])
def test_r3_none_without_usable_items(impacts):
    assert fl.impact_to_show(impacts, 18, 5000) is None


# ------------------------------------------------------------------ R4
def panel_text(build, now=NOTHING, forecast=NOTHING, impacts=(), unit="cfs"):  # noqa: F811
    return text(build(info(level("minor", 500), now=now, forecast=forecast, impacts=impacts), unit=unit))


WRAW1_ITEMS = cfs_items(12000, 10000, 7500)


@pytest.mark.parametrize("now,forecast", [(13000, 14000), (12000, 9000)])
def test_r4_statement_for_the_higher_flow(build, now, forecast):  # noqa: F811
    out = panel_text(build, reading("major", 118, now), reading("major", 119, forecast), WRAW1_ITEMS)
    assert re.search(r"At 12,000 cfs:\s*Statement 12000\.", out)
    assert "Statement 7500." not in out and "If the river reaches" not in out
    assert not re.search(r"12,?000(\.0)? ?(ft|feet)", out)


def test_r4_wording_before_the_flow_is_reached(build):  # noqa: F811
    out = panel_text(build, reading("none", 115, 5000), reading("action", 115.6, 6216.68), WRAW1_ITEMS)
    assert re.search(r"If the river reaches 7,500 cfs:\s*Statement 7500\.", out)
    assert "At 7,500" not in out


def test_r4_flow_unknown(build):  # noqa: F811
    out = panel_text(build, reading("none", 115), reading("action", 115.6), WRAW1_ITEMS)
    assert re.search(r"If the river reaches 7,500 cfs:\s*Statement 7500\.", out)


def test_r4_in_cubic_metres_per_second(build):  # noqa: F811
    out = panel_text(build, reading("major", 118, 13000), impacts=WRAW1_ITEMS, unit="cms")
    assert re.search(r"At (340|339\.8) m³/s:\s*Statement 12000\.", out)     # 12,000 cfs = 339.80
    assert "cfs" not in out


def test_r4_stage_and_flow_are_each_the_higher_one(build):  # noqa: F811
    now, forecast = reading("minor", 33, 3000), reading("minor", 29, 5000)
    assert "At 4,800 cfs:" in panel_text(build, now, forecast, cfs_items(4800, 2500))
    assert "At 32.5 ft:" in panel_text(build, now, forecast, ft_items(32.5, 28))


def test_r4_no_data_readings_are_ignored(build):  # noqa: F811
    stale = {**NOTHING, "stage_ft": 130, "flow_cfs": 20000}
    out = panel_text(build, reading("minor", 116, 8000), stale, WRAW1_ITEMS)
    assert re.search(r"At 7,500 cfs:\s*Statement 7500\.", out)


def test_r4_major_flood_at_wraw1_from_noaa_to_the_panel(mgr, fetch, gauges, build):  # noqa: F811
    fetch.side_effect = lambda *a, **k: {"detail": copy.deepcopy(WRAW1), "rating": []}
    gauges(mgr, listed((13, "kcfs", 118, "ft"), (14, "kcfs", 119, "ft"), category="major"))
    out = text(build(mgr.get_flood_levels("1")))
    assert re.search(r"At 12,000 cfs:\s*Statement 12000\.", out)
    assert "Statement 7500." not in out


# ------------------------------------------------------------------ R5
@pytest.mark.parametrize("values,stage,flow", [
    ((6.21668, "kcfs", 115.6, "ft"), 115.6, 6216.68),
    ((0.9, "ft", 0.001, "kcfs"), 0.9, 1),
    ((0.001, "kcfs", 0.9, "ft"), 0.9, 1),
    ((850, "cfs", 4.2, "ft"), 4.2, 850),
    ((0.005, "kcfs", -999, "ft"), None, 5)],
    ids=["WRAW1", "EMIU1-observed", "EMIU1-forecast", "cfs", "PRLU1"])
def test_r5_stage_and_flow_are_found_by_unit(mgr, fetch, gauges, values, stage, flow):  # noqa: F811
    gauges(mgr, listed(values, values))
    out = mgr.get_flood_levels("1")
    for name in ("now", "forecast"):
        assert out[name]["class"] == "action"
        assert out[name]["stage_ft"] == stage
        assert out[name]["flow_cfs"] == pytest.approx(flow)


@pytest.mark.parametrize("secondary,unit", [
    (-999, "kcfs"), (None, "kcfs"), (500, "m3/s")])
def test_r5_no_flow_leaves_the_reading_as_it_was(mgr, fetch, gauges, secondary, unit):  # noqa: F811
    values = (17.98, "ft", secondary, unit)
    gauges(mgr, listed(values, values))
    out = mgr.get_flood_levels("1")
    for name in ("now", "forecast"):
        assert set(out[name]) == {"class", "stage_ft", "time"}
        assert out[name]["stage_ft"] == 17.98


# ------------------------------------------------------------------ R6
def test_r6_flow_after_the_stage(build):  # noqa: F811
    out = panel_text(build, reading("major", 118.2, 13000), reading("action", 115.6, 6216.68))
    assert "Forecast peak: 115.6 ft, 6,217 cfs, Near flood stage," in out
    assert "118.2 ft, 13,000 cfs, Major flooding," in out


def test_r6_flow_in_cubic_metres_per_second(build):  # noqa: F811
    out = panel_text(build, forecast=reading("action", 115.6, 6216.68), unit="cms")
    assert re.search(r"Forecast peak: 115\.6 ft, 176(\.0)? m³/s, Near flood stage,", out)


def test_r6_line_without_a_flow_is_as_before(build):  # noqa: F811
    out = panel_text(build, forecast=reading("action", 115.6))
    assert "Forecast peak: 115.6 ft, Near flood stage," in out


def test_r6_no_data_shows_no_flow(build):  # noqa: F811
    stale = {**NOTHING, "flow_cfs": 4321}
    out = panel_text(build, stale, stale)
    assert "No current reading" in out and "No current forecast" in out
    assert "4,321" not in out


# ------------------------------------------------------------------ R7
@pytest.mark.parametrize("forecast,missing", [
    ((0.005, "kcfs", -999, "ft"), False),
    ((17.98, "ft", -999, "kcfs"), True),
    ((-999, "kcfs", 17.98, "ft"), True),
    ((6.21668, "kcfs", 115.6, "ft"), False),
    ((17.98, "ft", 500, "m3/s"), True)],
    ids=["PRLU1", "SRPW1", "SRPW1-swapped", "WRAW1", "other-unit"])
def test_r7_stage_without_a_flow_by_unit(mgr, fetch, gauges, forecast, missing):  # noqa: F811
    gauges(mgr, listed(forecast=forecast))
    assert mgr.flood_peak_flow_missing("1") is missing


# ------------------------------------------------------------------ R8
DEADLINE = 0.3
LIMIT = 1.2          # seconds; well under the 6 s request timeout and the 3 s default deadline
RATING = {"stageUnits": "ft", "flowUnits": "cfs", "data": [{"stage": 1, "flow": 10}]}
HEAD = b"HTTP/1.1 %s\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"


@pytest.fixture
def noaa(monkeypatch):
    """A local NOAA. modes[kind]: 'ok', 'error', 'hang', 'dribble' (body) or 'dribble_head'."""
    stop, lock = threading.Event(), threading.Lock()
    modes = {"detail": "ok", "rating": "ok"}
    timeouts, in_flight = [], []

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                self.answer()
            except OSError:
                pass                                          # the client gave up

        def answer(self):
            self.request.settimeout(5)
            path = self.request.recv(65536).split(b" ")[1]
            kind = "rating" if b"/ratings" in path else "detail"
            mode = modes[kind]
            if mode == "hang":
                stop.wait(10)
            elif mode.startswith("dribble"):
                self.request.sendall(HEAD % (b"200 OK", 10 ** 6) if mode == "dribble"
                                     else b"HTTP/1.1 200 OK\r\nX-Slow: ")
                end = time.monotonic() + 10
                while time.monotonic() < end and not stop.wait(0.03):
                    self.request.sendall(b" ")
            else:
                body = json.dumps(WRAW1 if kind == "detail" else RATING).encode()
                status = b"200 OK" if mode == "ok" else b"500 Internal Server Error"
                self.request.sendall(HEAD % (status, len(body)) + body)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = False                                # server_close() waits for them
        allow_reuse_address = True

    server = Server(("127.0.0.1", 0), Handler)
    serving = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    serving.start()
    adapter_send, session_send = requests.adapters.HTTPAdapter.send, requests.Session.send

    def to_local(self, request, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        local = request.copy()
        url = urlsplit(request.url)
        local.url = f"http://127.0.0.1:{server.server_address[1]}{url.path}?{url.query}"
        return adapter_send(self, local, **kwargs)

    def counted(self, request, **kwargs):
        with lock:
            in_flight.append(request)
        try:
            return session_send(self, request, **kwargs)
        finally:
            with lock:
                in_flight.pop()

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", to_local)
    monkeypatch.setattr(requests.Session, "send", counted)

    class Noaa:
        pass

    Noaa.modes, Noaa.timeouts = modes, timeouts
    yield Noaa
    stop.set()                                                # ends the abandoned requests
    server.shutdown()
    server.server_close()
    serving.join(3)
    end = time.monotonic() + 3
    while in_flight and time.monotonic() < end:
        time.sleep(0.01)
    assert not in_flight and not serving.is_alive(), "a helper thread is still running"


def timed(**kwargs):
    """(result or requests' exception, seconds)"""
    from usgs_dashboard.data import nwps_client
    start = time.monotonic()
    try:
        result = nwps_client.fetch_levels("WRAW1", **kwargs)
    except requests.RequestException as e:
        result = e
    return result, time.monotonic() - start


@pytest.mark.parametrize("modes", [
    {"detail": "hang", "rating": "hang"}, {"detail": "hang"}, {"rating": "hang"},
    {"detail": "dribble"}, {"detail": "dribble_head", "rating": "dribble_head"}],
    ids=lambda m: "+".join(f"{k}-{v}" for k, v in m.items()))
def test_r8_times_out_within_the_deadline(noaa, modes):
    noaa.modes.update(modes)
    result, seconds = timed(deadline=DEADLINE)
    assert isinstance(result, requests.Timeout), result
    assert seconds < LIMIT


def test_r8_a_quick_answer_is_returned(noaa):
    result, seconds = timed(timeout=2, deadline=DEADLINE * 5)
    assert result == {"detail": WRAW1, "rating": RATING["data"]}
    assert seconds < LIMIT
    assert noaa.timeouts == [2, 2]


def test_r8_a_failed_detail_does_not_wait_for_a_hanging_rating(noaa):
    noaa.modes.update(detail="error", rating="hang")
    result, seconds = timed(deadline=DEADLINE)
    assert isinstance(result, requests.RequestException)
    assert seconds < LIMIT


def test_r8_abandoned_requests_do_not_hold_up_the_next_call(noaa):
    noaa.modes.update(detail="hang", rating="hang")
    for _ in range(3):
        assert isinstance(timed(deadline=DEADLINE)[0], requests.Timeout)
    noaa.modes.update(detail="ok", rating="ok")
    result, _ = timed(deadline=DEADLINE * 3)
    assert result == {"detail": WRAW1, "rating": RATING["data"]}


def test_r8_defaults():
    from usgs_dashboard.data import nwps_client
    parameters = inspect.signature(nwps_client.fetch_levels).parameters
    assert {n: p.default for n, p in parameters.items() if n != "lid"} == {"timeout": 6, "deadline": 3}


# ------------------------------------------------------------------ gaps found by the mutation run
@pytest.mark.parametrize("utc,half,day", [
    ("2027-01-01T20:00:00+00:00", "p", 1), ("2027-01-02T08:00:00+00:00", "a", 2)], ids=["noon", "midnight"])
def test_n2_noon_and_midnight_print_as_twelve(build, utc, half, day):  # noqa: F811
    out = panel_text(build, forecast=reading("minor", 16.9, time=utc))
    assert re.search(rf"(?<!\d)12:00\s*{half}\.?m", out, re.IGNORECASE)
    assert re.search(rf"Jan(uary)? {day}\b", out)


@pytest.mark.parametrize("flow,unit,expected", [
    (3.4, "cfs", r"3\.4 cfs"),(100, "cms", r"2\.83? m³/s")])
def test_n1_flows_under_ten_keep_a_decimal(build, flow, unit, expected):  # noqa: F811
    # READING: the plan gives no rounding; a whole number would be up to a third off down here.
    out = text(build(info(level("action", flow, stage=1.9)), unit=unit))
    assert re.search(rf"(?<![\d.]){expected}", out)


@pytest.mark.parametrize("extra,state", [(0, "ok"), (1, "unavailable")])
def test_g2_kept_levels_are_usable_for_exactly_seven_days(mgr, fetch, t0, extra, state):  # noqa: F811
    mgr.get_flood_levels("1", now=t0)
    fetch.side_effect = RuntimeError("down")
    out = mgr.get_flood_levels("1", now=t0 + timedelta(days=7, seconds=extra))
    assert out["state"] == state
    assert bool(out["levels"]) is (state == "ok")
