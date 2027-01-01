"""The flood level panel (N1-N6) and the "Show flood levels" option (A1, A2)
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md).

Text is checked through the component tree. Only wording the plan quotes is asserted exactly.
"""
import inspect
import json
import re

import dash_bootstrap_components as dbc
import pytest
from dash import dcc, html

import app as app_module
from tests import verification_ui_helpers as h
from tests.test_flood_levels_plot import (
    LABELS, REACHED, SITE, cache_dir,  # noqa: F401  (fixture)
    info_of, level, lines, run_callback)
from tests.test_layout_ids import _get_layout, _split_output_key
from tests.test_plot_cache_render_time_forecasts import _graph_figure
from usgs_dashboard.components.map_component import FLOOD_CLASS_CONFIG
from usgs_dashboard.utils.config import FLOOD_DISCLAIMER

OPTION_ID = "flood-levels-option"
NOTHING = {"class": "no_data", "stage_ft": None, "time": None}
NO_LEVEL = "No flood level known for this gauge."
UNAVAILABLE = "NOAA's flood levels couldn't be loaded. Try again in a few minutes."
IMPACTS = [{"stage": 14, "statement": "Banks are full."}, {"stage": 18, "statement": "Roads flood."},
           {"stage": 21, "statement": "The town floods."}]


@pytest.fixture(scope="module")
def build():
    from usgs_dashboard.components.flood_panel import build_flood_panel
    return build_flood_panel


def side(cls, stage, time="2026-12-31T23:15:00+00:00"):
    return {"class": cls, "stage_ft": stage, "time": time}


def info(*levels, now=NOTHING, forecast=NOTHING, impacts=(), state="ok"):
    return {**info_of(*levels, state=state), "now": now, "forecast": forecast, "impacts": list(impacts)}


def text(component):
    return h.tree_text(component).replace("’", "'")


def digits(component):
    return text(component).replace(",", "")


# ------------------------------------------------------------------ N1
def test_n1_every_level_with_stage_and_flow(build):
    flows = {"action": 10100, "minor": 12300, "moderate": 15600, "major": 98700}
    panel = build(info(*(level(n, f) for n, f in flows.items())))
    assert panel.id == "flood-levels-panel"
    out = digits(panel)
    for name, flow in flows.items():
        assert LABELS[name] in out
        assert str(level(name, flow)["stage_ft"]) in out
        assert str(flow) in out
    assert "cfs" in out


def test_n1_flow_in_the_display_unit(build):
    out = digits(build(info(level("minor", 12300)), unit="cms"))     # 348.3 m³/s
    assert "348" in out and "m³/s" in out
    assert "12300" not in out and "16.5" in out


@pytest.mark.parametrize("note,wording", [
    ("outside_rating", r"above NOAA's rating curve|outside"),
    ("no_rating", r"no rating curve"),
    ("sources_disagree", r"NOAA's stage and flow values disagree")])
def test_n1_reason_instead_of_a_flow(build, note, wording):
    out = text(build(info(level("minor", None, note=note))))
    assert "Minor flood" in out and "16.5" in out
    assert re.search(wording, out, re.IGNORECASE)
    assert not re.search(r"\bNone\b|\bnan\b", out)


def test_n1_level_without_a_stage(build):
    out = digits(build(info(level("minor", 12300, stage=None))))
    assert "Minor flood" in out and "12300" in out
    assert not re.search(r"\bNone\b|\bnan\b", out)


# ------------------------------------------------------------------ N2
def test_n2_now_and_forecast_peak_with_pacific_times(build):
    out = text(build(info(level("minor", 500), now=side("action", 15.7),
                          forecast=side("moderate", 19.2, "2027-01-02T06:00:00+00:00"))))
    for part in ("15.7", "19.2", FLOOD_CLASS_CONFIG["action"]["label"],
                 FLOOD_CLASS_CONFIG["moderate"]["label"], "Pacific"):
        assert part in out
    assert re.search(r"\b(3:15|15:15)", out)
    assert re.search(r"\b(10:00|22:00)", out) and re.search(r"Jan(uary)? 1\b", out)
    assert "No current" not in out


def test_n2_daylight_saving_time(build):
    out = text(build(info(level("minor", 500), now=side("none", 9.5, "2026-07-01T20:40:00Z"))))
    assert re.search(r"\b(1:40|13:40)", out)
    assert FLOOD_CLASS_CONFIG["none"]["label"] in out


def test_n2_missing_ones_say_so(build):
    out = text(build(info(level("minor", 500))))
    assert "No current reading" in out and "No current forecast" in out
    out = text(build(info(level("minor", 500), now=side("minor", 16.9))))
    assert "No current reading" not in out and "No current forecast" in out


def test_n2_known_class_without_a_stage_or_time(build):
    out = text(build(info(level("minor", 500), now=side("minor", None, None))))
    assert FLOOD_CLASS_CONFIG["minor"]["label"] in out
    assert not re.search(r"\bNone\b|\bnan\b", out)


# ------------------------------------------------------------------ N3
@pytest.mark.parametrize("now,forecast,shown", [
    (15, 19, "Roads flood."), (19, 15, "Roads flood."), (15, 21, "The town floods."),
    (19, None, "Roads flood."), (None, 15, "Banks are full.")])
def test_n3_statement_for_the_higher_of_now_and_the_forecast(build, now, forecast, shown):
    out = text(build(info(level("minor", 500), impacts=IMPACTS,
                          now=side("minor", now) if now else NOTHING,
                          forecast=side("minor", forecast) if forecast else NOTHING)))
    assert [i["statement"] for i in IMPACTS if i["statement"] in out] == [shown]


def test_n3_below_every_statement_shows_the_lowest_with_its_stage(build):
    out = text(build(info(level("minor", 500), impacts=IMPACTS, now=side("none", 3.5),
                          forecast=side("none", 4.5))))
    assert [i["statement"] for i in IMPACTS if i["statement"] in out] == ["Banks are full."]
    # It isn't happening: the stage it belongs to must be given just before it.
    assert re.search(r"\b14(\.0+)?\s*(ft|feet)\b.{0,60}Banks are full\.", out)


def test_n3_no_statements(build):
    assert "Minor flood" in text(build(info(level("minor", 500), now=side("minor", 17))))


# ------------------------------------------------------------------ N4
def test_n4_link_note_and_disclaimer(build):
    panel = build(info(level("minor", 500)))
    links = [c for c in h.walk(panel)
             if getattr(c, "href", None) == "https://water.noaa.gov/gauges/TEST1"]
    assert len(links) == 1
    assert links[0].target == "_blank"
    assert set(links[0].rel.split()) == {"noopener", "noreferrer"}
    out = text(panel)
    assert "Flood levels apply to peak flow. Daily-average lines can sit below a flood peak." in out
    assert FLOOD_DISCLAIMER in out


# ------------------------------------------------------------------ N5
@pytest.mark.parametrize("state,message", [("no_level", NO_LEVEL), ("unavailable", UNAVAILABLE)])
def test_n5_says_why_there_are_no_levels(build, state, message):
    panel = build({**info(state=state), "lid": None})
    assert panel.id == "flood-levels-panel"
    out = text(panel)
    assert message in out
    assert "no flooding" not in out.lower()
    assert not any("None" in link for link in h.hrefs(panel))


@pytest.mark.parametrize("value", [None, {}, info()], ids=["none", "empty", "ok without levels"])
def test_n5_never_blank(build, value):
    panel = build(value)
    assert panel.id == "flood-levels-panel"
    assert text(panel)
    assert "no flooding" not in text(panel).lower()


# ------------------------------------------------------------------ N6
@pytest.mark.parametrize("statement", [
    "<script>alert(1)</script> Water on the road", "<b>Bold</b> & <img src=x onerror=alert(1)>",
    "**Bold** [click](https://evil.example) # Heading"])
def test_n6_noaa_text_is_plain_text(build, statement):
    panel = build(info(level("minor", 500), now=side("minor", 17),
                       impacts=[{"stage": 14, "statement": statement}]))
    assert statement in h.tree_text(panel)
    assert not h.of_type(panel, (dcc.Markdown, html.Iframe, html.Script))
    assert not any("evil.example" in link for link in h.hrefs(panel))


# ------------------------------------------------------------------ A1, A2: the option
@pytest.fixture(scope="module")
def layout():
    return _get_layout()


@pytest.mark.parametrize("source", ["create_public_sidebar", "served_layout"])
def test_a1_option_is_offered_and_on_by_default(layout, source):
    tree = layout if source == "served_layout" else getattr(app_module, source)()
    found = [c for c in h.walk(tree) if getattr(c, "id", None) == OPTION_ID]
    assert len(found) == 1
    option = found[0]
    assert isinstance(option, (dbc.Checklist, dcc.Checklist))
    assert list(option.value) == ["show"]
    assert [(o["label"], o["value"]) for o in option.options] == [("Show flood levels", "show")]


def test_a1_option_is_beside_the_plot_options():
    sections = [c for c in h.walk(app_module.create_public_sidebar())
                if {OPTION_ID, "plot-options-checklist"} <= h.tree_ids(c)
                and "chart-height-dropdown" in h.tree_ids(c) and "map-color-mode" not in h.tree_ids(c)]
    assert sections, "the option is not in the plot options' section"


def test_a1_plot_options_are_unchanged(layout):
    options = h.find_by_id(layout, "plot-options-checklist")
    assert "flood_levels" not in [o["value"] for o in options.options]
    assert "flood_levels" not in options.value


def test_a1_callback_takes_the_option_last_and_reacts_to_it():
    parameter = list(inspect.signature(app_module.update_multi_plots).parameters.values())[-1]
    assert (parameter.name, parameter.default) == ("flood_levels_option", None)
    specs = [s for key, s in app_module.app.callback_map.items()
             if {"multi-plot-container", "fast-plot-figure-store"} <= set(_split_output_key(key))]
    assert len(specs) == 1
    assert (OPTION_ID, "value") in {(i["id"], i["property"]) for i in specs[0]["inputs"]}


def panel_of(children):
    found = [c for c in h.walk(children) if getattr(c, "id", None) == "flood-levels-panel"]
    assert len(found) == 1, "the panel is always shown, once"
    return found[0]


@pytest.mark.parametrize("mode", ["current", "all"])
@pytest.mark.parametrize("option,drawn", [(["show"], True), (None, True), ([], False)])
def test_a1_a2_option_controls_the_lines_only(cache_dir, mode, option, drawn):  # noqa: F811
    children, _ = run_callback(mode=mode, flood_levels_option=option)
    assert bool(lines(_graph_figure(children))) is drawn
    assert "Minor flood" in text(panel_of(children))


def test_a2_lines_and_panel_without_the_argument(cache_dir):  # noqa: F811
    # The station page hides the rail; the plot and the panel come from this callback.
    children, _ = run_callback()
    assert list(lines(_graph_figure(children))) == ["action", "minor"]
    panel_of(children)


@pytest.mark.parametrize("state,message", [("no_level", NO_LEVEL), ("unavailable", UNAVAILABLE)])
def test_n5_panel_still_shows_without_levels(cache_dir, state, message):  # noqa: F811
    children, _ = run_callback({**info(state=state)})
    assert message in text(panel_of(children))


def test_panel_is_under_the_plot(cache_dir):  # noqa: F811
    children, _ = run_callback()
    kinds = ["panel" if c.id == "flood-levels-panel" else "plot" for c in h.walk(children)
             if getattr(c, "id", None) in ("flood-levels-panel", "water-year-graph")]
    assert kinds == ["plot", "panel"]


def test_panel_uses_the_display_unit(cache_dir):  # noqa: F811
    children, _ = run_callback(unit="cms")
    assert "m³/s" in text(panel_of(children))


# ------------------------------------------------------------------ the wiring, as the browser calls it
@pytest.mark.parametrize("option,drawn", [(["show"], True), ([], False)])
def test_a1_the_checkbox_value_reaches_the_plot(cache_dir, monkeypatch, option, drawn):  # noqa: F811
    from tests.test_plot_cache_render_time_forecasts import _mock_data_manager
    dm = _mock_data_manager("2026-12-14", 550.0)
    dm.get_flood_levels.return_value = REACHED
    monkeypatch.setattr(app_module, "data_manager", dm)
    values = {"selected-gauge-store": SITE, "highlight-years-input": "", "chart-height-dropdown": 600,
              "plot-options-checklist": [], "history-mode-store": None, "dark-mode-store": False,
              "refresh-live-plot-btn": 0, "flow-unit-store": "cfs", OPTION_ID: option,
              "gauges-store": [{"site_id": SITE, "station_name": "Test"}], "window-width-store": 1200}
    key, spec = next((k, s) for k, s in app_module.app.callback_map.items()
                     if {"multi-plot-container", "fast-plot-figure-store"} <= set(_split_output_key(k)))

    def filled(group):
        return [{**item, "value": values[item["id"]]} for item in spec[group]]

    outputs = [dict(zip(("id", "property"), part.rsplit(".", 1))) for part in key[2:-2].split("...")]
    reply = app_module.server.test_client().post("/_dash-update-component", json={
        "output": key, "outputs": outputs, "inputs": filled("inputs"), "state": filled("state"),
        "changedPropIds": [f"{OPTION_ID}.value"]})
    assert reply.status_code == 200
    body = json.dumps(reply.get_json()["response"]["multi-plot-container"])
    assert "water-year-graph" in body and "flood-levels-panel" in body
    assert ("flood-level-minor" in body) is drawn
