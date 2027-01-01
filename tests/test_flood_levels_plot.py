"""Flood level lines on the plots: D2-D9
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md).

The callback tests run the real update_multi_plots with a mocked data manager and a temporary plot
cache. D7's look needs a browser; only the alternating sides are tested here.
"""
import json
import re
from unittest.mock import MagicMock, patch

import pandas as pd
import plotly.graph_objects as go
import pytest

import app as app_module
import manage_cache as mc
from tests.test_plot_cache_render_time_forecasts import (
    _current_year, _forecast_kwargs, _graph_figure, _mock_data_manager, _stats,
    cache_dir,  # noqa: F401  (fixture)
)
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager
from usgs_dashboard.utils import plot_theme
from usgs_dashboard.utils.units import CFS_PER_CMS

SITE = "14187500"
STAGES = {"action": 15.25, "minor": 16.5, "moderate": 18.5, "major": 20.5}
LABELS = {"action": "Near flood stage", "minor": "Minor flood",
          "moderate": "Moderate flood", "major": "Major flood"}


# ------------------------------------------------------------------ builders and readers
def level(name, flow, stage="default", note=None):
    return {"level": name, "stage_ft": STAGES[name] if stage == "default" else stage,
            "flow_cfs": flow, "note": note}


def info_of(*levels, state="ok"):
    side = {"class": "none", "stage_ft": 9.5, "time": "2027-01-01T20:00:00+00:00"}
    return {"state": state, "lid": "TEST1", "levels": list(levels), "impacts": [],
            "now": dict(side), "forecast": dict(side)}


def make_fig(*peaks):
    """One trace per peak."""
    return go.Figure([go.Scatter(x=[1, 2, 3], y=[1, peak, 2], name=f"t{i}")
                      for i, peak in enumerate(peaks)])


def draw(fig, info, **kwargs):
    return VisualizationManager().add_flood_levels(fig, info, **kwargs)


def named(items):
    return {i.name.removeprefix("flood-level-"): i for i in items
            if (i.name or "").startswith("flood-level-")}


def lines(fig):
    return named(fig.layout.shapes)


def labels(fig):
    return named(fig.layout.annotations)


THREE = (level("action", 300), level("minor", 500), level("moderate", 1200))


# ------------------------------------------------------------------ D2
def test_d2_top_is_the_largest_value_of_any_trace():
    out = draw(make_fig(100, 900, 50), info_of(level("action", 800), level("minor", 1300),
                                               level("moderate", 1400)))
    assert list(lines(out)) == ["action", "minor"]           # 1300 <= 1.5 * 900


def test_d2_gaps_in_a_trace_are_ignored():
    fig = go.Figure([go.Scatter(x=[1, 2, 3], y=[None, 900, float("nan")]),
                     go.Scatter(x=[], y=[]), go.Scatter()])
    assert list(lines(draw(fig, info_of(*THREE)))) == ["action", "minor", "moderate"]


def test_d2_reads_a_figure_restored_from_json():
    # The plot cache stores arrays in Plotly's binary form.
    fig = go.Figure(go.Scatter(x=pd.Series([1, 2]), y=pd.Series([1.0, 900.0]).to_numpy()))
    restored = go.Figure(json.loads(fig.to_json()))
    assert list(lines(draw(restored, info_of(*THREE)))) == ["action", "minor", "moderate"]


# ------------------------------------------------------------------ D3
def test_d3_horizontal_lines_across_the_plot_at_the_level():
    out = lines(draw(make_fig(1000), info_of(*THREE)))
    assert {name: s.y0 for name, s in out.items()} == {"action": 300, "minor": 500, "moderate": 1200}
    for shape in out.values():
        assert shape.type == "line" and shape.y0 == shape.y1
        assert shape.yref in (None, "y")
        x0, x1 = sorted((shape.x0, shape.x1))
        if shape.xref in ("paper", "x domain"):
            assert (x0, x1) == (0, 1)
        else:
            assert x0 <= 1 and x1 >= 366


def test_d3_label_text_and_position():
    out = labels(draw(make_fig(1000), info_of(*THREE)))
    assert {n: a.text for n, a in out.items()} == {
        "action": "Near flood stage 15.25 ft", "minor": "Minor flood 16.5 ft",
        "moderate": "Moderate flood 18.5 ft"}
    assert {n: a.y for n, a in out.items()} == {"action": 300, "minor": 500, "moderate": 1200}


def test_d3_whole_foot_stage():
    text = labels(draw(make_fig(1000), info_of(level("minor", 500, stage=15))))["minor"].text
    assert re.fullmatch(r"Minor flood 15(\.0)? ft", text)


def test_d3_label_alone_without_a_stage():
    out = labels(draw(make_fig(1000), info_of(level("minor", 500, stage=None))))
    assert out["minor"].text == "Minor flood"


def test_d3_no_traces_or_legend_entries_are_added():
    fig = make_fig(1000)
    before = fig.to_dict()["data"]
    out = draw(fig, info_of(*THREE))
    assert len(lines(out)) == 3
    assert out.to_dict()["data"] == before
    assert not any(s.showlegend for s in lines(out).values())


def test_d3_what_was_on_the_figure_stays():
    fig = make_fig(1000)
    fig.add_vline(x=2, annotation_text="Today")
    out = draw(fig, info_of(*THREE))
    assert len(out.layout.shapes) == 4
    assert "Today" in [a.text for a in out.layout.annotations]


def test_levels_without_a_flow_get_no_line():
    out = draw(make_fig(1000), info_of(level("action", 300), level("minor", None, note="no_rating")))
    assert list(lines(out)) == ["action"] == list(labels(out))


# ------------------------------------------------------------------ D4
def test_d4_cubic_metres_lines_are_converted_and_labels_stay_in_feet():
    top_cms = 1000 / CFS_PER_CMS
    out = draw(make_fig(top_cms), info_of(*THREE), unit="cms")
    heights = {n: s.y0 for n, s in lines(out).items()}
    assert heights == {n: pytest.approx(f / CFS_PER_CMS, rel=1e-3)
                       for n, f in (("action", 300), ("minor", 500), ("moderate", 1200))}
    assert {n: a.y for n, a in labels(out).items()} == {
        n: pytest.approx(y, rel=1e-3) for n, y in heights.items()}
    assert labels(out)["minor"].text == "Minor flood 16.5 ft"


def test_d4_the_top_is_compared_in_the_same_unit():
    # 100 m³/s is 3,531 cfs: a 300 cfs level is reached, a 6,000 cfs one is too far up.
    out = draw(make_fig(100), info_of(level("action", 300), level("minor", 6000)), unit="cms")
    assert list(lines(out)) == ["action"]


# ------------------------------------------------------------------ D6
def with_buttons(peak, limit):
    fig = make_fig(peak)
    forecast = {"xaxis.range": [90, 111], "yaxis.autorange": limit is None}
    if limit is not None:
        forecast["yaxis.range"] = [20, limit]
    fig.update_layout(updatemenus=[dict(type="buttons", buttons=[
        dict(label="Forecast", method="relayout", args=[forecast]),
        dict(label="Full Year", method="relayout",
             args=[{"xaxis.range": [1, 366], "yaxis.autorange": True}])])])
    return fig


def button_args(fig, index=0):
    return fig.layout.updatemenus[0].buttons[index].args[0]


@pytest.mark.parametrize("flow", [1001, 1200, 1500])
def test_d6_forecast_limit_is_raised_to_show_the_next_level(flow):
    out = draw(with_buttons(5000, 1000), info_of(level("action", 300), level("minor", flow)))
    low, high = button_args(out)["yaxis.range"]
    assert low == 20
    assert high >= flow


@pytest.mark.parametrize("levels", [
    (level("action", 300),),                                 # nothing above the limit
    (level("action", 300), level("minor", 1501)),            # too far above it
])
def test_d6_otherwise_unchanged(levels):
    out = draw(with_buttons(5000, 1000), info_of(*levels))
    assert list(lines(out)) == [item["level"] for item in levels]
    assert list(button_args(out)["yaxis.range"]) == [20, 1000]


def test_d6_a_level_that_is_not_drawn_does_not_count():
    out = draw(with_buttons(900, 1000), info_of(level("action", 300), level("minor", 1400)))
    assert list(lines(out)) == ["action"]                    # 1400 > 1.5 * 900
    assert list(button_args(out)["yaxis.range"]) == [20, 1000]


def test_d6_the_limit_is_in_the_display_unit():
    flow = 1200 * CFS_PER_CMS
    out = draw(with_buttons(5000, 1000), info_of(level("minor", flow)), unit="cms")
    assert button_args(out)["yaxis.range"][1] >= 1200 * 0.999


def test_d6_other_buttons_and_an_automatic_range_are_left_alone():
    out = draw(with_buttons(5000, None), info_of(level("minor", 1200)))
    assert "minor" in lines(out)
    assert button_args(out) == {"xaxis.range": [90, 111], "yaxis.autorange": True}
    out = draw(with_buttons(5000, 1000), info_of(level("minor", 1200)))
    assert button_args(out, 1) == {"xaxis.range": [1, 366], "yaxis.autorange": True}


# ------------------------------------------------------------------ D7
def test_d7_neighbouring_labels_alternate_sides():
    out = labels(draw(make_fig(1000), info_of(*(level(n, f) for n, f in zip(
        STAGES, (300, 320, 340, 360))))))
    sides = [(a.x, a.xanchor, a.yanchor) for a in out.values()]
    assert len(sides) == 4
    assert all(a != b for a, b in zip(sides, sides[1:]))


# ------------------------------------------------------------------ D8
def palette(theme, name):
    """READING: each theme's entry may be one color or a color per level."""
    colors = plot_theme.FLOOD_LEVEL_COLORS[theme]
    return (colors[name] if isinstance(colors, dict) else colors).upper()


def drawn_colors(fig):
    return {name: {lines(fig)[name].line.color.upper(), labels(fig)[name].font.color.upper()}
            for name in lines(fig)}


@pytest.mark.parametrize("dark,theme", [(True, "dark"), (False, "light")])
def test_d8_lines_and_labels_take_the_themes_color(dark, theme):
    out = plot_theme.apply_theme(draw(make_fig(1000), info_of(*THREE)), dark=dark)
    assert drawn_colors(out) == {n: {palette(theme, n)} for n in ("action", "minor", "moderate")}


def test_d8_other_shapes_and_labels_keep_their_color():
    fig = make_fig(1000)
    fig.add_vline(x=2, line_color="red", annotation_text="Today", annotation_font_color="red")
    out = plot_theme.apply_theme(draw(fig, info_of(*THREE)), dark=True)
    assert [s.line.color for s in out.layout.shapes if s.name is None] == ["red"]
    assert [a.font.color for a in out.layout.annotations if a.text == "Today"] == ["red"]


def test_d8_colors_differ_by_theme_and_are_no_forecast_models():
    models = {c.upper() for theme in plot_theme.VERIFICATION_COLORS.values() for c in theme.values()}
    for name in STAGES:
        light, dark = palette("light", name), palette("dark", name)
        assert light != dark
        assert not {light, dark} & models


# ------------------------------------------------------------------ D9 and "never raises"
@pytest.mark.parametrize("info", [
    None, {}, {"state": "ok"}, "text", MagicMock(),
    info_of(), info_of(*THREE, state="no_level"), info_of(*THREE, state="unavailable"),
    info_of(level("minor", 9000)), info_of(level("minor", None, note="outside_rating")),
    {"state": "ok", "levels": None}, {"state": "ok", "levels": [{}]}, {"state": "ok", "levels": ["x"]},
], ids=lambda v: None)
def test_d9_figure_is_unchanged(info):
    fig = with_buttons(1000, 1000)
    before = fig.to_json()
    assert draw(fig, info).to_json() == before


@pytest.mark.parametrize("fig", [
    go.Figure(), go.Figure(go.Scatter(x=[1, 2], y=[0, 0])), go.Figure(go.Scatter(x=[1, 2], y=[-5, None]))])
def test_d9_nothing_to_measure_against(fig):
    before = fig.to_json()
    assert draw(fig, info_of(*THREE)).to_json() == before


def test_lines_work_on_the_real_water_year_figure():
    vm = VisualizationManager()
    fig = vm.create_water_year_base(site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    fig = vm.add_forecast_layers(fig, **_forecast_kwargs("2026-12-14", 1000.0))
    out = vm.add_flood_levels(fig, info_of(*THREE))
    assert list(lines(out)) == ["action", "minor", "moderate"]


# ------------------------------------------------------------------ D5: through the callback
def record():
    """Three water years of daily means, 300-600 cfs."""
    idx = pd.date_range("2023-10-01", "2026-09-30", freq="D")
    return pd.DataFrame({"datetime": idx, "discharge_cfs": [300.0 + i % 301 for i in range(len(idx))]})


REACHED = info_of(level("action", 300), level("minor", 500))


def run_callback(info=REACHED, mode="current", unit="cfs", dark=False, dm_changes=None, **kwargs):
    """Call update_multi_plots as the dashboard does; returns (children, data manager)."""
    dm = _mock_data_manager("2026-12-14", 550.0)
    dm.get_streamflow_data.return_value = record()
    if isinstance(info, Exception):
        dm.get_flood_levels.side_effect = info
    else:
        dm.get_flood_levels.return_value = info
    for name, value in (dm_changes or {}).items():
        getattr(dm, name).return_value = value
    with patch.object(app_module, "data_manager", dm), \
         patch.object(app_module, "callback_context") as ctx:
        ctx.triggered, ctx.triggered_id = [], None
        children, _, meta = app_module.update_multi_plots(
            SITE, "", 600, [], mode, dark, 0, unit,
            [{"site_id": SITE, "station_name": "Test Station"}], 1200, **kwargs)
    dm.cache_meta = meta
    return children, dm


def test_d5_normal_plot_live_and_from_the_cache(cache_dir):  # noqa: F811
    for cached in (False, True):
        children, dm = run_callback()
        assert bool(dm.cache_meta["cached"]) is cached
        assert list(lines(_graph_figure(children))) == ["action", "minor"]
        assert dm.get_flood_levels.call_args.args[0] == SITE


def test_d5_a_cache_hit_shows_the_current_levels(cache_dir):  # noqa: F811
    run_callback()
    children, dm = run_callback(info_of(level("major", 400)))
    assert dm.cache_meta["cached"] is True
    assert list(lines(_graph_figure(children))) == ["major"]


@pytest.mark.parametrize("mode", ["30yr", "all"])
def test_d5_long_history_plots(cache_dir, mode):  # noqa: F811
    children, _ = run_callback(mode=mode)
    assert list(lines(_graph_figure(children))) == ["action", "minor"]


def test_d5_gauge_with_no_flow_this_water_year(cache_dir):  # noqa: F811
    children, _ = run_callback(dm_changes={"get_current_year_data": pd.DataFrame()})
    assert list(lines(_graph_figure(children))) == ["action", "minor"]


@pytest.mark.parametrize("mode", ["current", "all"])
def test_d4_cubic_metres_through_the_callback(cache_dir, mode):  # noqa: F811
    children, _ = run_callback(mode=mode, unit="cms")
    assert lines(_graph_figure(children))["action"].y0 == pytest.approx(300 / CFS_PER_CMS, rel=1e-3)


def test_d8_dark_theme_through_the_callback(cache_dir):  # noqa: F811
    children, _ = run_callback(dark=True)
    assert drawn_colors(_graph_figure(children))["minor"] == {palette("dark", "minor")}


def test_d5_the_plot_cache_never_holds_a_level(cache_dir):  # noqa: F811
    for _ in range(2):
        children, _ = run_callback()
        assert lines(_graph_figure(children))                # they were drawn...
        saved, _ = plot_cache_manager.get(SITE)
        assert saved is not None and "flood-level" not in json.dumps(saved, default=str)


def test_d5_the_scheduled_rebuilds_draw_no_levels(cache_dir, monkeypatch):  # noqa: F811
    dm = _mock_data_manager("2026-12-14", 550.0)
    dm.get_flood_levels.return_value = REACHED
    dm.get_nwrfc_forecasts.return_value = dm.get_resid_cast_forecasts.return_value = []
    dm.get_ensemble_forecasts.return_value = []
    dm.get_recent_verification.return_value = {"status": "disabled"}
    saved = []
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(cache_dir / "png"))
    monkeypatch.setattr(png_cache_manager, "save", lambda site, fig: saved.append(fig) or True)
    assert mc._rebuild_plot_one(SITE, dm, VisualizationManager(), force=True)[1] == "rebuilt"
    assert mc._rebuild_png_one(SITE, dm, VisualizationManager(), force=True)[1] == "rebuilt"
    cached, _ = plot_cache_manager.get(SITE)
    assert "flood-level" not in json.dumps(cached, default=str)
    assert len(saved) == 1 and "flood-level" not in saved[0].to_json()


# ------------------------------------------------------------------ G5: the plot always appears
@pytest.mark.parametrize("info", [RuntimeError("x"), None, info_of(state="unavailable")],
                         ids=["raises", "none", "unavailable"])
@pytest.mark.parametrize("mode", ["current", "all"])
def test_g5_a_flood_level_failure_never_stops_the_plot(cache_dir, info, mode):  # noqa: F811
    children, dm = run_callback(info, mode=mode)
    dm.get_flood_levels.assert_called()
    fig = _graph_figure(children)
    assert len(fig.data) > 0 and not lines(fig)
