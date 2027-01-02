"""Public dashboard, P12 (the gauge list stays on the server) and P13 (ended forecasts are not drawn).

Spec: docs/superpowers/plans/2027-01-02-public-dashboard.md. Written before the implementation, by
an agent that does not implement it. No network: a real USGSDataManager runs on a mocked adapter.
Callbacks are found by output id. Browser-side code runs in node (skipped without node).

`READING:` marks a place where the plan leaves room and says which reading the test takes.
"""
import json
import subprocess
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest
from dash import no_update
from hypothesis import given, settings
from hypothesis import strategies as st
from plotly.io.json import to_json_plotly

import manage_cache as mc
from tests.test_flood_app import _callback, _callbacks, _outputs, _run, app_module
from tests.test_flood_data_manager import new_manager                        # noqa: F401
from tests.test_flood_levels_plot import record
from tests.test_flood_review_fixes import (NODE, NO_UPDATE, _browser, _clientside, _highlight,
                                           _numbers, needs_node)
from tests.test_plot_cache_render_time_forecasts import (
    _current_year, _forecast_traces, _graph_figure, _levels, _stats)
from tests.test_png_all_forecasts import _publish, _recent, _recent_lines, _stamps, _texts
from tests.verification_ui_helpers import tree_text
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import data_manager as dm_module
from usgs_dashboard.data import plot_cache_manager, png_cache_manager
from usgs_dashboard.data.data_manager import USGSDataManager

PACIFIC = "America/Los_Angeles"
STORE = "gauges-store.data"
SITE, BARE, CANADIAN = "14187500", "99000001", "08NM116"
# The columns the browser was sent until now, in the plan's words "same columns".
COLUMNS = ["site_id", "station_number", "station_name", "state", "latitude", "longitude", "drainage_area",
           "station_status", "huc_code", "basin", "nwrfc_id", "color", "catchment_area", "site_no",
           "station_nm", "name", "status"]


# ------------------------------------------------------------------ stations and managers
def stations():
    """Four gauges; BARE has no optional value at all, so missing values reach every callback."""
    def row(number, state, lat, lon, **extra):
        return {"station_number": number, "name": f"RIVER {number}", "agency": "USGS", "state": state,
                "latitude": lat, "longitude": lon, "huc_code": None, "basin": None,
                "catchment_area": None, **extra}
    return pd.DataFrame([
        row(SITE, "OR", 44.7, -122.8, huc_code="17090006", basin="Willamette", catchment_area=1000.0),
        row("12149000", "WA", 47.7, -121.9, huc_code="17110006", basin="Snoqualmie", catchment_area=1562.0),
        row(BARE, "OR", 42.1, -119.9),
        row(CANADIAN, "BC", 49.5, -119.5, catchment_area=795.0)])


@pytest.fixture(autouse=True)
def _environment(tmp_path, monkeypatch):
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    # One request instead of one per state in parallel, so that the order is always the same.
    monkeypatch.setattr(dm_module, "TARGET_STATES", [])


@pytest.fixture
def process(new_manager):                                                    # noqa: F811
    """Makes the data manager of a server process that has just started: nothing loaded yet."""
    def make(frame=None, fails=False):
        dm = new_manager()
        if fails:
            dm.adapter.get_stations.side_effect = RuntimeError("down")
        else:
            dm.adapter.get_stations.side_effect = lambda **_: (stations() if frame is None else frame).copy()
        dm.adapter.get_active_station_numbers.return_value = {SITE, CANADIAN}
        for name, value in {
                "get_current_year_data": _current_year(), "get_flow_statistics": _stats(),
                "get_streamflow_data": record().assign(discharge=lambda d: d.discharge_cfs), "get_realtime_data": pd.DataFrame(),
                "get_data_source_info": {"source_name": "Test"}, "get_flood_levels": None,
                "flood_peak_flow_missing": False, "get_recent_verification": {"status": "disabled"},
                "get_nwrfc_forecasts": [], "get_resid_cast_forecasts": [],
                "get_blended_forecasts": [], "get_ensemble_forecasts": []}.items():
            setattr(dm, name, MagicMock(return_value=value))
        return dm
    return make


def expected_records(dm):
    """What the browser used to hold: the slim columns, with null for every missing value."""
    frame = dm.load_regional_gauges()
    return [{c: None if pd.isna(row[c]) else row[c] for c in COLUMNS if c in frame.columns}
            for row in frame.to_dict("records")]


def strict_json(value):
    return json.loads(json.dumps(value, allow_nan=False))


def load(monkeypatch, dm):
    monkeypatch.setattr(app_module, "data_manager", dm)
    key, spec = _callback(STORE, needs="url.pathname")
    return _run(key, spec, "url.pathname", {"url.pathname": "/"})


# ------------------------------------------------------------------ P12: the store
def test_p12_the_store_holds_only_the_number_of_gauges(process, monkeypatch):
    many = pd.concat([stations().assign(station_number=lambda d: d.station_number + f"-{i}")
                      for i in range(100)], ignore_index=True)
    out = load(monkeypatch, process(many))
    assert out[STORE] == {"count": 400}
    assert json.dumps(out[STORE])                                # a plain int, not a numpy one
    assert out["site-limit-store.data"] == 400
    assert len(to_json_plotly(out)) < 2000, "the list must not travel in another output either"


@pytest.mark.parametrize("state", ["empty", "fails"])
def test_p12_the_store_is_empty_when_loading_failed(process, monkeypatch, state):
    dm = process(frame=pd.DataFrame()) if state == "empty" else process(fails=True)
    assert load(monkeypatch, dm)[STORE] == []


# ------------------------------------------------------------------ P12: gauge_records
def test_p12_records_are_the_ones_the_browser_used_to_get(process):
    # READING: "missing values as before" is null, which is what the callbacks got back from the
    # browser. A NaN kept on the server would print as "NWRFC nan" in the plot titles.
    dm = process()
    records = dm.gauge_records()                                 # not loaded before this call
    assert isinstance(records, list)
    assert strict_json(records) == expected_records(dm)
    assert records[2]["nwrfc_id"] is None and records[2]["drainage_area"] is None


def test_p12_a_column_of_bytes_is_sent_as_missing(process):
    dm = process(stations().assign(huc_code=b"\x00\x01"))
    assert {r["huc_code"] for r in strict_json(dm.gauge_records())} == {None}


def test_p12_changing_a_copy_does_not_change_what_others_get(process):
    dm = process()
    want = strict_json(dm.gauge_records())
    mine = dm.gauge_records()
    mine[0]["station_name"] = "changed"
    mine[1].clear()
    del mine[2:]
    assert strict_json(dm.gauge_records()) == want


def test_p12_stations_are_fetched_once_and_records_follow_a_reload(process):
    dm = process()
    dm.gauge_records(), dm.gauge_records()
    assert dm.adapter.get_stations.call_count == 1
    dm.adapter.get_stations.side_effect = lambda **_: stations().iloc[:2].assign(name="RENAMED")
    dm.load_regional_gauges(refresh=True)
    assert [r["station_name"] for r in dm.gauge_records()] == ["RENAMED"] * 2


def test_p12_records_never_raise_and_recover_after_a_failure(process, monkeypatch):
    dm = process(fails=True)
    assert dm.gauge_records() == []
    with monkeypatch.context() as m:
        m.setattr(dm, "load_regional_gauges", MagicMock(side_effect=RuntimeError("down")))
        assert dm.gauge_records() == []
    # READING: a failure is not remembered; the next request tries again.
    dm.adapter.get_stations.side_effect = lambda **_: stations()
    assert len(dm.gauge_records()) == 4


# ------------------------------------------------------------------ P12: gauge_list
def test_p12_gauge_list(process, monkeypatch):
    dm = process()
    monkeypatch.setattr(app_module, "data_manager", dm)
    given_list = [{"site_id": "1"}]
    assert app_module.gauge_list(given_list) is given_list
    assert app_module.gauge_list(None) == app_module.gauge_list([]) == []
    dm.adapter.get_stations.assert_not_called()
    assert app_module.gauge_list({"count": 4}) == dm.gauge_records() != []


# ------------------------------------------------------------------ P12: every callback behaves as before
MAP = ("gauge-map.figure", STORE)
PLOTS = ("multi-plot-container.children", "selected-gauge-store.data")
SELECT = "selected-gauge-store.data"
CASES = {   # name: (output, one of its inputs, what triggered it, values)
    "map": (*MAP, STORE, {}),
    "map, search by NWRFC id": (*MAP, "search-input.value", {"search-input.value": "crnw"}),
    "map, filtered": (*MAP, "state-filter.value", {"state-filter.value": ["OR", "BC"],
                                                   "drainage-area-filter.value": [1, 500]}),
    "map, flood mode": (*MAP, "map-color-mode.value", {"map-color-mode.value": "flood"}),
    "click": (SELECT, "gauge-map.clickData", "gauge-map.clickData",
              {"gauge-map.clickData": {"points": [{"customdata": [BARE]}]}}),
    "click, unknown": (SELECT, "gauge-map.clickData", "gauge-map.clickData",
                       {"gauge-map.clickData": {"points": [{"customdata": ["nope"]}]}}),
    "station address": (SELECT, "url.pathname", STORE, {"url.pathname": f"/station/{SITE}"}),
    "site address": (SELECT, "url.pathname", "url.search", {"url.search": f"?site={CANADIAN}"}),
    "address, unknown": (SELECT, "url.pathname", STORE, {"url.pathname": "/station/nope"}),
    "plots": (*PLOTS, SELECT, {SELECT: SITE}),
    "plots, gauge without NWRFC id": (*PLOTS, SELECT, {SELECT: BARE}),
    "period of record": ("annual-summary-container.children", "annual-summary-requested.data",
                         "annual-summary-requested.data", {SELECT: BARE, "annual-summary-requested.data": True}),
    "volume card": ("wyv-graph.figure", "annual-summary-requested.data", "annual-summary-requested.data",
                    {SELECT: SITE, "annual-summary-requested.data": True}),
    "filter summary": ("filter-summary-text.children", STORE, STORE, {}),
    "real-time note": ("realtime-filter-info.children", STORE, STORE, {}),
}
BASE = {"map-color-mode.value": "percentile", "flood-view.value": "forecast", "flood-hide-no-level.value": [],
        "flood-status-store.data": None, "url.pathname": "/", "url.search": "", SELECT: None,
        "percentile-bands-store.data": {}, "basin-boundaries-checklist.value": [], "search-input.value": "",
        "station-status-filter.value": "all", "chart-height-dropdown.value": 600,
        "plot-options-checklist.value": [], "history-mode-store.data": None, "flow-unit-store.data": "cfs",
        "dark-mode-store.data": False, "window-width-store.data": 1200}


def find_case(name):
    """Like _callback, but for callbacks that need not have the store as an input."""
    output, needs, _, _ = CASES[name]
    return _callback(output, needs=needs)


def respond(monkeypatch, name, dm, gauges):
    """One callback's response as sent to the browser, without the plot's time stamp."""
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", plot_cache_manager.PLOT_CACHE_DIR + "_")  # empty
    monkeypatch.setattr(app_module, "data_manager", dm)
    monkeypatch.setattr(app_module.map_component, "last_center", {"lat": 45.0, "lon": -120.0})
    monkeypatch.setattr(app_module.map_component, "last_zoom", 5)
    key, spec = find_case(name)
    out = _run(key, spec, CASES[name][2], {**BASE, **CASES[name][3], STORE: gauges})
    out.pop("plot-cache-meta-store.data", None)
    return {k: "no update" if v is no_update else json.loads(to_json_plotly(v)) for k, v in out.items()}


def records_in(node):
    """Gauge records anywhere in a response."""
    if isinstance(node, dict):
        return int("site_id" in node) + sum(map(records_in, node.values()))
    return sum(map(records_in, node)) if isinstance(node, list) else 0


def test_p12_no_other_callback_sends_the_list(process, monkeypatch):
    """Callbacks that read the store and have no case above, such as one added with the change."""
    monkeypatch.setattr(app_module, "data_manager", process())
    covered = {find_case(name)[0] for name in CASES}
    for key, spec in app_module.app.callback_map.items():
        reads = {f"{i['id']}.{i['property']}" for i in spec["inputs"] + spec["state"]}
        if spec.get("callback") is not None and STORE in reads and key not in covered:
            out = _run(key, spec, SELECT, {**BASE, SELECT: SITE, STORE: {"count": 4}})
            assert records_in(json.loads(to_json_plotly(
                [v for v in out.values() if v is not no_update]))) <= 1, key


@pytest.mark.parametrize("name", CASES)
def test_p12_same_response_from_the_marker_as_from_the_list(process, monkeypatch, name):
    """The marker goes to a process that has loaded nothing yet, as after a restart."""
    loaded = process()
    before = respond(monkeypatch, name, loaded, expected_records(loaded))
    after = respond(monkeypatch, name, process(), {"count": 4})
    assert after == before
    assert records_in(after) <= 1, "the response carries the gauge list"


def test_p12_a_process_that_cannot_load_answers_as_with_no_gauges(process, monkeypatch):
    for name in CASES:
        nothing = respond(monkeypatch, name, process(fails=True), [])
        assert respond(monkeypatch, name, process(fails=True), {"count": 4}) == nothing, name


# ------------------------------------------------------------------ P12: the browser-side code
def page(monkeypatch, dm, site, **values):
    """Values by 'id.prop' in the browser after `site` was selected by its address."""
    monkeypatch.setattr(app_module, "data_manager", dm)
    held = {**BASE, "url.search": f"?site={site}", STORE: {"count": 4}, **values}
    for output, needs in ((SELECT, "url.pathname"), MAP):
        key, spec = _callback(output, needs=needs)
        held.update({k: v for k, v in _run(key, spec, STORE, held).items() if v is not no_update})
    held["gauge-map.figure"] = json.loads(held["gauge-map.figure"].to_json())
    return held


def fill(callback, held):
    """Add values the callback reads from a server callback this file doesn't know about."""
    for item in callback["inputs"] + callback["state"]:
        prop = f"{item['id']}.{item['property']}"
        writers = [] if prop in held else [(k, s) for k, s in _callbacks(prop) if s.get("callback")]
        for key, spec in writers[:1]:
            held.update({k: v for k, v in _run(key, spec, SELECT, held).items() if v is not no_update})
    return held


@needs_node
@pytest.mark.parametrize("mode", ["percentile", "flood"])
def test_p12_a_click_still_marks_the_gauge_on_the_map(process, monkeypatch, mode):
    held = page(monkeypatch, process(), BARE, **{"map-color-mode.value": mode})
    figure = held["gauge-map.figure"]                            # as it was before the click
    figure["data"] = [t for t in figure["data"] if t.get("name") not in ("Selected Gauge", "Selection Outer Ring")]
    out = _browser(_highlight(), fill(_highlight(), held))["result"]
    assert out != NO_UPDATE
    marks = [t for t in out["data"] if t not in figure["data"]]
    assert len(marks) >= 2, "no mark around the selected gauge"
    for trace in marks:
        assert (_numbers(trace["lat"])[0], _numbers(trace["lon"])[0]) == pytest.approx((42.1, -119.9))


ZOOM = r"""
const job = JSON.parse(require('fs').readFileSync(0, 'utf8')), calls = [], later = globalThis.setTimeout;
globalThis.window = globalThis;
globalThis.setTimeout = f => later(f, 0);
window.location = job.location;
window.Plotly = {relayout: (gd, change) => { calls.push(change); return Promise.resolve(); }};
globalThis.document = {querySelector: () => job.gd, getElementById: () => job.gd, querySelectorAll: () => [job.gd]};
window.dash_clientside = {no_update: null, callback_context: {triggered: [], triggered_id: undefined}};
job.scripts.forEach(s => (0, eval)(s));
window.dash_clientside[job.ns][job.name](...job.args);
process.on('exit', () => console.log(JSON.stringify(calls)));
"""


@needs_node
@pytest.mark.parametrize("filters", [{}, {"state-filter.value": ["WA"]}], ids=["shown", "filtered out"])
def test_p12_a_site_address_still_zooms_to_the_gauge(process, monkeypatch, filters):
    # READING: "as before" includes a linked gauge that the filters hide; the map went there too.
    held = page(monkeypatch, process(), BARE, **filters)
    figure = held["gauge-map.figure"]
    assert (BARE in {row[0] for t in figure["data"] for row in t.get("customdata") or []}) is (not filters)
    callback = _clientside(lambda c: "deep-link-zoom-dummy.data" in _outputs(c["output"]))
    fill(callback, held)
    drawn = [{**t, "lat": _numbers(t["lat"]), "lon": _numbers(t["lon"])} for t in figure["data"]]
    function = callback["clientside_function"]
    job = {"scripts": list(app_module.app._inline_scripts), "ns": function["namespace"],
           "name": function["function_name"], "gd": {"data": drawn, "layout": figure["layout"]},
           "location": {"pathname": "/", "search": held["url.search"], "origin": "http://localhost"},
           "args": [held.get(f"{i['id']}.{i['property']}") for i in callback["inputs"] + callback["state"]]}
    done = subprocess.run([NODE, "-e", ZOOM], input=json.dumps(job), capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-1500:]
    calls = json.loads(done.stdout)
    assert len(calls) == 1, "the map did not move to the linked gauge"
    assert calls[0]["map.center"] == pytest.approx({"lat": 42.1, "lon": -119.9})


# ------------------------------------------------------------------ P13: current_runs
NOW = datetime(2027, 1, 3, 5, 0, tzinfo=timezone.utc)            # Jan 2, 21:00 in the Pacific zone
TODAY = pd.Timestamp("2027-01-02")


def current_runs(runs, **now):
    # Through an instance, so that a static and an ordinary method both work.
    return object.__new__(USGSDataManager).current_runs(runs, **now)


def ending(*times, **extra):
    return {"run_date": "2026-12-25", "data": pd.DataFrame({"datetime": list(times), "discharge_cfs": 1.0}), **extra}


def days(last, n=10):
    return pd.date_range(end=last, periods=n, freq="D")


def test_p13_times_without_a_zone_are_taken_as_they_are():
    for last, kept in [("2027-01-01", False), ("2027-01-02", True), ("2027-01-03", True),
                       ("2027-01-01 23:45", False), ("2027-01-02 00:00", True)]:
        run = ending(*days(pd.Timestamp(last)))
        assert [r is run for r in current_runs([run], now=NOW)] == [True] * kept, last


@pytest.mark.parametrize("last,now,kept", [
    ("2027-01-02T07:59Z", NOW, False),                           # Jan 1, 23:59 PST
    ("2027-01-02T08:00Z", NOW, True),
    ("2027-01-01T23:30-08:00", NOW, False),
    ("2026-07-01T06:59Z", datetime(2026, 7, 2, 6, 30, tzinfo=timezone.utc), False),     # PDT: -7 h
    ("2026-07-01T07:00Z", datetime(2026, 7, 2, 6, 30, tzinfo=timezone.utc), True)])
def test_p13_times_with_a_zone_are_converted_to_pacific(last, now, kept):
    run = ending(*days(pd.Timestamp(last)))
    assert len(current_runs([run], now=now)) == kept


def test_p13_order_is_kept_and_the_input_is_not_changed():
    runs = [ending(*days(TODAY + timedelta(days=d)), name=d) for d in (3, -1, 0, -90, 9)]
    frames = [r["data"].copy() for r in runs]
    assert [r["name"] for r in current_runs(runs, now=NOW)] == [3, 0, 9]
    assert [r["name"] for r in runs] == [3, -1, 0, -90, 9]
    for run, frame in zip(runs, frames):
        pd.testing.assert_frame_equal(run["data"], frame)


def test_p13_the_last_time_is_the_latest_one():
    # READING: rows out of order, a gap in the times, and times given as text are all usable.
    runs = [ending(TODAY, TODAY - timedelta(days=3)), ending(TODAY, pd.NaT), ending("2027-01-01", "2027-01-02")]
    assert len(current_runs(runs, now=NOW)) == 3


def test_p13_a_run_without_usable_dates_is_dropped_alone():
    good = ending(TODAY)
    for bad in ({}, None, "text", {"data": None}, {"data": pd.DataFrame()}, {"data": [1, 2]},
                {"data": pd.DataFrame({"discharge_cfs": [1.0]})},
                ending(), ending(pd.NaT, pd.NaT), ending("soon", "later")):
        kept = current_runs([bad, good], now=NOW)
        assert len(kept) == 1 and kept[0] is good, bad


def test_p13_nothing_gives_an_empty_list():
    assert current_runs(None) == current_runs([]) == []


@settings(max_examples=60, deadline=None)
@given(st.lists(st.integers(-20, 20), max_size=6))
def test_p13_property_keeps_exactly_the_runs_that_reach_today(offsets):
    runs = [ending(TODAY + timedelta(days=d), offset=d) for d in offsets]
    kept = current_runs(runs, now=NOW)
    assert [r["offset"] for r in kept] == [d for d in offsets if d >= 0]
    assert len(current_runs(kept, now=NOW)) == len(kept)


# ------------------------------------------------------------------ P13: the plots and hover images
GETTER = {"nwrfc": "get_nwrfc_forecasts", "resid_cast": "get_resid_cast_forecasts",
          "blended": "get_blended_forecasts", "mamba": "get_ensemble_forecasts"}
TRACE = {"nwrfc": "Forecast", "resid_cast": "ResidCast", "blended": "Blend", "mamba": "ECMWF-Mamba"}
ON_IMAGES = {"nwrfc": "NWRFC", "resid_cast": "ResidCast", "mamba": "ECMWF-Mamba"}
NO_MAMBA = "No ECMWF-Mamba Ensemble forecast available for this basin"


def pacific_today():
    return pd.Timestamp.now(PACIFIC).normalize().tz_localize(None)


def run_of(kind, last, level, n=10):
    """A run of `kind` whose last day is `last` days from today; all values are `level` cfs."""
    dates = days(pacific_today() + timedelta(days=last), n)
    issued = dates[0].date().isoformat()
    run = {"run_date": f"{issued}T16:30:00+00:00" if kind == "nwrfc" else issued,
           "data": pd.DataFrame({"datetime": dates, "discharge_cfs": level})}
    if kind in ("resid_cast", "blended"):
        run.update(source=kind, model_label="ResidCast" if kind == "resid_cast" else "Blended",
                   model_key="selection/composite" if kind == "resid_cast" else "blend")
    if kind == "mamba":
        run.update(run={"issue_date": issued}, freshness={"stale": False, "age_days": 0})
        run["data"] = run["data"].assign(q05=level, q25=level, q50=level, q75=level, q95=level)
    return run


def with_runs(dm, *specs, kinds=GETTER):
    """`specs` are (last day, level) or (last day, level, length), the same for each kind."""
    for kind in kinds:
        getattr(dm, GETTER[kind]).return_value = [run_of(kind, *spec) for spec in specs]
    return dm


def plot(monkeypatch, dm, mode=None, options=()):
    monkeypatch.setattr(app_module, "data_manager", dm)
    key, spec = _callback(*PLOTS)
    out = _run(key, spec, SELECT, {**BASE, SELECT: SITE, "history-mode-store.data": mode,
                                   "plot-options-checklist.value": list(options),
                                   STORE: [{"site_id": SITE, "station_name": "Test"}]})
    children = out["multi-plot-container.children"]
    return _graph_figure(children), tree_text(children)


@pytest.mark.parametrize("mode", [None, "all"])
def test_p13_plot_without_any_current_run(process, monkeypatch, mode):
    fig, text = plot(monkeypatch, with_runs(process(), (-1, 777.0), (-100, 778.0)), mode)
    assert _forecast_traces(fig) == []
    assert NO_MAMBA in text
    assert "experimental" not in fig.to_json()
    assert len(fig.data) > 0, "the observations stay"


def test_p13_gauge_with_no_flow_this_water_year(process, monkeypatch):
    dm = with_runs(process(), (-1, 777.0))
    dm.get_current_year_data.return_value = pd.DataFrame()       # drawn from the whole record instead
    fig, _ = plot(monkeypatch, dm)
    assert _forecast_traces(fig) == []


@pytest.mark.parametrize("mode,kinds", [*((None, [k]) for k in GETTER), ("all", list(GETTER))],
                         ids=[*GETTER, "all, long history"])
def test_p13_plot_keeps_the_run_ending_today_and_drops_the_ended_one(process, monkeypatch, mode, kinds):
    fig, text = plot(monkeypatch, with_runs(process(), (-1, 777.0), (0, 888.0), kinds=kinds), mode)
    assert {k: _levels(fig, TRACE[k]) for k in kinds} == {k: {888.0} for k in kinds}
    assert (NO_MAMBA in text) is ("mamba" not in kinds)


def test_p13_recent_means_stay_on_the_plot(process, monkeypatch):
    dm = with_runs(process(), (-1, 777.0))
    dm.get_recent_verification.return_value = _recent()
    fig, _ = plot(monkeypatch, dm, options=["recent_performance"])
    assert set(_recent_lines(fig)) == {"nwrfc", "resid_cast", "ecmwf_mamba"}
    assert 777.0 not in _levels(fig, "")


def test_p13_hover_image_without_any_current_run(process, monkeypatch):
    dm = with_runs(process(), (-1, 777.0))
    dm.get_recent_verification.return_value = _recent()
    fig, nwrfc_drawn = _publish(monkeypatch, dm)
    assert _stamps(fig) == {} and nwrfc_drawn is False
    assert not [t for t in _texts(fig) if pd.Series(t).str.contains(r"\d{4}-\d\d-\d\d").any()], "a dated key entry"
    assert set(_recent_lines(fig)) == {"nwrfc", "resid_cast", "ecmwf_mamba"}


@pytest.mark.parametrize("kind", ON_IMAGES)
def test_p13_hover_image_uses_the_newest_run_that_has_not_ended(process, monkeypatch, kind):
    # The ended run is short and was issued later, so "newest issued" alone would pick it.
    fig, _ = _publish(monkeypatch, with_runs(process(), (-1, 777.0, 3), (0, 888.0), kinds=[kind]))
    assert list(_stamps(fig)) == [ON_IMAGES[kind]]
    assert _levels(fig, TRACE[kind]) == {888.0}


def test_p13_hover_image_in_the_evening_keeps_runs_ending_today(process, monkeypatch):
    """21:30 in the Pacific zone is already tomorrow on the server, whose clock is UTC."""
    evening = (pacific_today() + timedelta(hours=21.5)).tz_localize(PACIFIC).tz_convert("UTC").to_pydatetime()

    class Evening(datetime):
        @classmethod
        def now(cls, tz=None):
            return evening.astimezone(tz) if tz else evening.replace(tzinfo=None)

    real = getattr(object.__new__(USGSDataManager), "current_runs", None)
    if real:
        monkeypatch.setattr(USGSDataManager, "current_runs", staticmethod(lambda runs, now=None: real(runs, now=evening)))
    monkeypatch.setattr(mc, "datetime", Evening)
    fig, _ = _publish(monkeypatch, with_runs(process(), (0, 888.0), kinds=ON_IMAGES))
    assert set(_stamps(fig)) == set(ON_IMAGES.values())


def test_p13_no_hover_image_from_ended_runs_alone(process):
    dm = with_runs(process(), (-1, 777.0))
    dm.get_current_year_data.return_value = pd.DataFrame()       # and nothing in the plot cache
    _, status, _, _ = mc._rebuild_png_one(SITE, dm, VisualizationManager(), force=True)
    assert status == "no_json"


def test_p13_the_getters_still_return_ended_runs(new_manager):               # noqa: F811
    dm = new_manager()
    dm._resid_cast, dm._blended_forecast = MagicMock(), MagicMock()
    dm.adapter.get_forecast_data.return_value = [run_of("nwrfc", -100, 1.0)]
    dm._resid_cast.get_forecasts.return_value = [run_of("resid_cast", -100, 1.0)]
    dm._blended_forecast.get_forecasts.return_value = [run_of("blended", -100, 1.0)]
    dm._ensemble_forecast.get_forecasts.return_value = [run_of("mamba", -100, 1.0)]
    assert [len(getattr(dm, getter)(SITE)) for getter in GETTER.values()] == [1, 1, 1, 1]
