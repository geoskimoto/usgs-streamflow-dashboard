"""The hover PNG shows every latest forecast, recent means, and a readable layout.

Spec: docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md,
requirements P1-P5 and R1-R4. Written before the implementation, by an agent
that does not implement it.

The clock ``manage_cache`` reads (``datetime.now``) is frozen at TODAY, so the
windows, ticks and dates are exact. No test renders an image: ``save`` is
replaced by a spy, and the publish guard is asserted through its predicate.

Units: every discharge is in cfs. x values are days of the water year (Oct 1 = 1).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pandas as pd
import plotly.graph_objects as go
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import manage_cache as mc
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager
from usgs_dashboard.utils.config import WATER_YEAR_START
from usgs_dashboard.utils.water_year_calculator import get_day_of_water_year

SITE = "14187500"
KEY = png_cache_manager.FORECAST_META_KEY
TODAY = datetime(2026, 12, 15, 12, 0)
DOY = 76                                    # 31 + 30 + 15
COLORS = {"nwrfc": "#7B2D8E", "resid_cast": "#E69F00", "ecmwf_mamba": "#009E73"}
# A different issue date per model, so one label cannot vouch for another.
ISSUED = {"nwrfc": "2026-12-14", "resid_cast": "2026-12-13", "ecmwf_mamba": "2026-12-12"}
LABEL = {"nwrfc": "NWRFC · 2026-12-14", "resid_cast": "ResidCast · 2026-12-13",
         "ecmwf_mamba": "ECMWF-Mamba median · 2026-12-12"}
SOURCE = {"nwrfc": "NWRFC", "resid_cast": "ResidCast", "ecmwf_mamba": "ECMWF-Mamba"}
ACCESSOR = {"nwrfc": "get_nwrfc_forecasts", "resid_cast": "get_resid_cast_forecasts",
            "ecmwf_mamba": "get_ensemble_forecasts"}
ALL = tuple(COLORS)


def _freeze(monkeypatch, moment: datetime) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.replace(tzinfo=tz)
    monkeypatch.setattr(mc, "datetime", Frozen)


@pytest.fixture(autouse=True)
def _environment(tmp_path, monkeypatch):
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    _freeze(monkeypatch, TODAY)


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _day(offset: int) -> pd.Timestamp:
    return pd.Timestamp(TODAY.date()) + pd.Timedelta(days=offset)


def _observed(level: float = 600.0, last: int = 0, spikes: dict | None = None) -> pd.DataFrame:
    """Daily means from 70 days back to day `last`; `spikes` maps day offset -> cfs."""
    offsets = range(-70, last + 1)
    return pd.DataFrame({"datetime": [_day(o) for o in offsets],
                         "discharge_cfs": [(spikes or {}).get(o, level) for o in offsets]})


def _base(observed=None, band_scale: float = 1.0) -> go.Figure:
    levels = {"q03": 50, "q10": 100, "q25": 200, "q50": 300, "q75": 400, "q90": 500,
              "q97": 700, "mean": 320, "median": 300}
    stats = pd.DataFrame({"day_of_wy": range(1, 367),
                          **{k: [v * band_scale] * 366 for k, v in levels.items()}})
    return VisualizationManager().create_water_year_base(
        site_id=SITE, current_year_data=_observed() if observed is None else observed,
        statistics=stats)


def _run(model: str, issue: str | None = None, level: float = 1000.0) -> dict:
    issue = issue or ISSUED[model]
    dates = pd.date_range(issue, periods=12, freq="D")
    entry = {"run_date": issue, "data": pd.DataFrame(
        {"datetime": dates, "discharge_cfs": [level] * 12})}
    if model == "nwrfc":
        entry["run_date"] = f"{issue}T16:30:00+00:00"       # 08:30 PST
    elif model == "resid_cast":
        entry.update(model_label="ResidCast", model_key="selection/composite",
                     source="resid_cast")
    else:
        entry["run"] = {"issue_date": issue}
        for col, factor in (("q05", .7), ("q25", .9), ("q50", 1), ("q75", 1.2), ("q95", 40)):
            entry["data"][col] = level * factor
        entry["data"]["discharge_cfs"] = level * 1.5        # the mean, not the median
    return entry


def _recent(models=ALL, level: float = 650.0) -> dict:
    """A `get_recent_verification` result covering the last 12 days."""
    dates = [_day(-k).date() for k in range(12, 0, -1)]
    return {"status": "ok", "summary": {
        "lines": {m: pd.DataFrame({"valid_date": dates, "mean_cfs": [level] * 12,
                                   "n_leads": [7] * 12}) for m in models},
        "envelopes": {m: pd.DataFrame({"valid_date": dates, "min_cfs": [level * .5] * 12,
                                       "max_cfs": [level * 30] * 12, "n_leads": [7] * 12})
                      for m in models}}}


def _dm(models=(), recent=None, levels: dict | None = None) -> MagicMock:
    dm = MagicMock()
    for model, accessor in ACCESSOR.items():
        runs = [_run(model, level=(levels or {}).get(model, 1000.0))] if model in models else []
        getattr(dm, accessor).return_value = runs
    dm.get_recent_verification.return_value = recent or {"status": "disabled"}
    dm.get_realtime_data.return_value = pd.DataFrame()
    dm.get_blended_forecasts.return_value = [_run("resid_cast", level=9999.0)]
    return dm


def _publish(monkeypatch, dm, base=None):
    """Run the real `_rebuild_png_one`; return (figure handed to save, forecast_drawn)."""
    captured = {}
    with monkeypatch.context() as m:
        m.setattr(png_cache_manager, "save",
                  lambda site_id, figure: captured.update(fig=figure) or True)
        plot_cache_manager.save(SITE, _base() if base is None else base)
        _, status, _, drawn = mc._rebuild_png_one(SITE, dm, VisualizationManager(), force=True)
    assert status == "rebuilt"
    return captured["fig"], drawn


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------

def _meta(trace) -> dict:
    return trace.meta if isinstance(trace.meta, dict) else {}


def _stamps(fig) -> dict:
    """{source: issue_date} of the forecasts on the figure; one trace per source."""
    stamps = [_meta(t)[KEY] for t in fig.data if KEY in _meta(t)]
    out = {s["source"]: s["issue_date"] for s in stamps}
    assert len(out) == len(stamps), "a source was drawn twice"
    return out


def _recent_lines(fig) -> dict:
    return {_meta(t)["model"]: t for t in fig.data if _meta(t).get("recent_performance")}


def _notes(fig) -> list:
    return list(fig.layout.annotations or [])


def _text(note) -> str:
    """Annotation text without markup and without the leading line sample."""
    return re.sub(r"^[^A-Za-z]+", "", re.sub(r"<[^>]+>", "", note.text)).strip()


def _texts(fig) -> list:
    return [_text(a) for a in _notes(fig)]


def _position(note) -> tuple:
    return (note.x, note.y, note.xshift or 0, note.yshift or 0)


def _snapshot(fig) -> str:
    return fig.to_json()


# ---------------------------------------------------------------------------
# P1, P4, P5 -- what is on the image
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("models", [
    ALL, ("nwrfc", "resid_cast"), ("resid_cast", "ecmwf_mamba"), ("nwrfc",),
    ("resid_cast",), ("ecmwf_mamba",), ()], ids=lambda m: "+".join(m) or "nothing")
def test_p1_r3_p4_every_available_forecast_is_drawn_with_one_dated_entry(monkeypatch, models):
    fig, forecast_drawn = _publish(monkeypatch, _dm(models))

    assert _stamps(fig) == {SOURCE[m]: ISSUED[m] for m in models}
    assert sorted(_texts(fig)) == sorted(LABEL[m] for m in models)
    assert png_cache_manager.undated_forecast_traces(fig) == []
    assert any("(Current)" in (t.name or "") for t in fig.data), "the hydrograph stays"
    assert forecast_drawn is ("nwrfc" in models)        # P4: NWRFC only


def test_p1_mamba_is_the_median_only_and_the_blend_is_absent(monkeypatch):
    fig, _ = _publish(monkeypatch, _dm(ALL))

    (mamba,) = [t for t in fig.data if "ECMWF-Mamba" in (t.name or "")]
    assert _meta(mamba)[KEY]["source"] == "ECMWF-Mamba"
    assert set(mamba.y) == {1000.0}, "q50, not the mean (1500) or a quantile"
    assert not any("Blend" in (t.name or "") for t in fig.data)
    assert len(_stamps(fig)) == 3


@pytest.mark.parametrize("broken", [*ALL, "recent"])
def test_p1_one_source_raising_does_not_cost_the_others(monkeypatch, broken):
    dm = _dm(ALL, recent=_recent())
    accessor = ACCESSOR.get(broken, "get_recent_verification")
    getattr(dm, accessor).side_effect = RuntimeError("down")

    fig, _ = _publish(monkeypatch, dm)

    assert set(_stamps(fig)) == {SOURCE[m] for m in ALL if m != broken}
    assert set(_recent_lines(fig)) == (set() if broken == "recent" else set(ALL))


def test_p5_the_guard_needs_every_models_own_label(monkeypatch):
    fig, _ = _publish(monkeypatch, _dm(ALL, recent=_recent()))
    assert len(_stamps(fig)) == 3
    assert png_cache_manager.undated_forecast_traces(fig) == []

    notes = _notes(fig)
    for model in ALL:
        fig.layout.annotations = [a for a in notes if _text(a) != LABEL[model]]
        assert len(png_cache_manager.undated_forecast_traces(fig)) == 1, model


# ---------------------------------------------------------------------------
# P2 -- _add_dated_resid_cast_forecast
# ---------------------------------------------------------------------------

def test_p2_draws_the_newest_residcast_run_with_its_date():
    dm = _dm()
    days = ("2026-12-11", "2026-12-13", "2026-12-12")        # deliberately not newest-first
    dm.get_resid_cast_forecasts.return_value = [
        _run("resid_cast", d, level=float(d[-2:])) for d in days]
    fig = _base()
    n = len(fig.data)

    assert mc._add_dated_resid_cast_forecast(fig, VisualizationManager(), dm, SITE) is True

    dm.get_resid_cast_forecasts.assert_called_once_with(SITE, num_runs=5, display_unit="cfs")
    (trace,) = fig.data[n:]
    assert trace.meta[KEY] == {"issue_date": "2026-12-13", "source": "ResidCast"}
    assert set(trace.y) == {13.0}
    assert trace.visible is True                             # a PNG has no legend
    assert trace.line.color.lower() == COLORS["resid_cast"].lower()
    assert _texts(fig) == ["ResidCast · 2026-12-13"]


@pytest.mark.parametrize("runs", [
    RuntimeError("down"), None, [], [{"run_date": "2026-12-13", "data": pd.DataFrame()}],
    [{"run_date": "unknown", "data": _run("resid_cast")["data"]}]],
    ids=["raises", "none", "no_runs", "no_trace", "no_date"])
def test_p2_without_a_usable_run_returns_false_and_leaves_the_figure(runs):
    dm = _dm()
    if isinstance(runs, Exception):
        dm.get_resid_cast_forecasts.side_effect = runs
    else:
        dm.get_resid_cast_forecasts.return_value = runs
    fig = _base()
    before = _snapshot(fig)

    assert mc._add_dated_resid_cast_forecast(fig, VisualizationManager(), dm, SITE) is False
    assert _snapshot(fig) == before


# ---------------------------------------------------------------------------
# P3 -- _add_recent_means
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("models", [ALL, ("resid_cast",)], ids=["all", "one"])
def test_p3_draws_only_the_recent_mean_lines_and_returns_their_models(models):
    dm = _dm(recent=_recent(models))
    fig = _base()
    n = len(fig.data)

    drawn = mc._add_recent_means(fig, VisualizationManager(), dm, SITE)

    assert dm.get_recent_verification.call_args.args[0] == SITE
    assert sorted(drawn) == sorted(models)
    added = fig.data[n:]
    assert sorted(_meta(t)["model"] for t in added) == sorted(models)
    for trace in added:
        assert _meta(trace)["kind"] == "line", "the min-max band must not be on the image"
        assert KEY not in _meta(trace), "a recent mean is not a forecast"
        assert trace.line.dash == "dot"
        assert trace.line.color.lower() == COLORS[_meta(trace)["model"]].lower()


@pytest.mark.parametrize("case", ["disabled", "no_data", "none", "garbage", "raises", "drawer"])
def test_p3_nothing_to_draw_or_a_failure_returns_an_empty_list(case):
    vm, dm = VisualizationManager(), _dm()
    returns = {"disabled": {"status": "disabled"}, "none": None, "no_data": _recent(()),
               "garbage": {"status": "ok", "summary": "x"}, "drawer": _recent()}
    if case == "raises":
        dm.get_recent_verification.side_effect = RuntimeError("down")
    else:
        dm.get_recent_verification.return_value = returns[case]
    if case == "drawer":
        vm.add_recent_performance_overlay = MagicMock(side_effect=RuntimeError("boom"))
    fig = _base()
    before = _snapshot(fig)

    assert mc._add_recent_means(fig, vm, dm, SITE) == []
    assert _snapshot(fig) == before


# ---------------------------------------------------------------------------
# R1 -- y-axis
# ---------------------------------------------------------------------------

def _y_top(fig) -> float:
    low, high = fig.layout.yaxis.range
    assert low == 0
    return high


@pytest.mark.parametrize("tallest", ["observed", "realtime", *ALL, "recent"])
def test_r1_ceiling_is_110_percent_of_the_tallest_counted_series(monkeypatch, tallest):
    """High percentile bands (q97 = 70,000 cfs) never set the limit."""
    base = _base(_observed(2000.0 if tallest == "observed" else 600.0), band_scale=100.0)
    # Added by hand: the base builder drops real-time data outside the real
    # current water year. The name is the one it uses.
    base.add_trace(go.Scatter(x=[DOY - 1, DOY], name="Real-time Data", mode="lines",
                              y=[2000.0 if tallest == "realtime" else 500.0] * 2))
    dm = _dm(ALL, recent=_recent(level=2000.0 if tallest == "recent" else 500.0),
             levels={tallest: 2000.0})

    fig, _ = _publish(monkeypatch, dm, base)

    assert _y_top(fig) == pytest.approx(2200.0)


@settings(max_examples=20, deadline=None, suppress_health_check=list(HealthCheck))
@given(observed=st.floats(0.0, 5e4), forecast=st.floats(0.0, 5e4), bands=st.floats(0.0, 500.0))
def test_r1_property_ceiling_ignores_the_bands_and_floors_at_1_cfs(
        monkeypatch, observed, forecast, bands):
    fig, _ = _publish(monkeypatch, _dm(("resid_cast",), levels={"resid_cast": forecast}),
                      _base(_observed(observed), band_scale=bands))
    assert _y_top(fig) == pytest.approx(max(1.10 * max(observed, forecast), 1.0))


@pytest.mark.parametrize("flow,top", [(3.0, 3.3), (0.2, 1.0)])
def test_r1_a_tiny_stream_stays_readable(monkeypatch, flow, top):
    fig, _ = _publish(monkeypatch, _dm(), _base(_observed(flow)))
    assert _y_top(fig) == pytest.approx(top)


def test_r1_only_values_inside_the_x_window_count(monkeypatch):
    base = _base(_observed(600.0, spikes={-17: 50000.0, -16: 1500.0}))
    fig, _ = _publish(monkeypatch, _dm(), base)
    assert _y_top(fig) == pytest.approx(1650.0)


def test_r1_falls_back_to_all_traces_when_nothing_counted_is_in_the_window(monkeypatch):
    """Observations stop 40 days ago and there is no forecast: the bands decide.

    SPEC QUESTION: whether the 1.10 margin applies to the fallback is not
    stated, so anything from the maximum (q97 = 700) to 1.10 x it is accepted.
    """
    fig, _ = _publish(monkeypatch, _dm(), _base(_observed(600.0, last=-40)))
    assert 700.0 <= _y_top(fig) <= 770.0 + 1e-6


# ---------------------------------------------------------------------------
# R2, R4 -- x-window and date ticks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("today,window", [
    (TODAY, (DOY - 16, DOY + 15)),
    (datetime(2026, 10, 5, 12), (1, 20)),         # day 5: clipped at Oct 1
    (datetime(2027, 9, 25, 12), (344, 365)),      # day 360: clipped at Sep 30
], ids=["mid_year", "water_year_start", "water_year_end"])
def test_r2_r4_window_and_calendar_ticks(monkeypatch, today, window):
    _freeze(monkeypatch, today)
    fig, _ = _publish(monkeypatch, _dm())
    axis = fig.layout.xaxis

    assert tuple(axis.range) == window
    assert axis.title.text == "Date"

    vals = [int(v) for v in axis.tickvals]
    assert len(vals) >= 3 and len(vals) == len(axis.ticktext)
    assert get_day_of_water_year(pd.Timestamp(today.date()), WATER_YEAR_START) in vals
    assert {b - a for a, b in zip(vals, vals[1:])} == {5}
    assert vals[0] - window[0] < 5 and window[1] - vals[-1] < 5, "ticks must span the window"
    for val, text in zip(vals, axis.ticktext):
        date = datetime(2026, 10, 1) + timedelta(days=val - 1)
        assert text == f"{date:%b} {date.day}"


# ---------------------------------------------------------------------------
# R3 -- the key above the plot
# ---------------------------------------------------------------------------

def test_r3_entries_are_unboxed_dark_text_with_a_coloured_sample(monkeypatch):
    fig, _ = _publish(monkeypatch, _dm(ALL))
    notes = {_text(a): a for a in _notes(fig)}

    for model, colour in COLORS.items():
        note = notes[LABEL[model]]
        assert note.yref == "paper" and note.y >= 1, "the key must not cover data"
        assert note.showarrow is False
        assert note.bgcolor in (None, "rgba(0,0,0,0)")
        assert note.borderwidth == 0 or note.bordercolor in (None, "rgba(0,0,0,0)")

        # The sample carries the series colour; the words do not.
        coloured = re.findall(rf"<span[^>]*{colour}[^>]*>(.*?)</span>", note.text, re.I)
        assert coloured, f"no {colour} line sample in {note.text!r}"
        assert not any(re.search("[A-Za-z]", c) for c in coloured), note.text
        ink = note.font.color or "#000000"
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", ink), ink
        assert sum(int(ink[i:i + 2], 16) for i in (1, 3, 5)) / 3 < 110, f"{ink} is not dark"


def test_r3_slots_fill_in_order_never_overlap_and_fit_the_margin(monkeypatch):
    full, _ = _publish(monkeypatch, _dm(ALL, recent=_recent()))
    slots = [_position(a) for a in _notes(full)]
    assert len(slots) == 4 and len(set(slots)) == 4          # three models + recent mean

    margin = full.layout.margin
    plot_height = full.layout.height - margin.t - margin.b
    for x, y, _, yshift in slots:
        assert (y - 1) * plot_height + yshift < margin.t, "an entry is off the image"

    for models in (("ecmwf_mamba",), ("resid_cast",), ("nwrfc", "ecmwf_mamba")):
        fig, _ = _publish(monkeypatch, _dm(models))
        assert [_position(a) for a in _notes(fig)] == slots[:len(models)], models


def test_r3_recent_mean_is_explained_once_and_only_when_drawn(monkeypatch):
    with_recent, _ = _publish(monkeypatch, _dm(ALL, recent=_recent()))
    without, _ = _publish(monkeypatch, _dm(ALL))

    assert sum("recent mean" in t for t in _texts(with_recent)) == 1
    assert not any("only" in t for t in _texts(with_recent))
    assert set(LABEL.values()) <= set(_texts(with_recent))
    assert not any("recent mean" in t for t in _texts(without))


def test_r3_a_model_with_only_a_recent_mean_gets_its_own_entry(monkeypatch):
    fig, _ = _publish(monkeypatch, _dm(("nwrfc",), recent=_recent(("nwrfc", "resid_cast"))))
    texts = _texts(fig)

    assert LABEL["nwrfc"] in texts
    assert texts.count("ResidCast · recent mean only") == 1
    assert len(texts) == 3, texts                            # + the dotted-style entry
    assert len({_position(a) for a in _notes(fig)}) == 3
