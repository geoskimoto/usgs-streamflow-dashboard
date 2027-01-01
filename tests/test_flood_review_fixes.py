"""Fixes from the independent review, R1-R7 of docs/superpowers/plans/2027-01-01-flood-map-mode.md,
written before the implementation by an agent that does not implement it. The last section pins
behavior that mutation testing found unprotected; those tests pass before the fixes too.

R1 and R7 have browser-side callbacks: their JavaScript, as Dash would serve it, runs in node with
a small stand-in for the page (skipped without node). No network.
"""
import itertools
import json
import logging
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.flood_helpers import (CLASSES, FETCHED, noaa_detail, noaa_gauge,
                                 status_of)
from tests.test_flood_app import _callback, _inputs, _map, _outputs, _shown, _text, app_module
from tests.test_flood_data_manager import GREY, fetch, mgr, new_manager      # noqa: F401
from tests.test_flood_map import ALL_IDS, MEMBERS, STATUS, _flood, _gauges, _legend, _row, _rows
from tests.test_flood_map import _sizes
from tests.test_layout_ids import _find, _get_layout
from tests.test_nwps_client import client, noaa                              # noqa: F401
from usgs_dashboard.components import map_component as mc
from usgs_dashboard.utils import flood_status as fs

ROOT = Path(__file__).resolve().parent.parent
FLOODING = ("minor", "moderate", "major")
VIEWS = ("forecast", "now")
ORANGE = (255, 69, 0)                                # #FF4500


# ------------------------------------------------------------ running browser code
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
NO_UPDATE = {"__no_update__": True}

HARNESS = r"""
const job = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const RealDate = Date, NOW = RealDate.parse(job.now);
globalThis.Date = class extends RealDate {
  constructor(...a) { if (a.length) super(...a); else super(NOW); }
  static now() { return NOW; }
};
function element(classes) {
  const set = new Set(classes || []);
  return {style: {}, hidden: undefined, attributes: {}, set,
    setAttribute(k, v) { this.attributes[k] = v; if (k === 'hidden') this.hidden = true; },
    removeAttribute(k) { delete this.attributes[k]; if (k === 'hidden') this.hidden = false; },
    classList: {add: (...c) => c.forEach(x => set.add(x)), remove: (...c) => c.forEach(x => set.delete(x)),
      contains: c => set.has(c),
      toggle(c, on) { on = on === undefined ? !set.has(c) : !!on; on ? set.add(c) : set.delete(c); return on; }}};
}
const elements = {}, get = id => elements[id] = elements[id] || element();
const body = element(job.body);
globalThis.document = {body, documentElement: element(), getElementById: get,
  querySelector: s => s === 'body' ? body : /^#[\w-]+$/.test(s) ? get(s.slice(1)) : null, querySelectorAll: () => []};
globalThis.window = globalThis;
window.dispatchEvent = () => true;
window.dash_clientside = {no_update: {__no_update__: true}, PreventUpdate: {__no_update__: true},
  callback_context: {triggered: [], triggered_id: undefined}};
job.scripts.forEach(s => (0, eval)(s));
const result = window.dash_clientside[job.ns][job.name](...job.args);
const dom = {};
for (const id in elements) dom[id] = {style: elements[id].style, hidden: elements[id].hidden, classes: [...elements[id].set]};
console.log(JSON.stringify({result: result === undefined ? null : result, body: [...body.set], dom}));
"""


def _browser(callback, values, now=FETCHED, body=()):
    """Run a clientside callback; values: {'id.prop': value}, anything else is the layout's."""
    layout = _get_layout()
    args = []
    for item in list(callback["inputs"]) + list(callback["state"]):
        key = f"{item['id']}.{item['property']}"
        args.append(values[key] if key in values
                    else getattr(_find(layout, item["id"]), item["property"], None))
    function = callback["clientside_function"]
    job = {"scripts": list(app_module.app._inline_scripts), "ns": function["namespace"],
           "name": function["function_name"], "args": args, "now": now.isoformat(), "body": list(body)}
    done = subprocess.run([NODE, "-e", HARNESS], input=json.dumps(job), capture_output=True,
                          text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


def _ids(callback):
    return {i["id"] for i in list(callback["inputs"]) + list(callback["state"])}


def _clientside(wanted):
    found = [c for c in app_module.app._callback_list if c.get("clientside_function") and wanted(c)]
    assert len(found) == 1, f"expected one such browser-side callback, found {len(found)}"
    return found[0]


# ------------------------------------------------------------------------ R1
def _highlight():
    return _clientside(lambda c: "gauge-map.figure" in _outputs(c["output"])
                       and "selected-gauge-store" in {i["id"] for i in c["inputs"]})


def _json(fig):
    return json.loads(fig.to_json())


def _numbers(value):
    if isinstance(value, dict):                      # plotly's binary form
        import base64
        return np.frombuffer(base64.b64decode(value["bdata"]), dtype=value["dtype"]).tolist()
    return value if isinstance(value, list) else [value]


def _rgb(color):
    color = color.strip().lower()
    if color in ("white", "black"):
        return (255,) * 3 if color == "white" else (0,) * 3
    if color.startswith("#"):
        digits = color[1:] if len(color) > 4 else "".join(c * 2 for c in color[1:])
        return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(int(float(n)) for n in re.findall(r"[\d.]+", color)[:3])


def _selection(figure, base):
    """Traces drawn for the selection, bottom to top: (lat, lon, size, rgb)."""
    added = [t for t in figure["data"] if t not in base["data"]]
    return [(_numbers(t["lat"])[0], _numbers(t["lon"])[0], _numbers(t["marker"]["size"])[0],
             _rgb(t["marker"]["color"])) for t in added]


def _assert_ringed(selection, cls, lat, lon):
    cfg = mc.FLOOD_CLASS_CONFIG[cls]
    assert selection, "the selected gauge is not highlighted"
    for row in selection:
        assert row[:2] == pytest.approx((lat, lon))
        assert row[3] != ORANGE
    colored = [i for i, s in enumerate(selection) if s[3] == _rgb(cfg["color"])]
    assert colored, f"no dot in the color of {cls}"
    dot = selection[colored[-1]]
    assert dot[2] == cfg["size"]
    below, above = selection[:colored[-1]], selection[colored[-1] + 1:]
    rings = [s for s in below if s[2] > dot[2]]
    assert any(min(s[3]) >= 240 for s in rings), "no white ring"
    assert any(max(s[3]) <= 100 for s in rings), "no dark ring"
    assert len({s[2] for s in rings}) >= 2, "one ring hides the other"
    assert all(s[2] < dot[2] for s in above), "the flood color is covered"


def _place(df, site):
    row = df[df["site_id"] == site].iloc[0]
    return row["latitude"], row["longitude"]


def _browser_figure(figure, df, site, mode="flood", status=STATUS, view="forecast"):
    out = _browser(_highlight(), {
        "selected-gauge-store.data": site, "gauges-store.data": json.loads(df.to_json(orient="records")),
        "gauge-map.figure": figure, "map-color-mode.value": mode, "flood-view.value": view,
        "flood-status-store.data": status})["result"]
    assert out != NO_UPDATE
    return out


@pytest.mark.parametrize("cls", CLASSES)
def test_r1_server_figure_rings_the_gauge_in_its_own_color_and_size(cls):
    df, site = _gauges(ALL_IDS), MEMBERS[cls][0]
    figure = _json(_flood(df, STATUS, selected_gauge=site))
    _assert_ringed(_selection(figure, _json(_flood(df, STATUS))), cls, *_place(df, site))


@needs_node
@pytest.mark.parametrize("cls", CLASSES)
def test_r1_browser_rings_the_gauge_in_its_own_color_and_size(cls):
    df, site = _gauges(ALL_IDS), MEMBERS[cls][0]
    base = _json(_flood(df, STATUS))
    _assert_ringed(_selection(_browser_figure(base, df, site), base), cls, *_place(df, site))


@needs_node
def test_r1_browser_replaces_the_ring_the_server_drew():
    df = _gauges(ALL_IDS)
    base = _json(_flood(df, STATUS))
    drawn = _json(_flood(df, STATUS, selected_gauge="b"))
    selection = _selection(_browser_figure(drawn, df, "a"), base)
    _assert_ringed(selection, "major", *_place(df, "a"))


@needs_node
def test_r1_browser_clears_every_ring_when_nothing_is_selected():
    df = _gauges(ALL_IDS)
    drawn = _json(_flood(df, STATUS, selected_gauge="a"))
    assert _browser_figure(drawn, df, None)["data"] == _json(_flood(df, STATUS))["data"]


@pytest.mark.parametrize("where", ["server", pytest.param("browser", marks=needs_node)])
def test_r1_r3_ring_uses_the_class_that_is_drawn(where):
    """Flooding now without a forecast: the dot is drawn as major, so the selection is too."""
    df, status = _gauges(["a"]), status_of({"a": ("major", "no_data")})
    base = _json(_flood(df, status))
    figure = (_json(_flood(df, status, selected_gauge="a")) if where == "server"
              else _browser_figure(base, df, "a", status=status))
    _assert_ringed(_selection(figure, base), "major", *_place(df, "a"))


@pytest.mark.parametrize("where", ["server", pytest.param("browser", marks=needs_node)])
def test_r1_percentile_mode_keeps_the_orange_highlight(where):
    df = _gauges(ALL_IDS)
    base = _json(mc.ModernMapComponent().create_gauge_map(df))
    figure = (_json(mc.ModernMapComponent().create_gauge_map(df, selected_gauge="a"))
              if where == "server" else _browser_figure(base, df, "a", mode="percentile"))
    assert [(s[2], s[3]) for s in _selection(figure, base)] == [(28, ORANGE), (16, ORANGE)]


def test_r1_browser_highlight_reads_the_color_mode():
    assert "map-color-mode" in _ids(_highlight())


# ------------------------------------------------------------------------ R2
def _unusable(note):
    return "can't be used" in note.replace("\u2019", "'")


@pytest.mark.parametrize("state", ["fresh", "late"])
@pytest.mark.parametrize("sites", [{}, {"1": "no_data"}, {"1": "no_data", "2": "no_level"}])
def test_r2_note_gives_no_counts_without_any_real_category(sites, state):
    note = fs.status_note(status_of(sites, state))
    assert _unusable(note), note
    assert not re.search(r"(?<![\d:])0(?![\d:])|\bno (gauges|flooding)\b|\d+ gauge", note, re.I), note


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("cls", ["none", "action", "minor", "moderate", "major"])
def test_r2_one_real_category_in_either_view_is_enough_for_counts(cls, view):
    pair = ("no_data", cls) if view == "forecast" else (cls, "no_data")
    note = fs.status_note(status_of({"1": pair, "2": "no_data"}))
    assert not _unusable(note)
    assert "forecast to flood" in note and "flooding now" in note


# ------------------------------------------------------------------------ R3
@pytest.mark.parametrize("now,forecast", itertools.product(CLASSES, CLASSES))
def test_r3_display_class_for_every_pair_of_classes(now, forecast):
    status = status_of({"a": (now, forecast)})
    replaced = now in FLOODING and forecast in ("no_data", "no_level")
    assert tuple(fs.display_class(status, "a", "forecast")) == (
        (now, "now") if replaced else (forecast, "forecast"))
    assert tuple(fs.display_class(status, "a", "now")) == (now, "now")


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("status", [None, status_of({}, "waiting", None), STATUS])
def test_r3_display_class_of_an_unknown_gauge(status, view):
    assert tuple(fs.display_class(status, "unknown", view)) == ("no_level", view)


@pytest.mark.parametrize("cls", FLOODING)
@pytest.mark.parametrize("forecast,other", [("no_data", "No current forecast"),
                                            ("no_level", "No flood level known")])
def test_r3_map_draws_and_describes_the_current_class(cls, forecast, other):
    fig = _flood(_gauges(["a", "b"]), status_of({"a": (cls, forecast), "b": "none"}))
    cfg = mc.FLOOD_CLASS_CONFIG[cls]
    trace = next(t for t in _legend(fig) if "a" in [r[0] for r in _rows(t)])
    assert trace.name == f"{cfg['label']} (1)"
    assert trace.marker.color == cfg["color"] and _sizes(trace)[0] == cfg["size"]
    assert _row(fig, "a")[9:12] == [cfg["label"], "Now", f"Forecast peak: {other}"]
    assert _row(fig, "b")[9:12] == ["No flooding", "Forecast peak", "Now: No flooding"]


def test_r3_now_view_is_never_replaced_by_the_forecast():
    fig = _flood(_gauges(["a"]), status_of({"a": ("no_data", "major")}), "now")
    assert _row(fig, "a")[9:12] == ["No current reading", "Now", "Forecast peak: Major flooding"]


# ------------------------------------------------------------------------ R4
@pytest.mark.parametrize("view", VIEWS)
def test_r4_hide_box_keeps_every_flooding_gauge(view):
    pairs = {f"{now}|{forecast}": (now, forecast)
             for now, forecast in itertools.product(CLASSES, CLASSES)}
    gauges = json.loads(_gauges(list(pairs)).to_json(orient="records"))
    shown = _shown(_map(**{"gauges-store.data": gauges, "flood-status-store.data": status_of(pairs),
                           "flood-view.value": view, "flood-hide-no-level.value": ["hide"]}))
    assert shown == {site for site, (now, forecast) in pairs.items()
                     if now in FLOODING or forecast in FLOODING
                     or (forecast if view == "forecast" else now) != "no_level"}


# ------------------------------------------------------------------------ R5
LAT, LON, KM = 38.5, -121.1, 1 / 111.2


def _named(lid, name, km=0.0, usgs_id="", **levels):
    gauge = dict(noaa_gauge(lid, lat=LAT + km * KM, lon=LON), name=name)
    return gauge, noaa_detail(lid, usgs_id, lat=LAT + km * KM, lon=LON, **levels)


def _match(gauges, stations, crosswalk=None):
    return fs.match_gauges([g for g, _ in gauges], {d["lid"]: d for _, d in gauges}, stations,
                           crosswalk or {})


def _by_place(noaa_name, station_name, km=0.0):
    return bool(_match([_named("AAAA1", noaa_name, km)], {"1": (LAT, LON, station_name)}))


@pytest.mark.parametrize("noaa_name,station_name", [
    ("Deer Creek above Scott Road", "DEER C NR SLOUGHHOUSE CA"),
    ("North Fork Clearwater River near Canyon", "NF CLEARWATER R NR CANYON RANGER STATION ID"),
    ("N.F. Clearwater River", "N F CLEARWATER RIVER"),
    ("M. Fk. Flathead River", "MIDDLE FORK FLATHEAD RIVER NEAR WEST GLACIER MT"),
    ("Upper Klamath Lake", "UP KLAMATH LK"),
    ("LOWER SNAKE RIVER", "Snake River"),
    ("Deer, Creek", "deer creek")])
def test_r5_same_river_at_the_same_place_matches(noaa_name, station_name):
    assert _by_place(noaa_name, station_name)


@pytest.mark.parametrize("noaa_name,station_name", [
    ("Sacramento River at Moulton Weir", "MOULTON WEIR SPILL TO BUTTE BASIN CA"),
    ("Deer Creek", "DEERFIELD CREEK"),
    ("Deer Creek", "ELK CREEK NR DEER CREEK"),
    ("North Fork", "SOUTH FORK"),                    # nothing left to compare
    ("", ""), (None, None), ("Deer Creek", None), (None, "DEER CREEK"),
    ("Deer Creek", float("nan"))])
def test_r5_another_or_unknown_river_does_not_match(noaa_name, station_name):
    assert not _by_place(noaa_name, station_name)


@pytest.mark.parametrize("km,matched", [(0.0, True), (0.09, True), (0.11, False), (1.0, False)])
def test_r5_limit_is_100_m(km, matched):
    assert _by_place("Deer Creek", "DEER C", km) is matched


def test_r5_no_match_by_place_without_station_names():
    assert _match([_named("AAAA1", "Deer Creek")], {"1": (LAT, LON)}) == {}


def test_r5_named_stations_still_match_by_id():
    gauges = [_named("AAAA1", "Deer Creek", km=1.5, usgs_id="1")]
    assert set(_match(gauges, {"1": (LAT, LON, "ELK CREEK")})) == {"1"}


def test_r5_nearest_station_is_used():
    stations = {"1": (LAT + 0.08 * KM, LON, "DEER C AT A"), "2": (LAT + 0.02 * KM, LON, "DEER C AT B")}
    for order in (stations, dict(reversed(stations.items()))):
        assert set(_match([_named("AAAA1", "Deer Creek")], order)) == {"2"}


def test_r5_gauge_whose_noaa_id_is_too_far_away_can_match_by_place():
    stations = {"1": (LAT + 1, LON, "DEER C"), "2": (LAT, LON, "DEER C")}
    assert set(_match([_named("AAAA1", "Deer Creek", usgs_id="1")], stations)) == {"2"}


def test_r5_match_carries_the_flood_level():
    out = _match([_named("AAAA1", "Deer Creek", minor=(9.0, -9999))], {"1": (LAT, LON, "DEER C")})
    assert out == {"1": {"lid": "AAAA1", "has_flood_level": True}}


@pytest.mark.parametrize("source", ["noaa", "crosswalk"])
@pytest.mark.parametrize("place_first", [True, False])
def test_r5_never_displaces_a_match_by_id(source, place_first):
    """The gauge matched by place is nearer and has a flood level, but the id wins."""
    by_id = _named("ZZZZ1", "Deer Creek", km=1.5, usgs_id="1" if source == "noaa" else "")
    by_place = _named("AAAA1", "Deer Creek", minor=(9.0, -9999))
    gauges = [by_place, by_id] if place_first else [by_id, by_place]
    out = _match(gauges, {"1": (LAT, LON, "DEER C")}, {"ZZZZ1": "1"} if source == "crosswalk" else {})
    assert out["1"]["lid"] == "ZZZZ1"


@settings(max_examples=100, deadline=None, derandomize=True)
@given(st.lists(st.tuples(st.sampled_from(["", "s0", "s1", "s2"]), st.integers(0, 30), st.booleans()),
                max_size=6))
def test_r5_names_only_ever_add_matches(rows):
    """Every match found without names is found, unchanged, with them."""
    gauges = [_named(f"L{i}", "Deer Creek", km / 10, usgs_id, **({"minor": (9.0, 1.0)} if level else {}))
              for i, (usgs_id, km, level) in enumerate(rows)]
    places = {f"s{i}": (LAT + i * KM, LON) for i in range(3)}
    before = _match(gauges, places)
    after = _match(gauges, {s: (*p, "DEER C") for s, p in places.items()})
    assert before.items() <= after.items()


def test_r5_committed_gauge_map_has_the_two_examples_right():
    # Needs config/nwps_gauges.json to be rebuilt with the new rule.
    data = json.loads((ROOT / "config" / "nwps_gauges.json").read_text())
    assert data.get("11335700", {}).get("lid") == "OTTC1"
    assert "CLSC1" not in {entry["lid"] for entry in data.values()}


# ------------------------------------------------------------ R6, and all class labels
LABELS = {"major": "Major flooding", "moderate": "Moderate flooding", "minor": "Minor flooding",
          "action": "Near flood stage", "none": "No flooding", "no_data": "No current data",
          "no_level": "No flood level known"}


@pytest.mark.parametrize("cls,label", LABELS.items())
def test_r6_class_labels(cls, label):
    assert mc.FLOOD_CLASS_CONFIG[cls]["label"] == label


# ------------------------------------------------------------------------ R7
BANNER = "flood-expired-banner"
R7_INPUTS = {"percentile-refresh-interval", "flood-status-store", "map-color-mode"}
CSS = "".join(p.read_text() for p in sorted((ROOT / "assets").glob("*.css")))
# The banner may be shown by its own props or by a CSS rule on the body class.
CSS_SHOWS_BANNER = re.search(r"flood-expired\b(?!-)[^{}]*flood-expired-banner[^{}]*\{[^}]*display", CSS)


def _expiry():
    return _clientside(lambda c: R7_INPUTS <= {i["id"] for i in c["inputs"]})


def _expired(status, now, mode="flood", body=()):
    """(banner visible, map grayed) after the browser-side check."""
    callback = _expiry()
    out = _browser(callback, {"percentile-refresh-interval.n_intervals": 5, "map-color-mode.value": mode,
                              "flood-status-store.data": status}, now, body)
    layout_banner = _find(_get_layout(), BANNER)
    props = {p: getattr(layout_banner, p, None) for p in ("style", "className", "hidden")}
    names = _outputs(callback["output"])
    values = out["result"] if callback["output"].startswith("..") else [out["result"]]
    for name, value in zip(names, values or []):
        if name.startswith(BANNER + ".") and value != NO_UPDATE:
            props[name.split(".")[1]] = value
    touched = out["dom"].get(BANNER, {})
    props["style"] = {**(props["style"] or {}), **touched.get("style", {})}
    if touched.get("hidden") is not None:
        props["hidden"] = touched["hidden"]
    grayed = "flood-expired" in out["body"]
    hidden = (props["style"].get("display") == "none" or props["hidden"]
              or {"d-none", "hidden"} & set((props["className"] or "").split()))
    return (grayed if CSS_SHOWS_BANNER else not hidden), grayed


def test_r7_banner_is_in_the_layout_with_a_message():
    banner = _find(_get_layout(), BANNER)
    assert banner is not None
    assert _text(banner).strip()


def test_r7_check_runs_in_the_browser_from_the_three_inputs():
    assert R7_INPUTS <= {i["id"] for i in _expiry()["inputs"]}


def test_r7_the_body_class_has_a_style():
    assert re.search(r"\.flood-expired\b(?!-)", CSS)


@needs_node
@pytest.mark.parametrize("age,expired", [
    (timedelta(0), False), (timedelta(hours=2, minutes=59), False), (timedelta(hours=3), False),
    (timedelta(hours=3, seconds=1), True), (timedelta(days=2), True)])
def test_r7_expires_after_three_hours(age, expired):
    """The stored state still says fresh: the page has not heard from the server since."""
    fetched = FETCHED.replace(microsecond=123456)    # isoformat() writes six decimals
    assert _expired(status_of({"a": "none"}, fetched_at=fetched), fetched + age) == (expired, expired)


@needs_node
def test_r7_old_data_is_ignored_in_percentile_mode():
    assert _expired(STATUS, FETCHED + timedelta(hours=9), mode="percentile") == (False, False)


@needs_node
@pytest.mark.parametrize("status", [None, status_of({}, "waiting", None)])
def test_r7_no_data_yet_is_not_expired_and_does_not_fail(status):
    assert _expired(status, FETCHED) == (False, False)


@needs_node
@pytest.mark.parametrize("age,mode", [(0, "flood"), (9, "percentile")])
def test_r7_clears_again(age, mode):
    """New data, or leaving flood mode, takes the gray off."""
    now = FETCHED + timedelta(hours=age)
    assert _expired(STATUS, now, mode, body=["flood-expired"]) == (False, False)


# --------------------------------------------------- gaps found by mutation testing
def test_gap_flood_store_follows_the_refresh_interval():
    _, spec = _callback("flood-status-store.data", needs="map-color-mode.value")
    assert "percentile-refresh-interval.n_intervals" in _inputs(spec)


def test_gap_only_no_data_has_a_white_center():
    figure = _flood(_gauges(ALL_IDS), STATUS)
    white = [t for t in figure.data if t.marker.color is not None and min(_rgb(t.marker.color)) >= 240]
    assert {lat for t in white for lat in t.lat} == {_place(_gauges(ALL_IDS), "e")[0]}


@pytest.mark.parametrize("state,warned", [("fresh", False), ("late", True)])
def test_gap_age_warning_only_when_late(state, warned):
    note = fs.status_note(status_of({"1": "none"}, state))
    assert ("more than an hour" in note) is warned


@pytest.mark.parametrize("utc_hour,pacific", [(16, "8:05 AM"), (23, "3:05 PM"), (8, "12:05 AM")])
def test_gap_note_gives_the_pacific_hour(utc_hour, pacific):
    fetched = datetime(2027, 1, 2, utc_hour, 5, tzinfo=timezone.utc)
    note = fs.status_note(status_of({"1": "none"}, fetched_at=fetched))
    assert re.search(rf"(?<!\d){pacific}", note), note


def _tooltip(row):
    from usgs_dashboard.data import png_cache_manager
    with patch.object(png_cache_manager, "exists", return_value=False):
        return app_module.update_map_tooltip_store({"points": [{"customdata": row}]})[1]


@pytest.mark.parametrize("view,lines", [
    ("forecast", ("Forecast peak", "Major flooding", "Now: No flooding")),
    ("now", ("Now", "No flooding", "Forecast peak: Major flooding"))])
def test_gap_hover_card_shows_both_flood_lines(view, lines):
    row = _row(_flood(_gauges(["a"]), status_of({"a": ("none", "major")}), view), "a")
    text = " ".join(_text(_tooltip(row)).split())
    assert f"{lines[0]} {lines[1]}" in text and lines[2] in text


def test_gap_unusable_data_falls_back_to_waiting(mgr, fetch):                # noqa: F811
    class Unreadable(list):
        def __iter__(self):
            raise RuntimeError("unusable")

    fetch.return_value = Unreadable([1])
    mgr.refresh_flood_status()
    out = mgr.get_flood_status()
    assert out == {"state": "waiting", "fetched_at": None, "sites": GREY}


def test_gap_exact_request_parameters(client, noaa):                         # noqa: F811
    from urllib.parse import parse_qsl, urlsplit
    client.fetch_gauges()
    query = dict(parse_qsl(urlsplit(noaa.calls[0][0]).query))
    assert {k: float(v) for k, v in query.items() if k != "srid"} == {
        "bbox.xmin": -125, "bbox.ymin": 31, "bbox.xmax": -105, "bbox.ymax": 52}
    assert query["srid"] == "EPSG_4326"


@pytest.mark.parametrize("category,logged", [("brand_new", True), ("not_defined", False),
                                             ("obs_not_current", False), ("major", False)])
def test_gap_only_unknown_categories_are_logged(caplog, category, logged):
    caplog.set_level(logging.WARNING)
    fs.build_flood_status([noaa_gauge("AAAA1", category)],
                          {"1": {"lid": "AAAA1", "has_flood_level": True}}, FETCHED, FETCHED)
    assert (category in caplog.text) is logged
    assert bool(caplog.records) is logged
