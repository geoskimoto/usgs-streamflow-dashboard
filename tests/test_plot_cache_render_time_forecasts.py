"""Forecast overlays are drawn at render time, never served from the plot cache (task B7).

The defect this file exists to make unrepeatable: ``plot_cache_manager`` entries
are valid until Oct 1, and the fast path re-used the cached figure *as it was
built*. A plot cached on 2026-12-15 therefore still drew the 2026-12-15 forecast
on 2026-12-20 — correctly dated, but genuinely stale. That is ARCHITECTURE.md
§6.6 one layer up: a stale forecast rendered as current, with the honesty of the
screen resting on a user reading the issue date and the ``⏱ Cached Nd ago``
badge and doing the arithmetic between them.

It was never ensemble-specific. The NWRFC and ResidCast traces in a cached
figure were equally old and carried **no date at all**; the ECMWF-Mamba
Ensemble only made it
visible by being the first overlay with a ``freshness`` block.

Owner's ruling, which these tests pin:

* the **historical hydrograph** is cached (it is stable and it is the expensive
  part);
* **every forecast overlay** — ECMWF-Mamba, NWRFC and ResidCast (and the
  blended trace that shares the figure) — is drawn fresh on each render.

(The EA-LSTM trace was a fourth until 2026-12-16, when that product was
retired and its overlay removed.)

The central test is :func:`test_a_cache_hit_on_a_later_day_draws_todays_forecast`
— a figure served from cache must show the *current* forecast, not the one baked
in when it was cached.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import pytest

import app as app_module
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager


SITE = "14187500"

# Every legend name a forecast overlay can produce. A figure that carries none
# of these carries no forecast.
FORECAST_NAME_FRAGMENTS = (
    "ECMWF-Mamba Ensemble",   # ensemble quantile fan
    "NWRFC Forecast",  # NWRFC
    "Forecast (",      # older NWRFC runs
    "ResidCast",       # ResidCast variants
    "MuTHRE",
    "XGBoost",
    "LSTM",
    "Blended",
)


# ---------------------------------------------------------------------------
# Fixtures: the historical half and the forecast half of a water-year figure
# ---------------------------------------------------------------------------

def _stats() -> pd.DataFrame:
    return pd.DataFrame({
        "day_of_wy": list(range(1, 367)),
        "q03": [50.0] * 366,
        "q10": [100.0] * 366,
        "q25": [200.0] * 366,
        "q50": [300.0] * 366,
        "q75": [400.0] * 366,
        "q90": [500.0] * 366,
        "q97": [600.0] * 366,
        "mean": [310.0] * 366,
        "median": [300.0] * 366,
    })


def _current_year() -> pd.DataFrame:
    idx = pd.date_range("2025-10-01", periods=70, freq="D")
    return pd.DataFrame({"datetime": idx, "discharge_cfs": [320.0] * len(idx)})


def _ensemble_frame(start: str, n: int = 14) -> pd.DataFrame:
    dates = pd.date_range(start, periods=n, freq="D")
    base = [700.0 + i * 10 for i in range(n)]
    return pd.DataFrame({
        "datetime": dates,
        "discharge_cfs": base,
        "q05": [v * 0.70 for v in base],
        "q25": [v * 0.85 for v in base],
        "q50": [v * 0.96 for v in base],
        "q75": [v * 1.12 for v in base],
        "q95": [v * 1.40 for v in base],
    })


def _ensemble_run(issue_date: str):
    """One ensemble run, shaped exactly like EnsembleForecastAdapter output."""
    return [{
        "run_date": issue_date,
        "model_label": "ECMWF-Mamba Ensemble",
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": _ensemble_frame(issue_date),
        "units": "cfs",
        "run": {"issue_date": issue_date},
        "freshness": {
            "as_of": f"{issue_date}T14:00:00Z",
            "age_days": 0,
            "stale": False,
            "stale_reason": None,
            "stale_threshold_days": 2,
            "expected_issue_date": issue_date,
            "missing_issue_dates": [],
        },
        "quantile_basis": "vincent_average_over_8_checkpoints",
        "n_members_means": "weather ensemble member count, not a quantile member count",
        "prediction_kind": "quantile_vincent",
        "status": "ok",
    }]


def _nwrfc_run(run_date: str, level: float):
    """One NWRFC run. `level` is the trace's constant discharge, so a test can
    tell which run is on the figure without parsing a legend string — NWRFC
    traces carry no issue date in their name, which is the whole reason a cached
    one was undetectable.
    """
    dates = pd.date_range(run_date, periods=10, freq="D")
    return [{
        "run_date": run_date,
        "data": pd.DataFrame({"datetime": dates, "discharge_cfs": [level] * len(dates)}),
    }]


def _resid_run(run_date: str, level: float):
    dates = pd.date_range(run_date, periods=10, freq="D")
    return [{
        "run_date": run_date,
        "model_label": "ResidCast",
        "model_key": "selection/composite",
        "source": "resid_cast",
        "data": pd.DataFrame({"datetime": dates, "discharge_cfs": [level] * len(dates)}),
    }]


def _forecast_kwargs(issue_date: str, level: float) -> dict:
    return dict(
        forecast_data=_nwrfc_run(issue_date, level),
        resid_cast_data=_resid_run(issue_date, level + 1.0),
        blended_data=None,
        ensemble_data=_ensemble_run(issue_date),
    )


def _names(fig: go.Figure) -> list[str]:
    return [(t.name or "") for t in fig.data]


def _forecast_traces(fig: go.Figure) -> list[str]:
    return [n for n in _names(fig)
            if any(f in n for f in FORECAST_NAME_FRAGMENTS)]


def _issue_date_on(fig: go.Figure):
    meta = fig.layout.meta if isinstance(fig.layout.meta, dict) else {}
    return (meta.get("product_a") or {}).get("issue_date")


def _levels(fig: go.Figure, name_fragment: str) -> set[float]:
    """Y values of the traces whose name contains `name_fragment`."""
    out = set()
    for t in fig.data:
        if name_fragment not in (t.name or ""):
            continue
        ys = t.y
        if ys is None:
            continue
        for y in ys:
            out.add(float(y))
    return out


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    """Redirect the plot cache to a temp dir so nothing touches data/plot_cache."""
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------------------
# THE central test — the one that would have caught the original defect
# ---------------------------------------------------------------------------

def test_a_cache_hit_on_a_later_day_draws_todays_forecast(cache_dir):
    """Cache a figure with Monday's forecast; render it on Friday.

    The figure that reaches the screen must carry **Friday's** forecast. This
    is the defect in one assertion: before B7 the cached figure was re-used as
    built, so Monday's fan was still on screen five days later.

    Load-bearing assertions, in order of what they discriminate:

    * ``_issue_date_on(served)`` — the ensemble's dated fan is the easy half;
    * ``_levels(served, "NWRFC Forecast")`` — the hard half, and the reason the
      scope is all three sources: an NWRFC trace carries no date, so only its
      *values* can tell Monday's run from Friday's.
    """
    vm = VisualizationManager()

    # ── Monday: build and cache ────────────────────────────────────────────
    monday = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    vm.add_forecast_layers(monday, **_forecast_kwargs("2026-12-14", 1000.0))
    plot_cache_manager.save(SITE, vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats()))

    # ── Friday: a cache hit, then today's forecast on top ──────────────────
    fig_dict, _ = plot_cache_manager.get(SITE)
    assert fig_dict is not None, "the historical base must still be a cache hit"
    served = go.Figure(fig_dict)
    vm.add_forecast_layers(served, **_forecast_kwargs("2026-12-18", 2000.0))

    assert _issue_date_on(served) == "2026-12-18"
    assert 2000.0 in _levels(served, "NWRFC Forecast")
    assert 1000.0 not in _levels(served, "NWRFC Forecast")


def test_the_cached_figure_itself_carries_no_forecast_trace(cache_dir):
    """What goes into the cache is the historical hydrograph and nothing else.

    If a single forecast trace is cached, it is stale the next day and there is
    no way to tell from the figure how old it is — the NWRFC and ResidCast
    traces carry no issue date at all.
    """
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    plot_cache_manager.save(SITE, base)

    fig_dict, _ = plot_cache_manager.get(SITE)
    restored = go.Figure(fig_dict)
    assert _forecast_traces(restored) == []
    # ...and not because the base is empty: the historical content is there.
    assert any("Current" in n for n in _names(restored))
    assert any("percentile" in n for n in _names(restored))


# ---------------------------------------------------------------------------
# The same property through the real callback, which is where it actually broke
# ---------------------------------------------------------------------------

def _mock_data_manager(issue_date: str, level: float):
    dm = MagicMock()
    dm.get_data_source_info.return_value = {"source_name": "Test"}
    dm.get_current_year_data.return_value = _current_year()
    dm.get_flow_statistics.return_value = _stats()
    dm.get_realtime_data.return_value = pd.DataFrame()
    dm.get_nwrfc_forecasts.return_value = _nwrfc_run(issue_date, level)
    dm.get_resid_cast_forecasts.return_value = _resid_run(issue_date, level + 1.0)
    dm.get_blended_forecasts.return_value = None
    dm.convert_forecast_runs.return_value = None
    dm.get_ensemble_forecasts.return_value = _ensemble_run(issue_date)
    return dm


def _issue_days() -> tuple[str, str]:
    """Issue dates of a run from four days ago and of today's run, by Pacific calendar day.

    The plot callback leaves out forecasts that have ended, so fixed dates would expire. Both of
    these still reach into the future: the shortest run built here is 10 days long.
    """
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    return (today - timedelta(days=4)).isoformat(), today.isoformat()


def _run_callback(issue_date: str, level: float):
    """Invoke the real plot callback the way the dashboard does."""
    dm = _mock_data_manager(issue_date, level)
    with patch.object(app_module, "data_manager", dm), \
         patch.object(app_module, "callback_context") as ctx:
        ctx.triggered = []
        ctx.triggered_id = None
        children, fig_dict, cache_meta = app_module.update_multi_plots(
            SITE, "", 600, [], "current", False, 0, "cfs",
            [{"site_id": SITE, "station_name": "Test Station"}], 1200,
        )
    return children, fig_dict, cache_meta


def _graph_figure(children) -> go.Figure:
    """Pull the dcc.Graph figure out of the returned card."""
    found = []

    def walk(node):
        if node is None or isinstance(node, (str, int, float, bool)):
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
            return
        fig = getattr(node, "figure", None)
        if isinstance(fig, go.Figure):
            found.append(fig)
        walk(getattr(node, "children", None))

    walk(children)
    assert found, "no dcc.Graph figure in the callback output"
    return found[0]


def test_the_callback_redraws_the_forecast_on_a_cache_hit(cache_dir):
    """End to end: first call populates the cache, second call hits it.

    The second call must still render the *second* day's forecast. This is the
    production sequence — one user clicks a station on Monday, another clicks it
    on Friday — and it is the one a per-function test can miss, because the
    wiring in ``update_multi_plots`` is where the cached figure was re-used.
    """
    monday, friday = _issue_days()
    children_1, _, meta_1 = _run_callback(monday, 1000.0)
    assert meta_1 == {} or meta_1 is None or not meta_1.get("cached"), \
        "first call must be a cache miss"
    assert _issue_date_on(_graph_figure(children_1)) == monday

    children_2, _, meta_2 = _run_callback(friday, 2000.0)
    assert meta_2 is not None and meta_2.get("cached") is True, \
        "second call must be served from the plot cache"

    served = _graph_figure(children_2)
    assert _issue_date_on(served) == friday
    assert 2000.0 in _levels(served, "NWRFC Forecast")
    assert 1000.0 not in _levels(served, "NWRFC Forecast")
    assert 2001.0 in _levels(served, "ResidCast")
    assert 1001.0 not in _levels(served, "ResidCast")


def test_the_badge_on_a_cache_hit_states_todays_issue_date(cache_dir):
    """``product_a_badge`` reads the figure, so redrawing the fan is what keeps
    it honest. A cache hit must badge the issue date of the run now on screen.
    """
    monday, friday = _issue_days()
    _run_callback(monday, 1000.0)
    children, _, meta = _run_callback(friday, 2000.0)
    assert meta.get("cached") is True

    header_text = []

    def walk(node):
        if node is None or isinstance(node, (int, float, bool)):
            return
        if isinstance(node, str):
            header_text.append(node)
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
            return
        walk(getattr(node, "children", None))

    walk(children)
    text = " ".join(header_text)
    assert f"issued {friday}" in text
    assert f"issued {monday}" not in text


def test_a_cache_hit_does_not_duplicate_the_forecast_traces(cache_dir):
    """Overlaying at render time must not stack on top of a baked-in copy.

    A pre-B7 cache entry has the overlays inside it; adding fresh ones would
    draw both fans, the old one indistinguishable from the new. The guard is
    that no forecast trace is in the cache at all — asserted here on the real
    callback so the two halves (what is saved, what is drawn) cannot drift.
    """
    monday, friday = _issue_days()
    _run_callback(monday, 1000.0)
    children, _, _ = _run_callback(friday, 2000.0)
    served = _graph_figure(children)
    names = _forecast_traces(served)
    assert len(names) == len(set(names)), f"duplicated forecast traces: {names}"
    # Exactly one ensemble fan: 4 band edges + q50 + mean, two legend entries.
    assert len([n for n in names if n.startswith("ECMWF-Mamba Ensemble")]) == 6
    assert len([n for n in names if "quantiles (" in n]) == 2
    # One NWRFC line and one ResidCast line, not two of each.
    assert len([n for n in names if "NWRFC Forecast" in n]) == 1
    assert len([n for n in names if "ResidCast" in n]) == 1


# ---------------------------------------------------------------------------
# A pre-B7 cache entry must not be served
# ---------------------------------------------------------------------------

def test_a_pre_b7_cache_entry_is_a_miss(cache_dir):
    """Entries written before this change have the overlays baked in.

    They carry no ``figure_content`` marker, exactly as pre-unit-toggle entries
    carried no ``display_unit``, and are treated the same way: a miss, rebuilt.
    Serving one would draw a stale fan *and* a fresh one on the same axes.
    """
    vm = VisualizationManager()
    legacy = vm.create_fast_water_year_plot(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats(),
        **_forecast_kwargs("2026-12-14", 1000.0))
    assert _forecast_traces(legacy), "fixture must actually contain overlays"

    wy = plot_cache_manager._current_water_year()
    (cache_dir / f"{SITE}_WY{wy}.json").write_text(legacy.to_json())
    (cache_dir / f"{SITE}_WY{wy}.meta.json").write_text(json.dumps({
        "generated_at": datetime.now().isoformat(),
        "site_id": SITE,
        "water_year": wy,
        "display_unit": "cfs",
    }))

    assert plot_cache_manager.get(SITE) == (None, None)
    assert plot_cache_manager.exists(SITE) is False


def test_a_b7_cache_entry_is_a_hit(cache_dir):
    """The converse, so the marker check cannot be rejecting everything."""
    vm = VisualizationManager()
    plot_cache_manager.save(SITE, vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats()))
    assert plot_cache_manager.exists(SITE) is True
    fig_dict, generated_at = plot_cache_manager.get(SITE)
    assert fig_dict is not None
    assert isinstance(generated_at, datetime)


# ---------------------------------------------------------------------------
# create_fast_water_year_plot still composes both halves
# ---------------------------------------------------------------------------

def test_the_fast_plot_is_the_base_plus_the_render_time_layers():
    """The split must not change what the uncached path draws.

    ``create_fast_water_year_plot`` is still the whole figure; it is now
    composed of the two halves, which is what lets the cache hold only the
    first.
    """
    vm = VisualizationManager()
    kwargs = _forecast_kwargs("2026-12-15", 1000.0)

    whole = vm.create_fast_water_year_plot(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats(),
        **kwargs)

    composed = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    vm.add_forecast_layers(composed, **kwargs)

    assert _names(whole) == _names(composed)
    assert _issue_date_on(whole) == _issue_date_on(composed) == "2026-12-15"


def test_the_base_carries_the_historical_series_and_no_forecast():
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    names = _names(base)
    assert _forecast_traces(base) == []
    assert any("percentile" in n for n in names)
    assert any("Long-term" in n for n in names)
    assert any("Current" in n for n in names)


def test_the_today_line_and_forecast_window_are_drawn_at_render_time():
    """The "Today" rule and the Forecast range button are the reference frame the
    fan is read against.

    Leaving them in the cache would put a freshly-drawn forecast to the *right*
    of a five-day-old "Today" marker, and the Forecast button's window — whose
    y-range is computed from the forecast traces — would be scaled to a run that
    is no longer on the figure.
    """
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    assert not (base.layout.shapes or []), "no Today line in the cached base"
    assert not (base.layout.updatemenus or []), "no range buttons in the cached base"

    vm.add_forecast_layers(base, **_forecast_kwargs("2026-12-15", 1000.0))
    shapes = base.layout.shapes or []
    assert any(getattr(s, "x0", None) == getattr(s, "x1", None) for s in shapes), \
        "render must add the Today line"
    assert base.layout.updatemenus, "render must add the range buttons"


def test_the_forecast_window_is_scaled_to_the_forecast_now_on_screen():
    """The Forecast button's y-range comes from the traces in its window.

    Computed in the cached half it would describe the cached run. Two different
    forecasts over the same base must therefore produce two different windows.
    """
    vm = VisualizationManager()
    today = pd.Timestamp.now().normalize().strftime("%Y-%m-%d")

    def _window(level):
        base = vm.create_water_year_base(
            site_id=SITE, current_year_data=_current_year(), statistics=_stats())
        vm.add_forecast_layers(base, **_forecast_kwargs(today, level))
        buttons = base.layout.updatemenus[0].buttons
        return buttons[0].args[0].get("yaxis.range")

    low, high = _window(500.0), _window(50_000.0)
    assert low is not None and high is not None
    assert high[1] > low[1]


# ---------------------------------------------------------------------------
# All three sources, per the ruling's scope
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key,fragment", [
    ("ensemble_data", "ECMWF-Mamba Ensemble"),
    ("forecast_data", "NWRFC Forecast"),
    ("resid_cast_data", "ResidCast"),
])
def test_every_source_is_drawn_by_the_render_time_half(key, fragment):
    """Scope is all three sources. Fixing one would leave the shared figure
    self-inconsistent: a fresh ensemble fan beside a five-day-old NWRFC line.
    """
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    assert not [n for n in _names(base) if fragment in n]

    kwargs = {k: v for k, v in _forecast_kwargs("2026-12-15", 1000.0).items()
              if k == key}
    vm.add_forecast_layers(base, **kwargs)
    assert [n for n in _names(base) if fragment in n], \
        f"{key} must be drawn by add_forecast_layers"


def test_the_absent_product_a_state_is_recorded_by_the_render_time_half():
    """``_add_ensemble_overlay`` is called unconditionally — "no forecast" is a
    positive fact on the figure, and it must be written at render time too, or a
    cache hit for a basin the ensemble does not cover would badge nothing at all.
    """
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    vm.add_forecast_layers(base, ensemble_data=None)
    meta = base.layout.meta if isinstance(base.layout.meta, dict) else {}
    assert meta.get("product_a") == {
        "available": False, "issue_date": None, "reason": "no_run"}


# ---------------------------------------------------------------------------
# The nightly warmer is the other writer, and the one that matters most
# ---------------------------------------------------------------------------

def test_the_cache_warmer_caches_a_figure_with_no_forecast_on_it(cache_dir):
    """``manage_cache.py rebuild_plots`` populates production's cache at 01:00.

    It is the writer that matters most: it runs ``--force`` over the ~226 NWRFC
    stations, so whatever shape it writes is the shape production serves all
    day. If it bakes the overlays back in, every other guard here is moot.
    """
    import manage_cache as mc
    from usgs_dashboard.components.viz_manager import get_visualization_manager

    dm = MagicMock()
    dm.get_current_year_data.return_value = _current_year()
    dm.get_flow_statistics.return_value = _stats()
    dm.get_realtime_data.return_value = pd.DataFrame()
    # If the warmer still asked for forecasts it would get a real run back, so a
    # figure with no forecast trace on it is not an artefact of an empty mock.
    dm.get_forecast_data.return_value = _nwrfc_run("2026-12-14", 1000.0)
    dm.get_resid_cast_forecasts.return_value = _resid_run("2026-12-14", 1001.0)

    site, status, _ = mc._rebuild_plot_one(SITE, dm, get_visualization_manager(),
                                           force=True)
    assert status == "rebuilt", status

    fig_dict, _ = plot_cache_manager.get(SITE)
    assert fig_dict is not None
    assert _forecast_traces(go.Figure(fig_dict)) == []


# ---------------------------------------------------------------------------
# The cache must keep its value for the historical series
# ---------------------------------------------------------------------------

def test_the_historical_series_is_still_cached_not_recomputed(cache_dir):
    """The point of keeping the cache: a hit must not re-read the stats or the
    current-year record. Only the forecasts are re-fetched.
    """
    _run_callback("2026-12-14", 1000.0)

    dm = _mock_data_manager("2026-12-18", 2000.0)
    with patch.object(app_module, "data_manager", dm), \
         patch.object(app_module, "callback_context") as ctx:
        ctx.triggered = []
        ctx.triggered_id = None
        app_module.update_multi_plots(
            SITE, "", 600, [], "current", False, 0, "cfs",
            [{"site_id": SITE, "station_name": "Test Station"}], 1200,
        )

    assert dm.get_flow_statistics.call_count == 0, \
        "a cache hit must not recompute the statistics"
    assert dm.get_current_year_data.call_count == 0, \
        "a cache hit must not re-read the current water year"
    assert dm.get_ensemble_forecasts.call_count == 1, \
        "a cache hit must re-fetch the forecast"
