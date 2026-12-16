"""ECMWF-Mamba Ensemble quantile-fan overlay tests (task B3).

Follows tests/test_viz_manager_blended.py / test_viz_manager_precip.py.

What these tests are defending, in order of how badly it would go wrong:

1. The five quantiles are a **Vincent average over 8 model checkpoints**, not an
   ensemble. Drawn as individual traces, or summarised as a spread / standard
   deviation / member count, they would be read as 5 members of a 5-member
   ensemble. They must render as a band, and the legend must never say
   "members", "spread" or "uncertainty" -- hence the *negative* assertions.
2. ``valid_date`` is a local calendar day (Pacific 07Z-07Z / Mountain 06Z-06Z,
   per basin). It must land on that calendar day's day-of-water-year, not be
   re-localised into the previous or next day.
3. Negative discharge must be impossible to render as real.
4. A forecast trace must never reach the screen without its issue date.
"""
import json
import logging
import os
import re

import pandas as pd
import plotly.graph_objects as go
import pytest

from usgs_dashboard.components.viz_manager import VisualizationManager

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "product_a_latest_cfs.json")

#: Words that would turn a Vincent-average quantile fan into "an ensemble".
FORBIDDEN_LEGEND = re.compile(r"member|spread|uncertainty", re.IGNORECASE)

_QUANTILES = ("q05", "q25", "q50", "q75", "q95")


def _frame(n: int = 14, start: str = "2026-12-15") -> pd.DataFrame:
    """An ensemble forecast frame in the shape EnsembleForecastAdapter returns."""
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
        "lead": list(range(1, n + 1)),
        "n_members": [50] * n,
    })


def _entry(**overrides):
    """One adapter run entry; freshness defaults to the live 'fresh' case."""
    entry = {
        "run_date": "2026-12-15",
        "model_label": "ECMWF-Mamba Ensemble",
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": _frame(),
        "units": "cfs",
        "basin": {"basin_key": "hysets_12092000", "window_start_utc_hour": 7},
        "run": {"issue_date": "2026-12-15", "area_km2_used": 240.347},
        "freshness": {
            "as_of": "2026-12-15T14:18:59Z",
            "age_days": 0,
            "stale": False,
            "stale_reason": None,
            "stale_threshold_days": 2,
            "expected_issue_date": "2026-12-15",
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


def _stale_entry(age_days: int = 5):
    return _entry(
        run_date="2026-12-10",
        run={"issue_date": "2026-12-10"},
        freshness={
            "as_of": "2026-12-15T14:18:59Z",
            "age_days": age_days,
            "stale": True,
            "stale_reason": "latest issue_date is 5 days behind expected",
            "stale_threshold_days": 2,
            "expected_issue_date": "2026-12-15",
            "missing_issue_dates": ["2026-12-11", "2026-12-12"],
        },
    )


def _overlay(entries, unit="cfs", fig=None):
    vm = VisualizationManager()
    return vm._add_ensemble_overlay(fig if fig is not None else go.Figure(), entries, unit)


def _product_a_traces(fig):
    return [t for t in fig.data if (t.name or "").startswith("ECMWF-Mamba Ensemble")]


# ---------------------------------------------------------------------------
# Trace structure: a band, not members
# ---------------------------------------------------------------------------

def test_overlay_adds_the_two_bands_plus_two_lines():
    """Six traces: two invisible band edges + two filled edges + q50 + mean.

    Five separate quantile traces would be exactly the misreading this guards.
    """
    fig = _overlay(_entry())
    traces = _product_a_traces(fig)
    assert len(fig.data) == 6
    assert len(traces) == 6
    fills = [t.fill for t in fig.data]
    # Exactly two bands.
    assert fills.count("tonexty") == 2


def test_only_the_band_edges_and_two_lines_appear_in_the_legend():
    """Four legend entries: q05-q95 band, q25-q75 band, median, mean."""
    fig = _overlay(_entry())
    shown = [t.name for t in fig.data if t.showlegend]
    assert len(shown) == 4, shown


def test_band_ordering_puts_q05_below_q95():
    """The filled trace of the outer band is the LOWER bound.

    fill='tonexty' fills from this trace up to the previous one, so the q05
    edge must come second. If the order flipped, the band would be drawn
    downward from q05 and the fan would be upside down.
    """
    fig = _overlay(_entry())
    outer_upper, outer_lower = fig.data[0], fig.data[1]
    assert outer_lower.fill == "tonexty"
    assert outer_upper.fill in (None, "none")
    assert all(lo < up for lo, up in zip(outer_lower.y, outer_upper.y))


def test_inner_band_is_q25_q75_and_also_lower_filled():
    fig = _overlay(_entry())
    inner_upper, inner_lower = fig.data[2], fig.data[3]
    assert inner_lower.fill == "tonexty"
    assert all(lo < up for lo, up in zip(inner_lower.y, inner_upper.y))
    # And the inner band sits inside the outer one.
    assert all(i > o for i, o in zip(inner_lower.y, fig.data[1].y))


def test_inner_band_is_more_opaque_than_the_outer_band():
    """Nested-band idiom from viz_manager.py:484-520 -- decreasing opacity outward."""
    fig = _overlay(_entry())

    def _alpha(rgba):
        return float(rgba.rsplit(",", 1)[1].rstrip(") "))

    assert _alpha(fig.data[3].fillcolor) > _alpha(fig.data[1].fillcolor)


def test_band_edges_carry_no_hover_and_no_legend_entry():
    """Matches the observed-percentile bands: pure band, hoverinfo skip."""
    fig = _overlay(_entry())
    for upper in (fig.data[0], fig.data[2]):
        assert upper.showlegend is False
        assert upper.hoverinfo == "skip"


def test_median_and_mean_are_separate_lines_with_different_values():
    """mean_cfs and the Vincent-average q50 are genuinely different series."""
    fig = _overlay(_entry())
    median = next(t for t in fig.data if "median" in (t.name or "").lower())
    mean = next(t for t in fig.data if re.search(r"\bmean\b", t.name or "", re.I))
    assert median.mode == "lines"
    assert mean.mode == "lines"
    assert list(median.y) != list(mean.y)


# ---------------------------------------------------------------------------
# Legend wording is load-bearing
# ---------------------------------------------------------------------------

def test_legend_says_quantiles():
    fig = _overlay(_entry())
    legend = " ".join(t.name for t in fig.data if t.showlegend)
    assert "quantile" in legend.lower()


def test_legend_never_says_member_spread_or_uncertainty():
    """The negative assertion. These five numbers are not an ensemble."""
    fig = _overlay(_entry())
    for trace in fig.data:
        assert not FORBIDDEN_LEGEND.search(trace.name or ""), trace.name


def test_hovertext_never_says_member_spread_or_uncertainty():
    """Hover is legend-adjacent: the same misreading, one mouse-move away."""
    fig = _overlay(_entry())
    for trace in fig.data:
        ht = trace.hovertemplate or ""
        assert not FORBIDDEN_LEGEND.search(ht), ht


def test_overlay_surfaces_quantile_basis_verbatim_rather_than_rewording_it():
    """quantile_basis exists precisely to stop a hand-written description."""
    fig = _overlay(_entry())
    meta = (fig.layout.meta or {}).get("product_a", {})
    assert meta.get("quantile_basis") == "vincent_average_over_8_checkpoints"
    assert meta.get("n_members_means") == (
        "weather ensemble member count, not a quantile member count"
    )


def test_overlay_computes_no_spread_or_member_count():
    """No derived statistic may appear anywhere in the figure metadata."""
    meta = (_overlay(_entry()).layout.meta or {}).get("product_a", {})
    for banned in ("spread", "std", "stddev", "n_quantiles", "n_members", "members"):
        assert banned not in meta, banned


# ---------------------------------------------------------------------------
# valid_date is a local calendar day
# ---------------------------------------------------------------------------

def test_valid_date_lands_on_its_own_calendar_day_of_water_year():
    """2026-12-15 is day 76 of WY2027 (Oct 31 + Nov 30 + 15).

    If the overlay localised or UTC-shifted valid_date it would land on 75 or
    77 -- a whole forecast day out, and invisible on screen.
    """
    fig = _overlay(_entry())
    assert fig.data[0].x[0] == pytest.approx(76.0)


def test_a_tz_aware_valid_date_still_lands_on_the_same_calendar_day():
    """07Z/06Z windows mean the wall-clock date is the answer, not the UTC instant."""
    df = _frame()
    df["datetime"] = pd.to_datetime(df["datetime"]).dt.tz_localize("UTC")
    fig = _overlay(_entry(data=df))
    assert fig.data[0].x[0] == pytest.approx(76.0)


def test_days_are_consecutive_whole_days():
    fig = _overlay(_entry())
    xs = list(fig.data[0].x)
    assert all(b - a == pytest.approx(1.0) for a, b in zip(xs, xs[1:]))


# ---------------------------------------------------------------------------
# Staleness (B4's rendering half)
# ---------------------------------------------------------------------------

def test_every_legend_entry_carries_the_issue_date():
    fig = _overlay(_entry())
    for trace in fig.data:
        if trace.showlegend:
            assert "issued 2026-12-15" in trace.name, trace.name


def test_stale_run_legend_says_how_many_days_old():
    fig = _overlay(_stale_entry(age_days=5))
    legend = " ".join(t.name for t in fig.data if t.showlegend)
    assert "issued 2026-12-10" in legend
    assert "5 days old" in legend


def test_fresh_run_legend_does_not_say_days_old():
    fig = _overlay(_entry())
    legend = " ".join(t.name for t in fig.data if t.showlegend)
    assert "days old" not in legend


def test_stale_run_is_muted_relative_to_a_fresh_one():
    """Muted styling: thinner lines and a fainter fan."""
    fresh = _overlay(_entry())
    stale = _overlay(_stale_entry())

    def _alpha(rgba):
        return float(rgba.rsplit(",", 1)[1].rstrip(") "))

    assert _alpha(stale.data[1].fillcolor) < _alpha(fresh.data[1].fillcolor)
    fresh_mean = next(t for t in fresh.data if re.search(r"\bmean\b", t.name or "", re.I))
    stale_mean = next(t for t in stale.data if re.search(r"\bmean\b", t.name or "", re.I))
    assert stale_mean.line.width < fresh_mean.line.width


def test_freshness_block_is_recorded_on_the_figure():
    """The badge reads this, so it cannot disagree with what was drawn."""
    meta = (_overlay(_stale_entry(age_days=5)).layout.meta or {}).get("product_a", {})
    assert meta["issue_date"] == "2026-12-10"
    assert meta["age_days"] == 5
    assert meta["stale"] is True
    assert meta["stale_reason"]
    assert meta["expected_issue_date"] == "2026-12-15"
    assert meta["missing_issue_dates"] == ["2026-12-11", "2026-12-12"]


# ---------------------------------------------------------------------------
# The structural guard: no trace without an issue date
# ---------------------------------------------------------------------------

def test_a_run_with_no_issue_date_draws_nothing():
    """ARCHITECTURE.md 6.6: a forecast with no age rendered as current.

    An undated run must not be drawable at all.
    """
    fig = _overlay(_entry(run_date="", run={}))
    assert len(fig.data) == 0


def test_no_product_a_trace_can_exist_without_its_date_in_the_legend():
    """Structural guard over every case this module exercises."""
    for entries in (_entry(), _stale_entry(), _entry(run_date="", run={})):
        fig = _overlay(entries)
        traces = _product_a_traces(fig)
        if not traces:
            continue
        issue_date = (entries[0]["run"] or {}).get("issue_date") or entries[0]["run_date"]
        legend = " ".join(t.name for t in fig.data if t.showlegend)
        annotations = " ".join(a.text or "" for a in fig.layout.annotations)
        assert issue_date and (issue_date in legend or issue_date in annotations)


# ---------------------------------------------------------------------------
# Negative discharge
# ---------------------------------------------------------------------------

def test_a_negative_quantile_drops_the_whole_run(caplog):
    """Belt-and-braces: the adapter drops these, but a view that would happily
    draw -50 cfs is how the endpoint next door went unnoticed for three months.
    """
    df = _frame()
    df.loc[3, "q05"] = -50.0
    with caplog.at_level(logging.WARNING):
        fig = _overlay(_entry(data=df))
    assert len(fig.data) == 0
    assert "negative" in caplog.text.lower()


def test_a_negative_mean_drops_the_whole_run():
    df = _frame()
    df.loc[0, "discharge_cfs"] = -1.0
    assert len(_overlay(_entry(data=df)).data) == 0


def test_a_run_with_no_negatives_is_drawn():
    """Pins that the negative guard is not rejecting everything."""
    assert len(_overlay(_entry()).data) == 6


# ---------------------------------------------------------------------------
# Empty / malformed input
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("empty", [None, []])
def test_empty_input_adds_no_trace_and_does_not_raise(empty):
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[1], y=[1], name="existing"))
    result = _overlay(empty, fig=fig)
    assert len(result.data) == 1
    assert result.data[0].name == "existing"


def test_empty_input_records_the_absent_state_on_the_figure():
    """Silence is the failure mode. 'No forecast' must be a positive fact."""
    meta = (_overlay([]).layout.meta or {}).get("product_a", {})
    assert meta.get("issue_date") is None
    assert meta.get("available") is False


def test_a_frame_missing_the_quantile_columns_draws_nothing():
    df = _frame()[["datetime", "discharge_cfs"]]
    assert len(_overlay(_entry(data=df)).data) == 0


def test_a_malformed_response_is_rejected_by_name_not_as_an_internal_error(caplog):
    """A malformed response and a crash in this code must not look the same.

    Drawing nothing is the right outcome either way, so an outcome-only test
    cannot tell the explicit quantile-column check from the generic
    ``except Exception`` further down: with the check removed,
    ``fc_data[value_cols]`` raises a KeyError that the handler swallows and the
    figure still ends up with no traces. B1 hit this exact shape -- its units
    test was being saved by the KeyError handler rather than by the units check.

    The property worth having is diagnosability. The guard names the run and
    *which* columns are absent and records ``reason='missing_quantiles'``; the
    fallback records ``reason='error'`` and logs a bare key name. The
    load-bearing assertions are therefore the recorded reason and the absence
    of the generic error log -- the ``q25`` substring alone is satisfied by the
    KeyError message too, so it does not discriminate. Do not drop the others.
    """
    df = _frame().drop(columns=["q25"])
    with caplog.at_level(logging.WARNING):
        fig = _overlay(_entry(data=df))

    assert len(fig.data) == 0
    meta = (fig.layout.meta or {}).get("product_a", {})
    assert meta.get("available") is False
    assert meta.get("reason") == "missing_quantiles"
    assert "q25" in caplog.text
    assert "Error adding Product A ensemble overlay" not in caplog.text


def test_an_empty_frame_draws_nothing():
    assert len(_overlay(_entry(data=pd.DataFrame())).data) == 0


def test_an_empty_frame_is_recorded_as_no_rows_not_as_an_internal_error(caplog):
    """Third guard of the same shape as the missing-quantile one.

    With the empty-frame check removed, `fc_df.copy()` then
    `fc_data["datetime"]` raises on a frame with no columns and the generic
    handler records reason='error'. Zero traces either way, so the recorded
    reason is again the only discriminator. Audited and pinned here rather than
    waiting for a mutation to find it.
    """
    with caplog.at_level(logging.WARNING):
        fig = _overlay(_entry(data=pd.DataFrame()))
    meta = (fig.layout.meta or {}).get("product_a", {})
    assert len(fig.data) == 0
    assert meta.get("reason") == "no_rows"
    assert "Error adding Product A ensemble overlay" not in caplog.text


def test_existing_traces_are_preserved():
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[1], y=[1], name="WY 2027 (Current)"))
    result = _overlay(_entry(), fig=fig)
    assert result.data[0].name == "WY 2027 (Current)"
    assert len(result.data) == 7


# ---------------------------------------------------------------------------
# Units: labels only here, values are converted in the data layer
# ---------------------------------------------------------------------------

def test_cms_relabels_every_hovertemplate():
    fig = _overlay(_entry(), unit="cms")
    for trace in fig.data:
        assert "cfs" not in (trace.hovertemplate or "")


def test_cms_does_not_rescale_the_values_in_the_overlay():
    """apply_unit_labels only relabels; the data layer converts (viz_manager:47)."""
    cfs = _overlay(_entry(), unit="cfs")
    cms = _overlay(_entry(), unit="cms")
    assert list(cfs.data[1].y) == list(cms.data[1].y)


def test_the_data_layer_converts_every_quantile_column_to_cms():
    """The conversion that feeds this overlay must move the whole fan.

    convert_forecast_runs() selects columns by name ('discharge'/'flow'/'cfs')
    and matches none of q05..q95, so reusing it would convert discharge_cfs and
    leave the fan in cfs on an m3/s axis -- a 35x error drawn as a plausible
    band. convert_ensemble_runs() exists for exactly that.
    """
    from usgs_dashboard.data.data_manager import USGSDataManager
    from usgs_dashboard.utils.units import CFS_PER_CMS

    runs = _entry()
    before = runs[0]["data"].copy()
    out = USGSDataManager.convert_ensemble_runs(runs, "cms")
    after = out[0]["data"]
    for col in ("discharge_cfs", *_QUANTILES):
        assert after[col].iloc[0] == pytest.approx(before[col].iloc[0] / CFS_PER_CMS), col
    # Non-flow columns are left alone.
    assert list(after["lead"]) == list(before["lead"])
    assert list(after["n_members"]) == list(before["n_members"])


def test_the_data_layer_leaves_cfs_untouched():
    from usgs_dashboard.data.data_manager import USGSDataManager
    runs = _entry()
    assert USGSDataManager.convert_ensemble_runs(runs, "cfs") is runs


def test_convert_forecast_runs_would_have_missed_the_quantiles():
    """Pins *why* convert_ensemble_runs exists, so it is not 'simplified' away."""
    from usgs_dashboard.data.data_manager import USGSDataManager
    out = USGSDataManager.convert_forecast_runs(_entry(), "cms")
    df = out[0]["data"]
    assert df["q05"].iloc[0] == pytest.approx(_frame()["q05"].iloc[0])


def test_units_py_flow_column_pattern_catches_every_quantile_column():
    """q05..q95 are two-digit; ^q\\d+$ is asserted, not assumed.

    If this regressed, a cms display would convert discharge_cfs and leave the
    whole fan in cfs -- a 35x error drawn as a plausible band.
    """
    from usgs_dashboard.utils.units import _is_flow_column
    for q in _QUANTILES:
        assert _is_flow_column(q), q
    assert _is_flow_column("discharge_cfs")
    assert not _is_flow_column("lead")
    assert not _is_flow_column("n_members")
    assert not _is_flow_column("datetime")


# ---------------------------------------------------------------------------
# Wiring into both plot builders
# ---------------------------------------------------------------------------

def test_both_plot_builders_accept_ensemble_data():
    import inspect
    vm = VisualizationManager()
    for builder in (vm.create_streamflow_plot, vm.create_fast_water_year_plot):
        assert "ensemble_data" in inspect.signature(builder).parameters, builder.__name__


def test_fast_plot_draws_the_fan():
    vm = VisualizationManager()
    stats = pd.DataFrame({
        "day_of_wy": list(range(1, 60)),
        "q10": [100.0] * 59, "q25": [200.0] * 59,
        "q75": [400.0] * 59, "q90": [500.0] * 59,
    })
    current = pd.DataFrame({
        "datetime": pd.date_range("2026-10-01", periods=59, freq="D"),
        "discharge_cfs": [300.0] * 59,
    })
    fig = vm.create_fast_water_year_plot(
        site_id="12092000", current_year_data=current, statistics=stats,
        ensemble_data=_entry(),
    )
    assert len(_product_a_traces(fig)) == 6


# ---------------------------------------------------------------------------
# Live fixture
# ---------------------------------------------------------------------------

def test_the_live_response_fixture_renders_as_a_fan():
    """Same shape the adapter builds from the real API body."""
    with open(FIXTURE) as fh:
        body = json.load(fh)
    rows = sorted(body["leads"], key=lambda r: r["lead"])
    df = pd.DataFrame({
        "datetime": pd.to_datetime([r["valid_date"] for r in rows]),
        "discharge_cfs": [r["mean_cfs"] for r in rows],
        **{q: [r[f"{q}_cfs"] for r in rows] for q in _QUANTILES},
        "lead": [r["lead"] for r in rows],
        "n_members": [r["n_members"] for r in rows],
    })
    entries = _entry(
        data=df,
        run=body["run"],
        run_date=body["run"]["issue_date"],
        freshness=body["freshness"],
        quantile_basis=body["quantile_basis"],
        n_members_means=body["n_members_means"],
    )
    fig = _overlay(entries)
    assert len(_product_a_traces(fig)) == 6
    assert all(min(t.y) > 0 for t in fig.data)
    legend = " ".join(t.name for t in fig.data if t.showlegend)
    assert "issued 2026-12-15" in legend
    assert not FORBIDDEN_LEGEND.search(legend)
