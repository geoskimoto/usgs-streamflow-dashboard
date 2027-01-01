"""Flood mode controls and callbacks in app.py, U1-U4, U6, U7 and the app side of U5
(docs/superpowers/plans/2027-01-01-flood-map-mode.md).

Callbacks are found by output and input id, never by function name or argument position.
`_run` fills each input from `values`, then the layout's initial value, then None, and sets
Dash's own callback context. Clientside callbacks cannot run here: only their wiring is
checked and the behavior test is skipped with a reason.

No network: the flood refresh is stubbed while app is imported, and data_manager is patched.
"""
import json
from unittest.mock import patch

import pytest
from dash import dcc, no_update
from dash._callback_context import context_value
from dash._grouping import map_grouping
from dash._utils import AttributeDict
from dash.exceptions import PreventUpdate

from tests.flood_helpers import status_of
from usgs_dashboard.data.data_manager import USGSDataManager

with patch.object(USGSDataManager, "start_flood_background_refresh", create=True):
    import app as app_module
from tests.test_layout_ids import _find, _get_layout, _walk       # noqa: E402

FLOOD_IDS = ["map-color-mode", "flood-view", "flood-hide-no-level", "flood-controls",
             "flood-status-note", "flood-status-store"]
DATE_IDS = ["percentile-date-picker", "prev-date-btn", "next-date-btn"]
DISCLAIMER = ("Flood levels and status from the National Weather Service. "
              "Not for emergency decisions. Check official warnings.")

SITES = {"f": ("none", "major"), "n": ("none", "none"), "d": "no_data", "x": "no_level"}
STATUS = status_of(SITES)
GAUGES = [dict(site_id=s, station_name=f"Gauge {s}", state="WA", latitude=45.0 + i,
               longitude=-123.0 + i, station_status="Active", drainage_area=100.0,
               basin="B", huc_code="17", years_of_record=10)
          for i, s in enumerate(list(SITES) + ["unmapped"])]


@pytest.fixture(scope="module")
def layout():
    return _get_layout()


# ------------------------------------------------------------------- plumbing
def _outputs(key):
    """callback_map key -> ['id.prop', ...], without allow_duplicate suffixes."""
    parts = key[2:-2].split("...") if key.startswith("..") else [key]
    return [p.split("@")[0] for p in parts]


def _callbacks(output_prefix):
    return [(k, s) for k, s in app_module.app.callback_map.items()
            if any(o == output_prefix or o.startswith(output_prefix + ".") for o in _outputs(k))]


def _inputs(spec):
    return {f"{i['id']}.{i['property']}" for i in spec["inputs"]}


def _callback(output, needs=None):
    found = [(k, s) for k, s in _callbacks(output) if needs is None or needs in _inputs(s)]
    assert found, f"no callback writes {output}" + (f" from {needs}" if needs else "")
    return found[0]


def _run(key, spec, triggered, values):
    """Run one server callback; returns {output: value}. PreventUpdate -> all no_update."""
    function = getattr(spec.get("callback"), "__wrapped__", None)
    if function is None:
        pytest.skip(f"{_outputs(key)} is clientside: wiring checked, behavior needs a browser")
    flat, layout = [], _get_layout()
    for item in list(spec["inputs"]) + list(spec["state"]):
        prop = f"{item['id']}.{item['property']}"
        flat.append(values[prop] if prop in values
                    else getattr(_find(layout, item["id"]), item["property"], None))
    indices = spec["inputs_state_indices"]           # decides the call shape, as Dash does
    grouped = map_grouping(lambda i: flat[i], indices)
    args, kwargs = ([], grouped) if isinstance(indices, dict) else (
        (list(grouped), {}) if isinstance(indices, (list, tuple)) else ([grouped], {}))
    token = context_value.set(AttributeDict(
        triggered_inputs=[{"prop_id": triggered, "value": values.get(triggered)}],
        updated_props={}))
    try:
        with patch.object(app_module.data_manager, "get_flood_status",
                          return_value=values.get("status", STATUS), create=True):
            result = function(*args, **kwargs)
    except PreventUpdate:
        result = no_update
    finally:
        context_value.reset(token)
    names = _outputs(key)
    if result is no_update:
        return dict.fromkeys(names, no_update)
    return dict(zip(names, result if key.startswith("..") else [result]))


def _map(triggered="map-color-mode.value", **values):
    """Run the map callback in flood mode unless told otherwise."""
    base = {"gauges-store.data": GAUGES, "map-color-mode.value": "flood",
            "flood-view.value": "forecast", "flood-hide-no-level.value": [],
            "flood-status-store.data": STATUS, "url.pathname": "/",
            "percentile-bands-store.data": {}, "selected-gauge-store.data": None,
            "basin-boundaries-checklist.value": [], "search-input.value": ""}
    base.update(values)
    key, spec = _callback("gauge-map.figure", needs="gauges-store.data")
    return _run(key, spec, triggered, base)


def _shown(result):
    return {row[0] for t in result["gauge-map.figure"].data if t.customdata is not None
            for row in t.customdata}


def _text(node):
    if isinstance(node, (list, tuple)):
        return " ".join(_text(n) for n in node)
    if isinstance(node, (str, int, float)):
        return str(node)
    return _text(getattr(node, "children", None)) if node is not None else ""


def _hidden(props):
    """True when style, class or the hidden attribute hides the element."""
    style = props.get("style") or {}
    classes = (props.get("className") or "").split()
    return bool(style.get("display") == "none" or "d-none" in classes
                or "hidden" in classes or props.get("hidden"))


# ------------------------------------------------------------------------ U1
@pytest.mark.parametrize("cid", FLOOD_IDS)
def test_planned_id_is_in_the_layout(layout, cid):
    assert _find(layout, cid) is not None


def test_u1_defaults(layout):
    assert _find(layout, "map-color-mode").value == "percentile"
    assert _find(layout, "flood-view").value == "forecast"
    assert not _find(layout, "flood-hide-no-level").value


@pytest.mark.parametrize("cid,values", [("map-color-mode", {"percentile", "flood"}),
                                        ("flood-view", {"forecast", "now"}),
                                        ("flood-hide-no-level", {"hide"})])
def test_u1_option_values(layout, cid, values):
    options = _find(layout, cid).options
    assert {o["value"] if isinstance(o, dict) else o for o in options} == values


def test_u1_flood_controls_start_hidden_and_hold_the_choices(layout):
    wrapper = _find(layout, "flood-controls")
    assert wrapper is not None
    assert _hidden({p: getattr(wrapper, p, None) for p in ("style", "className", "hidden")})
    for cid in ("flood-view", "flood-hide-no-level"):
        assert _find(wrapper, cid) is not None
    assert _find(wrapper, "map-color-mode") is None, "the switch itself must stay visible"


@pytest.mark.parametrize("mode", ["percentile", "flood"])
def test_u1_flood_controls_show_only_in_flood_mode(mode):
    key, spec = _callback("flood-controls", needs="map-color-mode.value")
    out = _run(key, spec, "map-color-mode.value", {"map-color-mode.value": mode})
    props = {o.split(".")[1]: v for o, v in out.items() if o.startswith("flood-controls.")}
    assert _hidden(props) is (mode == "percentile")


# ------------------------------------------------------------- map: U2 and U4
@pytest.mark.parametrize("needed", ["map-color-mode.value", "flood-view.value",
                                    "flood-hide-no-level.value", "flood-status-store.data"])
def test_map_redraws_for_each_flood_control(needed):
    _, spec = _callback("gauge-map.figure", needs="gauges-store.data")
    assert needed in _inputs(spec)


def test_flood_mode_colors_the_map_by_flood_class():
    names = [t.name or "" for t in _map()["gauge-map.figure"].data]
    assert any(n.startswith("No flooding (") for n in names)
    assert not any("Percentile" in n for n in names)


def test_percentile_mode_ignores_flood_data():
    names = [t.name or "" for t in _map(**{"map-color-mode.value": "percentile"})["gauge-map.figure"].data]
    assert any(n.startswith("Active — No Percentile (") for n in names)
    assert not any("No flooding" in n for n in names)


def test_u2_everything_shown_when_the_box_is_off():
    assert _shown(_map()) == set(SITES) | {"unmapped"}


def test_u2_hiding_removes_only_no_level_gauges():
    shown = _shown(_map("flood-hide-no-level.value", **{"flood-hide-no-level.value": ["hide"]}))
    assert shown == {"f", "n", "d"}


def test_u2_hiding_has_no_effect_in_percentile_mode():
    # AMBIGUITY: implied by P1 and by the box being out of sight in percentile mode.
    shown = _shown(_map(**{"map-color-mode.value": "percentile", "flood-hide-no-level.value": ["hide"]}))
    assert shown == set(SITES) | {"unmapped"}


def test_u2_hiding_every_gauge_does_not_fail():
    out = _map("flood-hide-no-level.value", **{"gauges-store.data": GAUGES[-2:],
                                               "flood-hide-no-level.value": ["hide"]})
    assert out["gauge-map.figure"] is not None


@pytest.fixture
def parked_map(monkeypatch):
    """Leave the map at a view that fitting to GAUGES could not produce."""
    monkeypatch.setattr(app_module.map_component, "last_center", {"lat": 40.5, "lon": -110.5})
    monkeypatch.setattr(app_module.map_component, "last_zoom", 8)


def _view(result):
    view = result["gauge-map.figure"].layout.map
    return view.center.lat, view.center.lon, view.zoom


@pytest.mark.parametrize("trigger,values", [
    ("map-color-mode.value", {}),
    ("map-color-mode.value", {"map-color-mode.value": "percentile"}),
    ("flood-view.value", {"flood-view.value": "now"}),
    ("flood-hide-no-level.value", {"flood-hide-no-level.value": ["hide"]}),
    ("flood-hide-no-level.value", {"flood-hide-no-level.value": []}),
    ("flood-status-store.data", {})])
def test_u4_flood_controls_do_not_move_or_zoom_the_map(parked_map, trigger, values):
    assert _view(_map(trigger, **values)) == (40.5, -110.5, 8)


def test_u4_control_a_search_still_moves_the_map(parked_map):
    assert _view(_map("search-input.value", **{"search-input.value": "Gauge"})) != (40.5, -110.5, 8)


def test_u4_browser_pan_survives_switching(parked_map):
    # Plotly keeps the user's pan and zoom only while uirevision stays the same.
    figures = [_map(**{"map-color-mode.value": m, "flood-view.value": v,
                       "flood-hide-no-level.value": h})["gauge-map.figure"]
               for m, v, h in [("percentile", "forecast", []), ("flood", "forecast", []),
                               ("flood", "now", []), ("flood", "now", ["hide"])]]
    assert len({(f.layout.uirevision, f.layout.map.uirevision) for f in figures}) == 1


# ------------------------------------------------------------------------ U3
@pytest.mark.parametrize("cid", DATE_IDS)
@pytest.mark.parametrize("mode,disabled", [("flood", True), ("percentile", False)])
def test_u3_date_controls_are_disabled_in_flood_mode_only(cid, mode, disabled):
    key, spec = _callback(f"{cid}.disabled", needs="map-color-mode.value")
    out = _run(key, spec, "map-color-mode.value", {"map-color-mode.value": mode})
    assert bool(out[f"{cid}.disabled"]) is disabled


def test_u3_date_controls_start_enabled(layout):
    for cid in DATE_IDS:
        assert not getattr(_find(layout, cid), "disabled", None)


# ------------------------------------------------------------------- U5 and U6
def test_u5_note_is_written_from_the_flood_status():
    key, spec = _callback("flood-status-note.children")
    assert _inputs(spec) & {"flood-status-store.data", "map-color-mode.value"}
    values = {"map-color-mode.value": "flood", "gauges-store.data": GAUGES}
    notes = {}
    for state in ("fresh", "expired"):
        status = status_of(SITES if state == "fresh" else {s: "no_data" for s in SITES}, state)
        out = _run(key, spec, "flood-status-store.data",
                   {**values, "status": status, "flood-status-store.data": status})
        notes[state] = _text(out["flood-status-note.children"])
    assert "12:07" in notes["fresh"]
    assert notes["expired"].strip() and notes["expired"] != notes["fresh"]


def _path_to(node, wanted, path=()):
    """Components from `node` down to the innermost one whose text contains `wanted`."""
    if wanted not in " ".join(_text(node).split()):
        return None
    children = getattr(node, "children", None)
    for child in children if isinstance(children, (list, tuple)) else [children]:
        if child is not None and not isinstance(child, (str, int, float)):
            deeper = _path_to(child, wanted, path + (node,))
            if deeper:
                return deeper
    return path + (node,)


def test_u6_disclaimer_shows_whenever_the_flood_controls_do(layout):
    path = _path_to(_find(layout, "flood-controls"), DISCLAIMER)
    assert path, "disclaimer text not found inside #flood-controls"
    for node in path[1:]:
        assert not _hidden({p: getattr(node, p, None) for p in ("style", "className", "hidden")})
        assert type(node).__name__ not in ("Collapse", "Details", "Tooltip", "Popover", "Modal")
        assert getattr(node, "id", None) != "flood-status-note", "the note is rewritten by a callback"


# ------------------------------------------------------------------------ U7
def _store_callback():
    return _callback("flood-status-store.data", needs="map-color-mode.value")


def test_u7_store_is_polled_and_filled_when_the_mode_changes(layout):
    _, spec = _store_callback()
    intervals = {c.id for c in _walk(layout) if isinstance(c, dcc.Interval)}
    assert {i.split(".")[0] for i in _inputs(spec)} & intervals


def _store_run(mode, triggered=None):
    key, spec = _store_callback()
    triggered = triggered or "map-color-mode.value"
    return _run(key, spec, triggered, {"map-color-mode.value": mode, "flood-status-store.data": None,
                                       "gauges-store.data": GAUGES})["flood-status-store.data"]


def test_u7_percentile_mode_never_updates_the_store():
    _, spec = _store_callback()
    for trigger in _inputs(spec):
        assert _store_run("percentile", trigger) is no_update, trigger


def test_u7_flood_mode_fills_the_store():
    data = _store_run("flood")
    assert data is not no_update and data
    json.dumps(data)


def test_app_starts_the_background_refresh():
    source = open(app_module.__file__, encoding="utf-8").read()
    assert "start_flood_background_refresh(" in source
