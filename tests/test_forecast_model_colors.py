"""One colour per forecast model, everywhere (requirements C1-C4).

Spec: docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md.
Written from the spec before the implementation, by an agent that does not
implement it. The recent-mean side of C3 is also covered in
tests/test_viz_recent_performance_overlay.py::TestColours.

Flows are in cfs. Dates are fixed, so nothing here depends on the clock.
"""
from __future__ import annotations

import colorsys
import re
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import pytest

from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.utils import plot_theme

LIGHT = {"nwrfc": "#7B2D8E", "resid_cast": "#E69F00", "ecmwf_mamba": "#009E73"}
DARK = {"nwrfc": "#B86AD4", "resid_cast": "#C98500", "ecmwf_mamba": "#12A57A"}
MODELS = tuple(LIGHT)
CSS_VARS = {"nwrfc": "--verif-nwrfc", "resid_cast": "--verif-resid-cast",
            "ecmwf_mamba": "--verif-mamba"}
CSS = Path(__file__).resolve().parent.parent / "assets" / "theme.css"


def _run(issue: str, level: float = 1000.0) -> dict:
    return {"run_date": issue, "model_label": "ResidCast",
            "model_key": "selection/composite", "source": "resid_cast",
            "data": pd.DataFrame({"datetime": pd.date_range(issue, periods=10, freq="D"),
                                  "discharge_cfs": [level] * 10})}


def _mamba(issue: str = "2026-12-14", stale: bool = False) -> list:
    q50 = [800.0 + 7 * i for i in range(10)]
    return [{
        "run_date": issue, "run": {"issue_date": issue},
        "freshness": {"stale": stale, "age_days": 9 if stale else 0},
        "data": pd.DataFrame({
            "datetime": pd.date_range(issue, periods=10, freq="D"),
            "discharge_cfs": [v * 1.2 for v in q50],
            "q05": [v * 0.7 for v in q50], "q25": [v * 0.85 for v in q50], "q50": q50,
            "q75": [v * 1.1 for v in q50], "q95": [v * 1.4 for v in q50]})}]


def _recent(models=MODELS) -> dict:
    dates = [d.date() for d in pd.date_range("2026-12-05", periods=8, freq="D")]
    return {"status": "ok", "summary": {
        "lines": {m: pd.DataFrame({"valid_date": dates, "mean_cfs": [700.0] * 8,
                                   "n_leads": [7] * 8}) for m in models},
        "envelopes": {m: pd.DataFrame({"valid_date": dates, "min_cfs": [600.0] * 8,
                                       "max_cfs": [900.0] * 8, "n_leads": [7] * 8})
                      for m in models}}}


def _nwrfc_fig():
    runs = [_run(f"2026-12-{d}") for d in (14, 13, 12)]
    return VisualizationManager()._add_forecast_overlay(go.Figure(), runs)


def _resid_fig():
    runs = [_run(f"2026-12-{d}") for d in (14, 13, 12)]
    return VisualizationManager()._add_resid_cast_overlay(go.Figure(), runs)


def _mamba_fig(stale: bool = False):
    return VisualizationManager()._add_ensemble_overlay(go.Figure(), _mamba(stale=stale))


def _median(fig):
    (trace,) = [t for t in fig.data if "median q50" in (t.name or "")]
    return trace


def _newest() -> dict:
    """The newest-run forecast trace of each model, as the drawers make it."""
    return {"nwrfc": _nwrfc_fig().data[0], "resid_cast": _resid_fig().data[0],
            "ecmwf_mamba": _median(_mamba_fig())}


def _same(a, b) -> bool:
    return isinstance(a, str) and a.lower() == b.lower()


def _hls(colour: str):
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", colour), colour
    return colorsys.rgb_to_hls(*(int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)))


def _hue_gap(a: str, b: str) -> float:
    gap = abs(_hls(a)[0] - _hls(b)[0]) * 360
    return min(gap, 360 - gap)


# --- C1 -------------------------------------------------------------------

@pytest.mark.parametrize("dark,expected", [(False, LIGHT), (True, DARK)])
def test_c1_palette_and_css_tokens_hold_exactly_the_specified_colours(dark, expected):
    assert plot_theme.verification_colors(dark) == expected
    assert plot_theme.VERIFICATION_COLORS["dark" if dark else "light"] == expected

    selector = r"body\.dark-mode" if dark else r":root"
    block = re.search(rf"{selector}\s*\{{([^}}]*)\}}", CSS.read_text()).group(1)
    for model, var in CSS_VARS.items():
        value = re.search(rf"{var}\s*:\s*(#[0-9A-Fa-f]{{6}})", block).group(1)
        assert _same(value, expected[model]), f"{var} is {value}"


# --- C2 -------------------------------------------------------------------

@pytest.mark.parametrize("model", MODELS)
def test_c2_newest_run_has_the_models_colour_and_names_its_model(model):
    trace = _newest()[model]
    assert _same(trace.line.color, LIGHT[model]), trace.line.color
    # C4: the newest forecast traces and the q50 carry the model key.
    assert trace.meta == {"model": model}


@pytest.mark.parametrize("build", [_nwrfc_fig, _resid_fig], ids=["nwrfc", "resid_cast"])
def test_c2_older_runs_are_lighter_tints_of_the_same_hue(build):
    newest, *older = [t.line.color for t in build().data]
    assert len(older) == 2
    for colour in older:
        assert not _same(colour, newest)
        assert _hls(colour)[1] > _hls(newest)[1], f"{colour} is not lighter than {newest}"
        # SPEC QUESTION: "same hue" is read as within 20 degrees.
        assert _hue_gap(colour, newest) <= 20, f"{colour} is another hue than {newest}"


@pytest.mark.parametrize("stale,alphas", [(False, (0.16, 0.34)), (True, (0.07, 0.15))])
def test_c2_mamba_fan_is_the_model_green_with_the_existing_alphas(stale, alphas):
    fills = [t.fillcolor.replace(" ", "") for t in _mamba_fig(stale).data if t.fillcolor]
    assert fills == [f"rgba(0,158,115,{a})" for a in alphas]


def test_c2_mamba_mean_is_a_different_green_and_long_dashed():
    fig = _mamba_fig()
    (mean,) = [t for t in fig.data if " mean" in (t.name or "")]
    assert mean.line.dash == "longdash"
    assert not _same(mean.line.color, LIGHT["ecmwf_mamba"])
    assert _hue_gap(mean.line.color, LIGHT["ecmwf_mamba"]) <= 30, mean.line.color


# --- C3 (the fallback palette; the drawn colours are in the overlay tests) --

def test_c3_the_fallback_palette_is_gone():
    assert not hasattr(plot_theme, "VERIFICATION_FALLBACK_COLORS")


# --- C4 -------------------------------------------------------------------

def _full_figure() -> go.Figure:
    fig = go.Figure(list(_newest().values()))
    return VisualizationManager().add_recent_performance_overlay(fig, _recent())


@pytest.mark.parametrize("model", MODELS)
def test_c4_dark_theme_recolours_forecast_and_recent_mean(model):
    fig = plot_theme.apply_theme(_full_figure(), dark=True)
    mine = [t for t in fig.data
            if (t.meta or {}).get("model") == model and t.meta.get("kind") != "band"]
    assert len(mine) == 2, [t.name for t in mine]      # forecast + recent mean
    for trace in mine:
        assert _same(trace.line.color, DARK[model]), (trace.name, trace.line.color)
    (recent,) = [t for t in mine if t.meta.get("kind") == "line"]
    assert _same(recent.marker.color, DARK[model])


def test_c4_light_theme_changes_no_trace():
    fig = _full_figure()
    for trace, model in zip(fig.data, MODELS):
        assert _same(trace.line.color, LIGHT[model]), "setup: forecasts must start light"
    before = [t.to_plotly_json() for t in go.Figure(fig).data]
    plot_theme.apply_theme(fig, dark=False)
    assert repr([t.to_plotly_json() for t in fig.data]) == repr(before)


@pytest.mark.parametrize("meta", [None, "nwrfc", {"model": "other"}, {"lead": 1}],
                         ids=["none", "string", "unknown_model", "no_model"])
def test_c4_other_traces_with_the_same_hex_are_left_alone(meta):
    # The tagged trace shows the recolouring ran at all, so this is not vacuous.
    def scatter(m):
        return go.Scatter(x=[1], y=[1], meta=m, line=dict(color=LIGHT["nwrfc"]),
                          marker=dict(color=LIGHT["nwrfc"]))
    fig = plot_theme.apply_theme(go.Figure([scatter({"model": "nwrfc"}), scatter(meta)]),
                                 dark=True)
    assert _same(fig.data[0].line.color, DARK["nwrfc"])
    assert _same(fig.data[1].line.color, LIGHT["nwrfc"])
    assert _same(fig.data[1].marker.color, LIGHT["nwrfc"])
