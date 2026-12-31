"""The hover-tooltip PNG also carries the ECMWF-Mamba median (q50), dated.

Owner request 2026-12-26. Since B8/B9 a thumbnail bakes in exactly one forecast,
the newest NWRFC run, with its issue date drawn on the image. This adds a second
baked-in line: the ECMWF-Mamba ("Product A") **median**, and only the median --
no quantile band, no band edges, no mean. It is subject to the same rule that
makes a baked-in forecast tolerable at all: its issue date is on the picture,
and ``png_cache_manager.save`` refuses the figure if it is not.

Written from the specification (T1-T9) before the implementation exists, by an
agent that does not implement it. ``manage_cache._add_dated_mamba_median`` is
therefore expected to be missing when this file is first run.

Spec, as numbered in the task:

T1  ``_add_dated_mamba_median(fig, vm, dm, site_id) -> bool`` is called by
    ``_rebuild_png_one`` after the NWRFC forecast and before the axes are
    clipped; it fetches ``dm.get_ensemble_forecasts(site_id, display_unit='cfs')``.
T2  Exactly one trace: the q50 line as ``vm._add_ensemble_overlay`` draws it.
T3  ``meta`` stamp + a visible label, added together or not at all.
T4  Issue date is ``str(run['issue_date'] or entry['run_date'])[:10]``; a stale
    run is still drawn, under its own date.
T5  Both labels on the image, at different ``y``; NWRFC unchanged.
T6  Degradation: nothing drawn, nothing left behind, thumbnail still published.
T7  The clipped y-ceiling accounts for the median.
T8  The publish guard still refuses an undated Mamba median.
T9  ``forecast_drawn`` still means NWRFC only; no other source; the interactive
    figure is unaffected.

Units: every discharge value in this file is in cfs.

AMENDED all-forecasts 2026-12-31, for
docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md: the
label is now an unboxed key entry above the plot in dark ink (R3), the trace
also names its model in ``meta`` (C4), and ResidCast is allowed on the image
(P1). ``_dm`` offers no ResidCast run and no recent verification; those cases
are in tests/test_png_all_forecasts.py.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import plotly.graph_objects as go
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import manage_cache as mc
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager
from usgs_dashboard.utils.config import ENSEMBLE_MODEL_NAME

SITE = "14187500"
MAMBA_SOURCE = "ECMWF-Mamba"
QUANTILE_COLS = ("q05", "q25", "q50", "q75", "q95")

# Sources that must never be on a thumbnail. ECMWF-Mamba is deliberately absent:
# it is allowed, but only as the single median line. ResidCast left the list on
# 2026-12-31 (P1).
FORBIDDEN_SOURCE_FRAGMENTS = (
    "MuTHRE", "XGBoost", "LSTM", "EA-LSTM", "Blended",
)

# Name fragments of everything the drawer adds *besides* the median line.
NON_MEDIAN_FRAGMENTS = ("q05", "q25", "q75", "q95", "quantiles", "mean")


# ---------------------------------------------------------------------------
# Fixtures and builders
# ---------------------------------------------------------------------------

@pytest.fixture
def cache_dirs(tmp_path, monkeypatch):
    """Redirect both caches so nothing touches data/plot_cache or data/png_cache."""
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    (tmp_path / "plots").mkdir()
    (tmp_path / "pngs").mkdir()
    return tmp_path


def _stats() -> pd.DataFrame:
    return pd.DataFrame({
        "day_of_wy": list(range(1, 367)),
        "q03": [50.0] * 366,
        "q10": [100.0] * 366,
        "q25": [200.0] * 366,
        "q50": [300.0] * 366,
        "q75": [400.0] * 366,
        "q90": [500.0] * 366,
        "q97": [700.0] * 366,
        "mean": [320.0] * 366,
        "median": [300.0] * 366,
    })


def _current_year() -> pd.DataFrame:
    """Observed discharge (cfs) up to today, so the clipped window is not empty."""
    end = pd.Timestamp.now().normalize()
    idx = pd.date_range(end - pd.Timedelta(days=70), end, freq="D")
    return pd.DataFrame({"datetime": idx, "discharge_cfs": [600.0] * len(idx)})


def _base_fig(vm: VisualizationManager) -> go.Figure:
    return vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())


def _cache_a_base(vm: VisualizationManager) -> None:
    plot_cache_manager.save(SITE, _base_fig(vm))


def _pacific_now() -> datetime:
    return datetime.now(png_cache_manager.PACIFIC_TZ)


def _today() -> str:
    return pd.Timestamp.now().date().isoformat()


def _nwrfc_run(day_offset: int = 0, level_cfs: float = 1500.0) -> dict:
    """An NWRFC run issued at 08:30 Pacific, ``run_date`` as a UTC ISO string."""
    pac = _pacific_now() + timedelta(days=day_offset)
    issued = pac.replace(hour=8, minute=30, second=0, microsecond=0)
    stamps = pd.date_range(pd.Timestamp(issued.date()), periods=40, freq="6h")
    return {
        "run_date": issued.astimezone(timezone.utc).isoformat(),
        "data": pd.DataFrame({"datetime": stamps,
                              "discharge_cfs": [level_cfs] * len(stamps)}),
    }


def _mamba_frame(median_cfs: float = 800.0, n: int = 14,
                 q95_factor: float = 1.40) -> pd.DataFrame:
    """A Product A frame in the shape ``EnsembleForecastAdapter`` returns.

    Starts today so it sits inside the thumbnail's clipped window. The
    median rises a little each day so "same y values" cannot be satisfied by a
    constant, and the mean (``discharge_cfs``) is a visibly different series
    from q50 so keeping the wrong line is detectable.
    """
    dates = pd.date_range(pd.Timestamp.now().normalize(), periods=n, freq="D")
    q50 = [median_cfs + 7.0 * i for i in range(n)]
    return pd.DataFrame({
        "datetime": dates,
        "discharge_cfs": [v * 1.25 for v in q50],   # the mean, NOT the median
        "q05": [v * 0.70 for v in q50],
        "q25": [v * 0.85 for v in q50],
        "q50": q50,
        "q75": [v * 1.12 for v in q50],
        "q95": [v * q95_factor for v in q50],
        "lead": list(range(1, n + 1)),
        "n_members": [50] * n,
    })


def _mamba_entry(issue_date: str | None = None, median_cfs: float = 800.0,
                 **overrides) -> list:
    """``get_ensemble_forecasts`` output: a list of exactly one fresh run."""
    issue_date = issue_date or _today()
    entry = {
        "run_date": issue_date,
        "model_label": ENSEMBLE_MODEL_NAME,
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": _mamba_frame(median_cfs),
        "units": "cfs",
        "basin": {"basin_key": "hysets_14187500", "window_start_utc_hour": 7},
        "run": {"issue_date": issue_date, "area_km2_used": 240.347},
        "freshness": {
            "as_of": f"{issue_date}T14:18:59Z",
            "age_days": 0,
            "stale": False,
            "stale_reason": None,
            "stale_threshold_days": 2,
            "expected_issue_date": issue_date,
            "missing_issue_dates": [],
        },
        "prediction_kind": "quantile_vincent",
        "quantile_basis": "vincent_average_over_8_checkpoints",
        "n_members_means": "weather ensemble member count, not a quantile member count",
        "worst_quality_severity": "informational",
        "status": "ok",
    }
    entry.update(overrides)
    return [entry]


def _stale_mamba_entry(issue_date: str, age_days: int = 9,
                       median_cfs: float = 800.0) -> list:
    return _mamba_entry(
        issue_date=issue_date, median_cfs=median_cfs,
        freshness={
            "as_of": f"{_today()}T14:18:59Z",
            "age_days": age_days,
            "stale": True,
            "stale_reason": "no_recent_run",
            "stale_threshold_days": 2,
            "expected_issue_date": _today(),
            "missing_issue_dates": [],
        })


def _dm(mamba=None, nwrfc=None) -> MagicMock:
    """A data manager with NWRFC and ECMWF-Mamba set explicitly.

    The blended accessor returns a real, drawable run at 9999 cfs, so "no
    other source on the thumbnail" cannot be an artefact of empty mocks.
    ResidCast and recent verification are allowed since 2026-12-31 and are
    empty here, which keeps this file about NWRFC and the median.
    """
    dm = MagicMock()
    dm.get_nwrfc_forecasts.return_value = nwrfc
    dm.get_ensemble_forecasts.return_value = mamba
    dm.get_realtime_data.return_value = pd.DataFrame()
    other = [dict(_nwrfc_run(0, 9999.0), model_label="ResidCast",
                  model_key="selection/composite", source="resid_cast")]
    dm.get_resid_cast_forecasts.return_value = []
    dm.get_recent_verification.return_value = {"status": "disabled"}
    dm.get_blended_forecasts.return_value = other
    dm.convert_forecast_runs.return_value = other
    return dm


def _mamba_traces(fig: go.Figure) -> list:
    """Traces stamped as the thumbnail's ECMWF-Mamba forecast."""
    out = []
    for t in fig.data:
        meta = getattr(t, "meta", None)
        if not isinstance(meta, dict):
            continue
        stamp = meta.get(png_cache_manager.FORECAST_META_KEY)
        if isinstance(stamp, dict) and stamp.get("source") == MAMBA_SOURCE:
            out.append(t)
    return out


def _nwrfc_traces(fig: go.Figure) -> list:
    out = []
    for t in fig.data:
        meta = getattr(t, "meta", None)
        if not isinstance(meta, dict):
            continue
        stamp = meta.get(png_cache_manager.FORECAST_META_KEY)
        if isinstance(stamp, dict) and stamp.get("source") == "NWRFC":
            out.append(t)
    return out


def _annotations(fig: go.Figure) -> list:
    return list(fig.layout.annotations or [])


def _label_text(annotation) -> str:
    """Label text without markup and without the leading line sample (R3)."""
    plain = re.sub(r"<[^>]+>", "", annotation.text or "")
    return re.sub(r"^[^A-Za-z]+", "", plain).strip()


def _annotation_texts(fig: go.Figure) -> list[str]:
    return [_label_text(a) for a in _annotations(fig) if isinstance(a.text, str)]


def _mamba_labels(fig: go.Figure) -> list:
    return [a for a in _annotations(fig)
            if _label_text(a).startswith("ECMWF-Mamba median")]


def _is_visible(annotation) -> bool:
    return (annotation.visible is not False
            and (annotation.opacity is None or annotation.opacity > 0))


def _expected_label(issue_date: str) -> str:
    return f"ECMWF-Mamba median · {issue_date}"


def _reference_median(vm: VisualizationManager, entry: list):
    """The q50 line as the interactive drawer draws it, on a scratch figure."""
    scratch = _base_fig(vm)
    n_before = len(scratch.data)
    vm._add_ensemble_overlay(scratch, entry, unit="cfs")
    medians = [t for t in list(scratch.data)[n_before:]
               if "median q50" in (t.name or "")]
    assert len(medians) == 1, "test setup: the drawer must draw this entry"
    return medians[0]


def _ys(trace) -> list[float]:
    return [float(v) for v in trace.y]


def _snapshot(fig: go.Figure) -> tuple:
    """Everything a refused run could leave behind on traces or annotations."""
    return (
        [(t.name, None if getattr(t, "y", None) is None else tuple(float(v) for v in t.y))
         for t in fig.data],
        [a.text for a in _annotations(fig)],
    )


def _published(monkeypatch, dm, force: bool = True) -> dict:
    """Drive the real ``_rebuild_png_one``; capture what it hands to ``save``.

    ``save`` is replaced by a spy that keeps the figure and skips the kaleido
    render. The guard inside the real ``save`` is exercised separately (T8).
    """
    captured: dict = {}

    def _spy(site_id, figure):
        captured["site_id"] = site_id
        captured["figure"] = figure
        return True

    monkeypatch.setattr(png_cache_manager, "save", _spy)
    result = mc._rebuild_png_one(SITE, dm, VisualizationManager(), force=force)
    captured["result"] = result
    captured["status"] = result[1]
    captured["forecast_drawn"] = result[3]
    return captured


# ---------------------------------------------------------------------------
# T1 -- the function, its fetch, and where _rebuild_png_one calls it
# ---------------------------------------------------------------------------

def test_t1_the_median_is_fetched_for_the_site_in_cfs():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    dm = _dm(mamba=_mamba_entry())

    mc._add_dated_mamba_median(fig, vm, dm, SITE)

    assert dm.get_ensemble_forecasts.call_count == 1
    args, kwargs = dm.get_ensemble_forecasts.call_args
    site_arg = args[0] if args else kwargs.get("site_id")
    assert site_arg == SITE
    # Units are explicit: the thumbnail's y-axis is titled "Flow (cfs)".
    assert kwargs.get("display_unit", args[1] if len(args) > 1 else None) == "cfs"


def test_t1_returns_true_when_a_median_trace_is_drawn():
    vm = VisualizationManager()
    fig = _base_fig(vm)

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE) is True
    assert len(_mamba_traces(fig)) == 1


def test_t1_returns_false_when_there_is_no_run():
    vm = VisualizationManager()
    fig = _base_fig(vm)

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=[]), SITE) is False
    assert _mamba_traces(fig) == []


def test_t1_rebuild_calls_the_median_after_nwrfc_and_before_the_axes_are_clipped(
        cache_dirs, monkeypatch):
    """Order matters twice: NWRFC first, and both before the y-ceiling is taken.

    The thumbnail is rendered 462x268; the figure handed to the helper must not
    have been resized/clipped yet. (T7 checks the same thing behaviourally.)
    """
    _cache_a_base(VisualizationManager())
    calls: list[str] = []
    seen: dict = {}

    def _nwrfc(fig, vm, dm, site_id):
        calls.append("nwrfc")
        return False

    def _mamba(fig, vm, dm, site_id):
        calls.append("mamba")
        seen["site_id"] = site_id
        seen["size"] = (fig.layout.width, fig.layout.height)
        return False

    monkeypatch.setattr(mc, "_add_dated_nwrfc_forecast", _nwrfc)
    monkeypatch.setattr(mc, "_add_dated_mamba_median", _mamba)

    out = _published(monkeypatch, _dm())

    assert out["status"] == "rebuilt"
    assert calls == ["nwrfc", "mamba"], calls
    assert seen["site_id"] == SITE
    assert seen["size"] != (462, 268), "the helper ran after the axes were clipped"


# ---------------------------------------------------------------------------
# T2 -- exactly one trace: the q50 line, as the drawer draws it
# ---------------------------------------------------------------------------

def test_t2_exactly_one_trace_is_added():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    n_before = len(fig.data)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    assert len(fig.data) == n_before + 1, \
        [t.name for t in list(fig.data)[n_before:]]


def test_t2_the_trace_is_the_q50_column_not_the_mean():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry(median_cfs=800.0)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    (trace,) = _mamba_traces(fig)
    assert _ys(trace) == pytest.approx(list(entry[0]["data"]["q50"]))
    assert _ys(trace) != pytest.approx(list(entry[0]["data"]["discharge_cfs"])), \
        "discharge_cfs is the mean; the thumbnail carries the median"


def test_t2_the_trace_matches_the_interactive_drawers_median_line():
    """Same y, same x, same line colour as ``_add_ensemble_overlay``'s q50."""
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry()
    reference = _reference_median(vm, entry)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    (trace,) = _mamba_traces(fig)
    assert _ys(trace) == pytest.approx(_ys(reference))
    assert [float(v) for v in trace.x] == pytest.approx([float(v) for v in reference.x])
    assert trace.line.color == reference.line.color
    assert trace.line.color, "the median must have an explicit line colour"


def test_t2_no_band_edge_or_mean_trace_remains():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    n_before = len(fig.data)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    added = list(fig.data)[n_before:]
    for trace in added:
        assert getattr(trace, "fill", None) in (None, "none"), \
            f"a filled band survived: {trace.name}"
    leftovers = [t.name for t in fig.data
                 if ENSEMBLE_MODEL_NAME in (t.name or "")
                 and any(f in (t.name or "") for f in NON_MEDIAN_FRAGMENTS)]
    assert leftovers == [], leftovers
    # Whatever it is named, every ECMWF-Mamba trace on the figure is the one
    # stamped median -- nothing unstamped slipped through.
    named = [t for t in fig.data if ENSEMBLE_MODEL_NAME in (t.name or "")]
    assert len(named) <= 1 and all(t in _mamba_traces(fig) for t in named)


def test_t2_the_trace_is_explicitly_visible():
    """A PNG has no legend to un-hide a trace with."""
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    (trace,) = _mamba_traces(fig)
    assert trace.visible is True


def test_t2_the_hydrograph_traces_are_left_untouched():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    before = _snapshot(fig)[0]

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    assert _snapshot(fig)[0][:len(before)] == before


# ---------------------------------------------------------------------------
# T3 -- the stamp and the label, together or not at all
# ---------------------------------------------------------------------------

def test_t3_the_trace_meta_holds_the_exact_forecast_stamp():
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(
        fig, vm, _dm(mamba=_mamba_entry(issue_date="2026-12-20")), SITE)

    (trace,) = _mamba_traces(fig)
    assert trace.meta[png_cache_manager.FORECAST_META_KEY] == {
        "issue_date": "2026-12-20", "source": "ECMWF-Mamba"}


def test_t3_the_label_text_is_exact_and_visible():
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(
        fig, vm, _dm(mamba=_mamba_entry(issue_date="2026-12-20")), SITE)

    labels = [a for a in _annotations(fig)
              if _label_text(a) == "ECMWF-Mamba median · 2026-12-20"]
    assert len(labels) == 1, _annotation_texts(fig)
    assert _is_visible(labels[0])


def test_t3_exactly_one_annotation_is_added():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    n_before = len(_annotations(fig))

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    assert len(_annotations(fig)) == n_before + 1, _annotation_texts(fig)


def test_t3_the_label_is_not_in_the_series_colour_but_samples_it():
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE)

    (trace,) = _mamba_traces(fig)
    (label,) = _mamba_labels(fig)
    # R3: dark ink for the words, the line's colour only in the sample.
    assert label.font.color != trace.line.color
    assert trace.line.color.lower() in label.text.lower()


def test_t3_the_stamped_figure_satisfies_the_publish_guard():
    """The label carries the same date the trace records, so ``save`` accepts it."""
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(
        fig, vm, _dm(mamba=_mamba_entry(issue_date="2026-12-20")), SITE)

    assert _mamba_traces(fig), "nothing was drawn, so the guard was not exercised"
    assert png_cache_manager.undated_forecast_traces(fig) == []


def _entry_strategy():
    """Runs that the drawer accepts and runs it refuses, mixed."""
    issue = st.one_of(
        st.none(),
        st.dates(min_value=datetime(2026, 10, 1).date(),
                 max_value=datetime(2026, 12, 26).date()).map(lambda d: d.isoformat()),
    )
    median = st.floats(min_value=-500.0, max_value=50000.0,
                       allow_nan=False, allow_infinity=False)
    dropped = st.one_of(st.none(), st.sampled_from(QUANTILE_COLS))
    empty = st.booleans()
    return st.tuples(issue, median, dropped, empty)


@settings(max_examples=40, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
@given(case=_entry_strategy())
def test_t3_property_trace_and_label_arrive_together_or_not_at_all(case):
    """For any run, good or broken: one trace + one matching label, or nothing.

    This is the invariant the publish guard leans on, stated over the whole
    input space instead of per failure mode. hypothesis derandomises nothing
    here; a failing example is replayed from its own database/seed printout.
    """
    issue, median_cfs, dropped, empty = case
    vm = VisualizationManager()
    fig = _base_fig(vm)

    frame = _mamba_frame(median_cfs)
    if dropped is not None:
        frame = frame.drop(columns=[dropped])
    if empty:
        frame = frame.iloc[0:0]
    entry = _mamba_entry(issue_date=issue or "2026-12-20", data=frame)
    if issue is None:
        entry[0]["run"] = {"issue_date": None}
        entry[0]["run_date"] = None

    n_traces, n_annotations = len(fig.data), len(_annotations(fig))
    drawn = mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    assert isinstance(drawn, bool)
    should_draw = (issue is not None and dropped is None and not empty
                   and median_cfs >= 0)
    assert drawn is should_draw
    if drawn:
        assert len(fig.data) == n_traces + 1
        assert len(_annotations(fig)) == n_annotations + 1
        (trace,) = _mamba_traces(fig)
        (label,) = _mamba_labels(fig)
        assert _label_text(label) == _expected_label(issue)
        assert trace.meta[png_cache_manager.FORECAST_META_KEY]["issue_date"] == issue
        assert _ys(trace) == pytest.approx(list(frame["q50"]))
        assert png_cache_manager.undated_forecast_traces(fig) == []
    else:
        assert len(fig.data) == n_traces
        assert len(_annotations(fig)) == n_annotations
        assert _mamba_traces(fig) == []


# ---------------------------------------------------------------------------
# T4 -- which date goes on the label
# ---------------------------------------------------------------------------

def test_t4_the_issue_date_is_the_runs_issue_date():
    """``run['issue_date']`` wins over ``run_date`` when both are present."""
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry(issue_date="2026-12-20")
    entry[0]["run_date"] = "2026-12-18"

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    (trace,) = _mamba_traces(fig)
    assert trace.meta[png_cache_manager.FORECAST_META_KEY]["issue_date"] == "2026-12-20"
    assert _annotation_texts(fig).count(_expected_label("2026-12-20")) == 1
    assert not any("2026-12-18" in t for t in _annotation_texts(fig))


def test_t4_run_date_is_the_fallback_when_the_run_block_has_no_issue_date():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry(issue_date="2026-12-20")
    entry[0]["run"] = {"issue_date": None}
    entry[0]["run_date"] = "2026-12-19"

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE) is True

    (trace,) = _mamba_traces(fig)
    assert trace.meta[png_cache_manager.FORECAST_META_KEY]["issue_date"] == "2026-12-19"
    assert _annotation_texts(fig).count(_expected_label("2026-12-19")) == 1


def test_t4_the_issue_date_is_a_local_calendar_date_and_is_never_tz_shifted():
    """The first ten characters, not a Pacific conversion.

    Product A's ``issue_date`` is already a local calendar day. 01:44 UTC on the
    15th is the 14th in Pacific time, which is what NWRFC's label would say for
    such a timestamp -- and what this label must NOT say.
    """
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry(issue_date="2026-12-15")
    entry[0]["run"] = {"issue_date": "2026-12-15T01:44:00+00:00"}
    entry[0]["run_date"] = "2026-12-15T01:44:00+00:00"

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE) is True

    (trace,) = _mamba_traces(fig)
    assert trace.meta[png_cache_manager.FORECAST_META_KEY]["issue_date"] == "2026-12-15"
    texts = _annotation_texts(fig)
    assert texts.count(_expected_label("2026-12-15")) == 1, texts
    assert not any("2026-12-14" in t for t in texts), texts


def test_t4_the_label_states_the_runs_date_not_the_clock():
    """A constant, or "today", would satisfy a test that only uses today's run."""
    vm = VisualizationManager()
    fig = _base_fig(vm)

    mc._add_dated_mamba_median(
        fig, vm, _dm(mamba=_mamba_entry(issue_date="2026-11-03")), SITE)

    texts = _annotation_texts(fig)
    assert _expected_label("2026-11-03") in texts, texts
    assert not any(_today() in t for t in texts), texts
    assert not any(_pacific_now().date().isoformat() in t for t in texts), texts


def test_t4_a_stale_run_is_still_drawn_under_its_own_old_date():
    """Same rule as NWRFC B9: an older run is honest because the image dates it."""
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _stale_mamba_entry(issue_date="2026-12-17", age_days=9)

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE) is True

    (trace,) = _mamba_traces(fig)
    assert trace.visible is True
    assert trace.meta[png_cache_manager.FORECAST_META_KEY] == {
        "issue_date": "2026-12-17", "source": "ECMWF-Mamba"}
    assert _ys(trace) == pytest.approx(list(entry[0]["data"]["q50"]))
    texts = _annotation_texts(fig)
    assert texts.count(_expected_label("2026-12-17")) == 1, texts
    assert not any(_today() in t for t in texts), texts
    assert png_cache_manager.undated_forecast_traces(fig) == []


def test_t4_a_stale_run_keeps_the_drawers_colour_and_a_matching_label():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _stale_mamba_entry(issue_date="2026-12-17")
    reference = _reference_median(vm, entry)

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    (trace,) = _mamba_traces(fig)
    (label,) = _mamba_labels(fig)
    assert trace.line.color == reference.line.color
    assert trace.line.color.lower() in label.text.lower()


# ---------------------------------------------------------------------------
# T5 -- both forecasts on one thumbnail
# ---------------------------------------------------------------------------

def test_t5_both_labels_are_on_the_image_and_visible(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())
    dm = _dm(mamba=_mamba_entry(issue_date="2026-12-20"),
             nwrfc=[_nwrfc_run(-1, 1500.0)])

    out = _published(monkeypatch, dm)

    assert out["status"] == "rebuilt"
    fig = out["figure"]
    nwrfc_labels = [a for a in _annotations(fig)
                    if _label_text(a).startswith("NWRFC · ")]
    mamba_labels = [a for a in _annotations(fig)
                    if _label_text(a) == _expected_label("2026-12-20")]
    assert len(nwrfc_labels) == 1 and len(mamba_labels) == 1, _annotation_texts(fig)
    assert _is_visible(nwrfc_labels[0]) and _is_visible(mamba_labels[0])
    assert len(_annotations(fig)) == 2, _annotation_texts(fig)


def test_t5_the_two_labels_do_not_share_a_position(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())
    dm = _dm(mamba=_mamba_entry(), nwrfc=[_nwrfc_run(0, 1500.0)])

    out = _published(monkeypatch, dm)

    fig = out["figure"]
    (nwrfc_label,) = [a for a in _annotations(fig)
                      if _label_text(a).startswith("NWRFC")]
    (mamba_label,) = _mamba_labels(fig)
    positions = [(a.x, a.y, a.xshift, a.yshift) for a in (nwrfc_label, mamba_label)]
    assert positions[0] != positions[1], f"one label is drawn over the other: {positions}"
    # Both sit above the plot area (R3), so they never cover data.
    for label in (nwrfc_label, mamba_label):
        assert label.yref == "paper" and label.xref == "paper"
        assert label.y >= 1.0


def test_t5_both_traces_are_drawn_and_both_are_dated(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())
    entry = _mamba_entry(issue_date="2026-12-20", median_cfs=800.0)
    dm = _dm(mamba=entry, nwrfc=[_nwrfc_run(-1, 1500.0)])

    out = _published(monkeypatch, dm)

    fig = out["figure"]
    assert len(_nwrfc_traces(fig)) == 1
    assert len(_mamba_traces(fig)) == 1
    assert _ys(_mamba_traces(fig)[0]) == pytest.approx(list(entry[0]["data"]["q50"]))
    assert all(t.visible is True for t in _mamba_traces(fig) + _nwrfc_traces(fig))
    assert png_cache_manager.undated_forecast_traces(fig) == []


def test_t5_the_nwrfc_label_and_trace_are_exactly_as_without_the_median(
        cache_dirs, monkeypatch):
    """Adding the median may not move, restyle or reword anything NWRFC.

    Compared against a rebuild of the same station with no Mamba run, so this
    pins "unchanged" without restating the NWRFC label's styling here.
    """
    _cache_a_base(VisualizationManager())
    nwrfc = [_nwrfc_run(-1, 1500.0)]

    alone = _published(monkeypatch, _dm(mamba=[], nwrfc=nwrfc))["figure"]
    both = _published(monkeypatch, _dm(mamba=_mamba_entry(), nwrfc=nwrfc))["figure"]

    assert _mamba_traces(both), "test needs the median on the second figure"

    def _nwrfc_label(fig):
        (label,) = [a for a in _annotations(fig)
                    if _label_text(a).startswith("NWRFC")]
        return label.to_plotly_json()

    assert _nwrfc_label(both) == _nwrfc_label(alone)

    (t_alone,) = _nwrfc_traces(alone)
    (t_both,) = _nwrfc_traces(both)
    assert t_both.name == t_alone.name == "NWRFC Forecast"
    assert t_both.meta == t_alone.meta
    assert _ys(t_both) == _ys(t_alone)
    assert t_both.line.to_plotly_json() == t_alone.line.to_plotly_json()
    assert t_both.visible is True


def test_t5_same_day_runs_still_get_one_label_each(cache_dirs, monkeypatch):
    """Two forecasts issued the same day must not share one date label.

    The publish guard only asks that each trace's date appears in *some* visible
    annotation, so an NWRFC label for today would also satisfy it for a Mamba
    trace issued today. The spec requires the median's own label regardless.
    """
    _cache_a_base(VisualizationManager())
    today_pacific = _pacific_now().date().isoformat()
    dm = _dm(mamba=_mamba_entry(issue_date=today_pacific),
             nwrfc=[_nwrfc_run(0, 1500.0)])

    out = _published(monkeypatch, dm)

    texts = _annotation_texts(out["figure"])
    assert texts.count(_expected_label(today_pacific)) == 1, texts
    assert sum(t.startswith("NWRFC · ") for t in texts) == 1, texts


# ---------------------------------------------------------------------------
# T6 -- degradation: nothing drawn, nothing left behind, thumbnail published
# ---------------------------------------------------------------------------

def _no_issue_date() -> list:
    entry = _mamba_entry()
    entry[0]["run"] = {"issue_date": None}
    entry[0]["run_date"] = None
    return entry


def _missing(column: str) -> list:
    return _mamba_entry(data=_mamba_frame().drop(columns=[column]))


def _negative(column: str) -> list:
    frame = _mamba_frame()
    frame.loc[3, column] = -1.0
    return _mamba_entry(data=frame)


REFUSED_RUNS = {
    "no_issue_date": _no_issue_date,
    "empty_run_block_and_blank_run_date": lambda: _mamba_entry(run={}, run_date=""),
    "missing_q05": lambda: _missing("q05"),
    "missing_q25": lambda: _missing("q25"),
    "missing_q50": lambda: _missing("q50"),
    "missing_q75": lambda: _missing("q75"),
    "missing_q95": lambda: _missing("q95"),
    "negative_q50": lambda: _negative("q50"),
    "negative_q05": lambda: _negative("q05"),
    "negative_q95": lambda: _negative("q95"),
    "negative_mean": lambda: _negative("discharge_cfs"),
    "empty_data": lambda: _mamba_entry(data=_mamba_frame().iloc[0:0]),
    "data_is_none": lambda: _mamba_entry(data=None),
    "no_datetime_column": lambda: _mamba_entry(
        data=_mamba_frame().drop(columns=["datetime"])),
}

NOT_A_RUN_LIST = {
    "empty_list": lambda: [],
    "none": lambda: None,
    "a_bare_dict": lambda: _mamba_entry()[0],
    "a_string": lambda: "unavailable",
    "an_int": lambda: 42,
    "an_unconfigured_mock": lambda: MagicMock(),
}


@pytest.mark.parametrize("case", sorted(REFUSED_RUNS))
def test_t6_a_run_the_drawer_refuses_leaves_nothing_behind(case):
    vm = VisualizationManager()
    fig = _base_fig(vm)
    before = _snapshot(fig)

    drawn = mc._add_dated_mamba_median(fig, vm, _dm(mamba=REFUSED_RUNS[case]()), SITE)

    assert drawn is False
    assert _snapshot(fig) == before, "a refused run left traces or annotations behind"
    assert _mamba_traces(fig) == []
    assert _mamba_labels(fig) == []


@pytest.mark.parametrize("case", sorted(NOT_A_RUN_LIST))
def test_t6_anything_other_than_a_list_of_runs_draws_nothing(case):
    vm = VisualizationManager()
    fig = _base_fig(vm)
    before = _snapshot(fig)

    drawn = mc._add_dated_mamba_median(fig, vm, _dm(mamba=NOT_A_RUN_LIST[case]()), SITE)

    assert drawn is False
    assert _snapshot(fig) == before
    assert _mamba_traces(fig) == []
    assert _mamba_labels(fig) == []


def test_t6_a_fetch_failure_draws_nothing_and_does_not_raise():
    vm = VisualizationManager()
    fig = _base_fig(vm)
    before = _snapshot(fig)
    dm = _dm()
    dm.get_ensemble_forecasts.side_effect = RuntimeError("Product A down")

    assert mc._add_dated_mamba_median(fig, vm, dm, SITE) is False
    assert _snapshot(fig) == before


def test_t6_a_fetch_failure_is_logged_not_silent(caplog):
    """Data-quality problems are logged, never swallowed (project CLAUDE.md).

    Reading chosen for an unstated detail: the spec says the function returns
    False; that the failure is *reported* follows the standing rule and the
    NWRFC helper's behaviour. Asserted loosely -- any WARNING+ from
    ``manage_cache`` naming the site -- so the wording stays the implementer's.
    """
    vm = VisualizationManager()
    fig = _base_fig(vm)
    dm = _dm()
    dm.get_ensemble_forecasts.side_effect = RuntimeError("Product A down")

    with caplog.at_level(logging.DEBUG, logger="manage_cache"):
        mc._add_dated_mamba_median(fig, vm, dm, SITE)

    assert any(r.levelno >= logging.WARNING and SITE in r.getMessage()
               for r in caplog.records if r.name == "manage_cache"), \
        [(r.name, r.levelname, r.getMessage()) for r in caplog.records]


def test_t6_a_drawer_that_raises_leaves_nothing_behind():
    """Partial failure: the drawer adds some traces and then blows up.

    "Added together or not at all" has to hold on this path too -- band edges
    orphaned on the figure would be published as an unlabelled forecast.
    """
    vm = VisualizationManager()
    fig = _base_fig(vm)
    before = _snapshot(fig)

    def _half_drawn(figure, ensemble_data, unit="cfs"):
        figure.add_trace(go.Scatter(x=[90, 91], y=[1.0, 2.0],
                                    name=f"{ENSEMBLE_MODEL_NAME} q95"))
        raise RuntimeError("drawer blew up half way")

    vm._add_ensemble_overlay = _half_drawn

    assert mc._add_dated_mamba_median(fig, vm, _dm(mamba=_mamba_entry()), SITE) is False
    assert _snapshot(fig) == before


@pytest.mark.parametrize("case", ["empty_data", "missing_q50", "negative_q50",
                                  "no_issue_date"])
def test_t6_a_refused_run_still_publishes_the_hydrograph_and_nwrfc(
        cache_dirs, monkeypatch, case):
    _cache_a_base(VisualizationManager())
    dm = _dm(mamba=REFUSED_RUNS[case](), nwrfc=[_nwrfc_run(-1, 1500.0)])

    out = _published(monkeypatch, dm)

    assert out["status"] == "rebuilt"
    fig = out["figure"]
    assert _mamba_traces(fig) == []
    assert _mamba_labels(fig) == []
    assert not any(ENSEMBLE_MODEL_NAME in (t.name or "") for t in fig.data), \
        [t.name for t in fig.data]
    assert len(_nwrfc_traces(fig)) == 1, "NWRFC must survive a refused Mamba run"
    assert [t[:7] for t in _annotation_texts(fig)] == ["NWRFC ·"]
    assert out["forecast_drawn"] is True


def test_t6_a_mamba_outage_still_publishes_the_hydrograph_and_nwrfc(
        cache_dirs, monkeypatch):
    """A forecast outage must not cost the map its thumbnails."""
    _cache_a_base(VisualizationManager())
    dm = _dm(nwrfc=[_nwrfc_run(-1, 1500.0)])
    dm.get_ensemble_forecasts.side_effect = RuntimeError("Product A down")

    out = _published(monkeypatch, dm)

    assert out["status"] == "rebuilt"
    assert _mamba_traces(out["figure"]) == []
    assert _mamba_labels(out["figure"]) == []
    assert len(_nwrfc_traces(out["figure"])) == 1
    assert out["forecast_drawn"] is True


def test_t6_both_sources_down_still_publishes_the_hydrograph(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())
    dm = _dm()
    dm.get_ensemble_forecasts.side_effect = RuntimeError("Product A down")
    dm.get_nwrfc_forecasts.side_effect = RuntimeError("DataOps down")

    out = _published(monkeypatch, dm)

    assert out["status"] == "rebuilt"
    fig = out["figure"]
    assert len(fig.data) > 0, "the hydrograph must still be there"
    assert _mamba_traces(fig) == [] and _nwrfc_traces(fig) == []
    assert _annotation_texts(fig) == []
    assert out["forecast_drawn"] is False


def test_t6_the_callers_run_is_not_modified():
    """Preserve source data: the helper reads the run, it does not rewrite it."""
    vm = VisualizationManager()
    fig = _base_fig(vm)
    entry = _mamba_entry()
    frame_before = entry[0]["data"].copy(deep=True)
    keys_before = sorted(entry[0])

    mc._add_dated_mamba_median(fig, vm, _dm(mamba=entry), SITE)

    pd.testing.assert_frame_equal(entry[0]["data"], frame_before)
    assert sorted(entry[0]) == keys_before


# ---------------------------------------------------------------------------
# T7 -- the clipped y-axis ceiling accounts for the median
# ---------------------------------------------------------------------------

def test_t7_a_median_far_above_the_hydrograph_is_inside_the_y_range(
        cache_dirs, monkeypatch):
    """Observed flow is 600 cfs; a 5000 cfs median must not be clipped off."""
    _cache_a_base(VisualizationManager())
    entry = _mamba_entry(median_cfs=5000.0)
    peak_cfs = float(entry[0]["data"]["q50"].max())

    out = _published(monkeypatch, _dm(mamba=entry))

    fig = out["figure"]
    assert len(_mamba_traces(fig)) == 1
    y_lo, y_hi = fig.layout.yaxis.range
    assert y_hi >= peak_cfs, f"y-ceiling {y_hi} clips a {peak_cfs} cfs median"
    assert y_lo <= 0.0


def test_t7_the_median_is_inside_the_clipped_x_window(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())

    out = _published(monkeypatch, _dm(mamba=_mamba_entry()))

    fig = out["figure"]
    (trace,) = _mamba_traces(fig)
    x_lo, x_hi = fig.layout.xaxis.range
    xs = [float(x) for x in trace.x]
    assert min(xs) <= x_hi and max(xs) >= x_lo, "the median is outside the window"


def test_t7_the_ceiling_follows_the_tallest_of_the_two_forecasts(
        cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())
    entry = _mamba_entry(median_cfs=7000.0)
    peak_cfs = float(entry[0]["data"]["q50"].max())
    dm = _dm(mamba=entry, nwrfc=[_nwrfc_run(0, 2000.0)])

    out = _published(monkeypatch, dm)

    assert out["figure"].layout.yaxis.range[1] >= peak_cfs


def test_t7_the_discarded_band_does_not_inflate_the_ceiling(cache_dirs, monkeypatch):
    """The other direction: the ceiling comes from what is *on* the thumbnail.

    Reading chosen for an implied requirement: T2 says no band may remain and
    T7 says the ceiling accounts for the median. A q95 edge that is removed
    from the picture but still counted would flatten the hydrograph and the
    median into the bottom of the image. q95 here is 40x the median.
    """
    _cache_a_base(VisualizationManager())
    entry = _mamba_entry(data=_mamba_frame(median_cfs=1000.0, q95_factor=40.0))
    median_peak_cfs = float(entry[0]["data"]["q50"].max())
    q95_floor_cfs = float(entry[0]["data"]["q95"].min())

    out = _published(monkeypatch, _dm(mamba=entry))

    fig = out["figure"]
    assert len(_mamba_traces(fig)) == 1
    y_hi = fig.layout.yaxis.range[1]
    assert median_peak_cfs <= y_hi < q95_floor_cfs, \
        f"y-ceiling {y_hi} was computed with the discarded q95 edge still counted"


# ---------------------------------------------------------------------------
# T8 -- the publish guard still holds, end to end
# ---------------------------------------------------------------------------

def _stamped_median_figure(issue_date: str = "2026-12-20") -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[1, 2], y=[10.0, 11.0], name="WY 2027 (Current)"))
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[10.0, 11.0], mode="lines", visible=True,
        name=f"{ENSEMBLE_MODEL_NAME} median q50",
        meta={png_cache_manager.FORECAST_META_KEY: {
            "issue_date": issue_date, "source": "ECMWF-Mamba"}},
    ))
    return fig


def test_t8_a_stamped_median_with_no_label_is_refused(cache_dirs, caplog):
    """Pre-existing guard, pinned against the new source. Passes before T1-T7."""
    fig = _stamped_median_figure("2026-12-20")

    with caplog.at_level(logging.DEBUG, logger="usgs_dashboard.data.png_cache_manager"):
        assert png_cache_manager.save(SITE, fig) is False

    assert not png_cache_manager.exists(SITE)
    messages = [r.getMessage() for r in caplog.records]
    assert any("PNG refused" in m and "2026-12-20" in m for m in messages), messages
    assert not any("PNG cache write failed" in m for m in messages), \
        "the refusal must not arrive via the generic write-failure handler"


def test_t8_a_label_carrying_a_different_date_does_not_satisfy_the_guard(cache_dirs):
    fig = _stamped_median_figure("2026-12-20")
    fig.add_annotation(text=_expected_label("2026-12-19"),
                       xref="paper", yref="paper", x=0.02, y=0.88, showarrow=False)

    assert png_cache_manager.save(SITE, fig) is False
    assert not png_cache_manager.exists(SITE)


def test_t8_an_nwrfc_label_alone_does_not_date_the_median(cache_dirs):
    """Each forecast answers for its own date."""
    fig = _stamped_median_figure("2026-12-20")
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[20.0, 21.0], name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {
            "issue_date": "2026-12-25", "source": "NWRFC"}},
    ))
    fig.add_annotation(text="NWRFC forecast issued 2026-12-25 PST",
                       xref="paper", yref="paper", x=0.02, y=0.98, showarrow=False)

    assert png_cache_manager.undated_forecast_traces(fig) == [
        f"{ENSEMBLE_MODEL_NAME} median q50"]
    assert png_cache_manager.save(SITE, fig) is False


def test_t8_the_guard_accepts_the_median_once_its_date_is_on_the_picture():
    """The other direction, so the guard is not simply rejecting the source."""
    fig = _stamped_median_figure("2026-12-20")
    fig.add_annotation(text=_expected_label("2026-12-20"),
                       xref="paper", yref="paper", x=0.02, y=0.88, showarrow=False)

    assert png_cache_manager.undated_forecast_traces(fig) == []


def test_t8_the_rebuilt_thumbnail_passes_the_guard_and_fails_it_without_its_label(
        cache_dirs, monkeypatch, caplog):
    """End to end: the figure ``_rebuild_png_one`` builds is the one guarded.

    The real ``save`` is kept aside before the spy replaces it. The NWRFC run is
    a day older than the median so its label cannot stand in for the median's.
    """
    real_save = png_cache_manager.save
    _cache_a_base(VisualizationManager())
    mamba_date = _today()
    dm = _dm(mamba=_mamba_entry(issue_date=mamba_date),
             nwrfc=[_nwrfc_run(-3, 1500.0)])

    fig = _published(monkeypatch, dm)["figure"]

    assert len(_mamba_traces(fig)) == 1
    assert png_cache_manager.undated_forecast_traces(fig) == []

    # Take the median's label off the picture: the same figure is now refused.
    fig.layout.annotations = tuple(
        a for a in _annotations(fig) if _label_text(a) != _expected_label(mamba_date))
    assert len(_annotations(fig)) == 1, "only the NWRFC label should be left"

    with caplog.at_level(logging.DEBUG, logger="usgs_dashboard.data.png_cache_manager"):
        assert real_save(SITE, fig) is False

    assert not png_cache_manager.exists(SITE), "nothing may reach the cache directory"
    assert png_cache_manager.undated_forecast_traces(fig) == [_mamba_traces(fig)[0].name]
    messages = [r.getMessage() for r in caplog.records]
    assert any("PNG refused" in m and mamba_date in m for m in messages), messages


# ---------------------------------------------------------------------------
# T9 -- what must not change
# ---------------------------------------------------------------------------

def test_t9_rebuild_still_returns_site_status_elapsed_forecast_drawn(
        cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())

    out = _published(monkeypatch, _dm(mamba=_mamba_entry(), nwrfc=[_nwrfc_run(0)]))

    result = out["result"]
    assert isinstance(result, tuple) and len(result) == 4
    site_id, status, elapsed, forecast_drawn = result
    assert site_id == SITE
    assert status == "rebuilt"
    assert isinstance(elapsed, float) and elapsed >= 0.0
    assert forecast_drawn is True


def test_t9_a_mamba_median_alone_does_not_count_as_a_forecast_drawn(
        cache_dirs, monkeypatch):
    """``forecast_drawn`` feeds the nightly "no thumbnail carries an NWRFC
    forecast" warning. A Mamba line must not mask a dead NWRFC pipeline."""
    _cache_a_base(VisualizationManager())

    out = _published(monkeypatch, _dm(mamba=_mamba_entry(), nwrfc=None))

    assert out["status"] == "rebuilt"
    assert len(_mamba_traces(out["figure"])) == 1, \
        "test needs the median drawn, otherwise False proves nothing"
    assert out["forecast_drawn"] is False


def test_t9_nwrfc_alone_still_counts_as_a_forecast_drawn(cache_dirs, monkeypatch):
    _cache_a_base(VisualizationManager())

    out = _published(monkeypatch, _dm(mamba=[], nwrfc=[_nwrfc_run(-1)]))

    assert out["forecast_drawn"] is True
    assert _mamba_traces(out["figure"]) == []


def test_t9_no_other_forecast_source_is_on_the_thumbnail(cache_dirs, monkeypatch):
    """MuTHRE, XGBoost, LSTM, EA-LSTM and Blended render on click.

    ResidCast may be drawn since 2026-12-31 (P1); none is offered here.
    """
    _cache_a_base(VisualizationManager())
    dm = _dm(mamba=_mamba_entry(), nwrfc=[_nwrfc_run(0, 1500.0)])

    out = _published(monkeypatch, dm)

    fig = out["figure"]
    names = [t.name or "" for t in fig.data]
    for fragment in FORBIDDEN_SOURCE_FRAGMENTS:
        assert not any(fragment in n for n in names), \
            f"{fragment} must not be in a thumbnail: {names}"
    for text in _annotation_texts(fig):
        assert not any(fragment in text for fragment in FORBIDDEN_SOURCE_FRAGMENTS), text
    assert dm.get_blended_forecasts.call_count == 0
    # The 9999 cfs decoy the blended accessor returns is nowhere on the image.
    # Checked on the traces drawn during the rebuild; the cached base's own
    # traces come back from JSON as binary-encoded dicts and are skipped.
    drawn_now = [t for t in fig.data
                 if getattr(t, "y", None) is not None and not isinstance(t.y, dict)]
    assert len(drawn_now) == 2, [t.name for t in drawn_now]
    assert not any(9999.0 in _ys(t) for t in drawn_now)


def test_t9_the_thumbnail_carries_exactly_one_stamped_forecast_per_source(
        cache_dirs, monkeypatch):
    """One NWRFC and one ResidCast trace out of five runs each, one Mamba median.

    Was "exactly two" until ResidCast was allowed on 2026-12-31 (P1).
    """
    _cache_a_base(VisualizationManager())
    runs = [_nwrfc_run(-n, 1000.0 + n) for n in range(5)]
    dm = _dm(mamba=_mamba_entry(), nwrfc=runs)
    dm.get_resid_cast_forecasts.return_value = [
        dict(run, model_label="ResidCast", model_key="selection/composite",
             source="resid_cast") for run in runs]

    out = _published(monkeypatch, dm)

    fig = out["figure"]
    stamped = [t for t in fig.data
               if isinstance(getattr(t, "meta", None), dict)
               and png_cache_manager.FORECAST_META_KEY in t.meta]
    sources = sorted(t.meta[png_cache_manager.FORECAST_META_KEY]["source"] for t in stamped)
    assert sources == ["ECMWF-Mamba", "NWRFC", "ResidCast"], sources
    mamba_named = [t for t in fig.data if ENSEMBLE_MODEL_NAME in (t.name or "")]
    assert len(mamba_named) <= 1, [t.name for t in mamba_named]


def test_t9_the_median_is_fetched_once_per_thumbnail(cache_dirs, monkeypatch):
    """One upstream request per station per rebuild (cache expensive calls)."""
    _cache_a_base(VisualizationManager())
    dm = _dm(mamba=_mamba_entry(), nwrfc=[_nwrfc_run(0)])

    _published(monkeypatch, dm)

    assert dm.get_ensemble_forecasts.call_count == 1


def test_t9_no_json_plot_cache_still_means_no_thumbnail_and_no_fetch(
        cache_dirs, monkeypatch):
    dm = _dm(mamba=_mamba_entry(), nwrfc=[_nwrfc_run(0)])

    out = _published(monkeypatch, dm)

    assert out["status"] == "no_json"
    assert "figure" not in out
    assert out["forecast_drawn"] is False
    assert dm.get_ensemble_forecasts.call_count == 0


def test_t9_the_interactive_figure_still_draws_the_whole_fan():
    """The thumbnail path may not change what a click shows.

    Passes before the feature exists; it is here so an implementation that
    reaches the median by editing ``_add_ensemble_overlay`` is caught.
    """
    vm = VisualizationManager()
    fig = _base_fig(vm)
    n_before = len(fig.data)
    entry = _mamba_entry(issue_date="2026-12-20")

    vm.add_forecast_layers(fig, ensemble_data=entry)

    added = [t.name or "" for t in list(fig.data)[n_before:]]
    for fragment in ("q95", "quantiles (q05–q95)", "q75", "quantiles (q25–q75)",
                     "median q50", "mean"):
        assert any(ENSEMBLE_MODEL_NAME in n and fragment in n for n in added), \
            f"the interactive fan lost its {fragment!r} trace: {added}"
    assert all("issued 2026-12-20" in n for n in added if "median" in n or "mean" in n)
    stamped = [t for t in fig.data
               if isinstance(getattr(t, "meta", None), dict)
               and png_cache_manager.FORECAST_META_KEY in t.meta]
    assert stamped == [], "the thumbnail marker must stay out of the interactive figure"
    assert not any(t.startswith("ECMWF-Mamba median") for t in _annotation_texts(fig))


def test_t9_drawing_a_thumbnail_median_does_not_change_the_interactive_drawer():
    """Same vm, thumbnail helper first, interactive draw second: still a full fan."""
    vm = VisualizationManager()
    entry = _mamba_entry(issue_date="2026-12-20")
    mc._add_dated_mamba_median(_base_fig(vm), vm, _dm(mamba=entry), SITE)

    fig = _base_fig(vm)
    n_before = len(fig.data)
    vm.add_forecast_layers(fig, ensemble_data=entry)

    added = list(fig.data)[n_before:]
    assert len([t for t in added if ENSEMBLE_MODEL_NAME in (t.name or "")]) == 6, \
        [t.name for t in added]
    assert not any(isinstance(getattr(t, "meta", None), dict)
                   and png_cache_manager.FORECAST_META_KEY in t.meta for t in added)
