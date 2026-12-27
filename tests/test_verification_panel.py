"""Forecast-verification tab components
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4c,
requirements R8, R11, R13-R17, R24-R26 and the messages of section 7).

Written BEFORE usgs_dashboard/components/verification_panel.py exists. Every
test is expected to fail with ModuleNotFoundError until it lands. The module is
imported through the `vp` fixture so a missing module fails tests one by one
instead of aborting collection.

Inputs are built by hand: pairs frames in the section-4a shape, turned into the
section-4b `summary` / `result` dicts by tests/verification_ui_helpers.py.
Expected numbers are derived by hand in comments, never read back from the code
under test.

MAIN SCENARIO (helpers.three_model_pairs), all flows daily-mean cfs:
  12 valid dates; observed(day k) = 1400 - 10k
  nwrfc        leads 1-7   error +20*lead
  resid_cast   leads 1-8   error -10*lead
  ecmwf_mamba  leads 1-8   error  +5*lead
  matched sample = leads 1-7 x 12 dates = 84 cells
  bucket 1-3: 36 pairs / 12 dates;  bucket 4-8 (leads 4-7): 48 pairs / 12 dates
  nwrfc   1-3: bias 40, MAE 40, RMSE sqrt((400+1600+3600)/3)        = 43.205
          4-8: bias 110, MAE 110, RMSE sqrt((6400+1e4+14400+19600)/4) = 112.250
  resid   1-3: bias -20, MAE 20, RMSE 21.602;  4-8: bias -55, MAE 55, RMSE 56.125
  mamba   1-3: bias 10, MAE 10, RMSE 10.801;   4-8: bias 27.5, MAE 27.5, RMSE 28.062
  skill vs NWRFC: resid 1 - 20/40 = 0.50 and 1 - 55/110 = 0.50; mamba 0.75, 0.75
  persistence error at lead L = 10*(L+1) (observed two days before the lead-1
  valid date, observations rising 10 cfs/day): MAE 30 for leads 1-3, 65 for 4-7
  skill vs persistence: nwrfc -0.33 / -0.69, resid 0.33 / 0.15, mamba 0.67 / 0.58
  Errors do not vary by date, so every bootstrap replicate equals the point
  value: the interval is (skill to skill) whatever the seed.

`# SPEC QUESTION:` marks a place where the plan is ambiguous and the test
encodes the most defensible reading.
"""
import copy
import math
import re

import dash_bootstrap_components as dbc
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest
from dash import dcc
from hypothesis import given, settings, strategies as st

from tests import verification_ui_helpers as h
from tests.verification_ui_helpers import DISPLAY, day

NO_OBS_MESSAGE = ("Observed flows could not be loaded, so forecasts cannot be scored "
                  "right now. Please try again shortly.")
UNAVAILABLE = "{} scores are unavailable right now — the forecast service did not respond."
VERIFY_URL = "https://verify.streamflows.org"

SCORECARD_KEYS = {"model", "leads", "n", "bias_cfs", "mae_cfs", "rmse_cfs",
                  "skill_persistence", "skill_nwrfc"}
COVERAGE_KEYS = {"leads", "inside_50", "inside_90", "below_q05", "above_q95", "nominal"}
# AMENDED 4e 2026-12-27: the lead-bars id is a dict (B6), compared via h.id_key.
PANEL_IDS = ("verification-scorecard", h.id_key(h.LEAD_BARS_ID), "verification-error-grid")


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture(scope="module")
def vp():
    from usgs_dashboard.components import verification_panel as vp
    return vp


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def _main_summary(fv):
    return h.summarize(fv, h.three_model_pairs())


@pytest.fixture
def main_summary(_main_summary):
    return copy.deepcopy(_main_summary)


@pytest.fixture
def main_result(fv, main_summary):
    return h.make_result(fv, h.three_model_pairs(), summary=main_summary)


def _thin_pairs():
    """2 valid dates x leads 1-2: every lead has 2 pairs and the 1-3 bucket 4 (< 5)."""
    return {
        "nwrfc": h.make_pairs("nwrfc", (1, 2), lambda l, k: 20.0 * l, days=(2, 1)),
        "resid_cast": h.make_pairs("resid_cast", (1, 2), lambda l, k: -10.0 * l, days=(2, 1)),
    }


def _partial_pairs():
    """Leads 1-3 on 12 dates (sufficient); lead 4 on 3 dates only (3 pairs < 5)."""
    leads = lambda k: (1, 2, 3, 4) if k <= 3 else (1, 2, 3)
    return {
        "resid_cast": h.make_pairs("resid_cast", leads, lambda l, k: -10.0 * l),
        "ecmwf_mamba": h.make_pairs("ecmwf_mamba", leads, lambda l, k: 5.0 * l, quantiles=True),
    }


def _single_pairs():
    return {"resid_cast": h.three_model_pairs()["resid_cast"]}


def _clamp_pairs():
    """resid_cast, 6 dates x leads 1-3, with two cells beyond +/-100 %.

    (valid day(3), lead 2): forecast = 3 x observed  -> +200 %, error = +2 x observed
    (valid day(2), lead 1): forecast = -0.5 x observed -> -150 %, error = -1.5 x observed
    (a negative forecast is not physical; it is the only way to pass -100 %.)
    """
    def forecast(lead, k, obs):
        if (k, lead) == (3, 2):
            return 3.0 * obs
        if (k, lead) == (2, 1):
            return -0.5 * obs
        return obs - 10.0 * lead
    return {"resid_cast": h.make_pairs("resid_cast", (1, 2, 3), None, days=range(6, 0, -1),
                                       forecast=forecast)}


def _zero_observed():
    """nwrfc, 6 dates x leads 1-2; the observation on day(4) is 0 cfs."""
    observed = h.observed_series({day(4): 0.0})
    pairs = {"nwrfc": h.make_pairs("nwrfc", (1, 2), lambda l, k: 20.0 * l,
                                   days=range(6, 0, -1), observed=observed)}
    return pairs, observed


def _hollow_summary(models=("nwrfc",)):
    """An `ok` summary that names models but whose frames are all empty."""
    return {
        "models": list(models),
        "matched": {m: h.empty_pairs(m) for m in models},
        "lead_scores": {m: pd.DataFrame(columns=["n_pairs", "n_dates", "bias_cfs", "pbias_pct",
                                                 "mae_cfs", "rmse_cfs", "sufficient"])
                        for m in models},
        "bucket_scores": {m: pd.DataFrame(columns=["leads", "n_pairs", "n_dates", "bias_cfs",
                                                   "mae_cfs", "rmse_cfs", "sufficient"])
                          for m in models},
        "skill_persistence": pd.DataFrame(columns=["model", "bucket", "skill", "ci_low",
                                                   "ci_high", "n_pairs", "n_dates", "status"]),
        "skill_nwrfc": pd.DataFrame(columns=["model", "bucket", "skill", "ci_low",
                                             "ci_high", "n_pairs", "n_dates", "status"]),
        "coverage": None,
        "error_grid": {m: pd.DataFrame(columns=["issue_date", "lead", "pct_error", "error_cfs"])
                       for m in models},
        "lines": {m: pd.DataFrame(columns=["valid_date", "mean_cfs", "n_leads"]) for m in models},
        "envelopes": {m: pd.DataFrame(columns=["valid_date", "min_cfs", "max_cfs", "n_leads"])
                      for m in models},
        "n_matched_cells": 0,
    }


# ---------------------------------------------------------------------------
# small readers
# ---------------------------------------------------------------------------

def _rows_for(rows, model_key):
    return [r for r in rows if r["model"] == DISPLAY[model_key]]


def _row(rows, model_key, bucket):
    """The scorecard/coverage row of a bucket ('1-3' or '4-8').

    # SPEC QUESTION: 4c gives `leads` as e.g. "1-3" while R14 says "the leads
    # actually included are listed". For a bucket missing a lead (NWRFC has no
    # lead 8) the text could be "4-8" or "4-7". Rows are therefore located by
    # the first lead of the bucket, and the exact text is asserted only where
    # every lead of the bucket is present.
    """
    pool = rows if model_key is None else _rows_for(rows, model_key)
    hits = [r for r in pool if str(r["leads"]).strip().startswith(bucket[0])]
    assert len(hits) == 1, f"expected one {bucket} row for {model_key}, got {hits}"
    return hits[0]


def _set_skill(summary, key, model, bucket, skill, lo, hi, status):
    frame = summary[key]
    mask = (frame["model"] == model) & (frame["bucket"] == bucket)
    assert mask.sum() == 1
    frame.loc[mask, ["skill", "ci_low", "ci_high"]] = [skill, lo, hi]
    frame.loc[mask, "status"] = status


def _axis(fig, trace, which):
    ref = getattr(trace, which + "axis") or which          # "y", "y2", ...
    return fig.layout[which + "axis" + ref[1:]]


def _title(axis):
    return (axis.title.text or "") if axis.title else ""


def _bars(fig, model_key, word):
    """The bar trace of a model on the panel whose y title contains `word`."""
    hits = [t for t in fig.data
            if t.type == "bar" and t.name == DISPLAY[model_key]
            and word.lower() in _title(_axis(fig, t, "y")).lower()]
    assert len(hits) == 1, f"expected one {word} bar trace for {model_key}, got {len(hits)}"
    return hits[0]


def _drawn(trace):
    """{lead: value} for the bars that are actually drawn (finite y)."""
    out = {}
    for x, y in zip(trace.x if trace.x is not None else [], trace.y if trace.y is not None else []):
        if y is not None and not (isinstance(y, float) and math.isnan(y)):
            out[int(x)] = float(y)
    return out


def _heatmaps(fig):
    return [t for t in fig.data if t.type == "heatmap"]


def _cells(trace):
    """{(issue_date, lead): (z, [customdata floats])} for every cell of a heatmap.

    # SPEC QUESTION: 4c says y = issue date without fixing the encoding; the
    # helper accepts dates, Timestamps or ISO strings (anything pd.Timestamp
    # parses unambiguously), not preformatted labels such as "Dec 12".
    """
    z = np.array(trace.z, dtype=float)
    custom = np.array(trace.customdata, dtype=float)
    assert custom.shape[:2] == z.shape, "customdata must be per cell, aligned with z"
    out = {}
    for i, y in enumerate(trace.y):
        for j, x in enumerate(trace.x):
            key = (pd.Timestamp(str(y)).date(), int(float(x)))
            out[key] = (z[i][j], [float(v) for v in np.ravel(custom[i][j])])
    return out


def _finite_cells(trace):
    return {k for k, (z, _) in _cells(trace).items() if not math.isnan(z)}


def _expected_grid(summary, model_key):
    """{(issue_date, lead): (pct_error, error_cfs)} from the summary's error grid."""
    frame = summary["error_grid"][model_key]
    return {(pd.Timestamp(r.issue_date).date(), int(r.lead)): (r.pct_error, r.error_cfs)
            for r in frame.itertuples()}


def _heatmap_for(fig, summary, model_key):
    """The heatmap whose filled cells are exactly that model's scoreable cells.

    Heatmaps are matched to models by content, so the test does not depend on
    how the figure labels them (trace name, subplot title, ...).
    """
    want = {k for k, (pct, _) in _expected_grid(summary, model_key).items() if not math.isnan(pct)}
    hits = [t for t in _heatmaps(fig) if _finite_cells(t) == want]
    assert len(hits) == 1, f"no heatmap whose filled cells match {model_key}'s pairs"
    return hits[0]


def _has_value(values, expected, tol=0.05):
    return any(abs(v - expected) <= tol for v in values if not math.isnan(v))


def _figure_of(panel, graph_id):
    graph = h.find_by_id(panel, graph_id)
    assert isinstance(graph, dcc.Graph), f"{graph_id} must be a dcc.Graph"
    return go.Figure(graph.figure)


def _alerts(panel):
    return h.of_type(panel, dbc.Alert)


# ===========================================================================
# scorecard_rows
# ===========================================================================

class TestScorecardRows:
    def test_one_row_per_model_with_pairs_and_bucket(self, vp, main_summary):
        rows = vp.scorecard_rows(main_summary)
        assert isinstance(rows, list)
        assert len(rows) == 6                                   # 3 models x 2 buckets
        for row in rows:
            assert SCORECARD_KEYS <= set(row)
        assert {r["model"] for r in rows} == set(DISPLAY.values())
        for model in h.MODEL_ORDER:
            assert len(_rows_for(rows, model)) == 2

    def test_model_is_the_display_name_not_the_key(self, vp, main_summary):
        models = {r["model"] for r in vp.scorecard_rows(main_summary)}
        assert not models & set(h.MODEL_ORDER)

    def test_leads_text_is_the_bucket_label_when_every_lead_is_present(self, vp, main_summary):
        rows = vp.scorecard_rows(main_summary)
        for model in h.MODEL_ORDER:
            assert _row(rows, model, "1-3")["leads"] == "1-3"

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_r11_n_states_matched_pairs_and_distinct_dates(self, vp, main_summary, model):
        rows = vp.scorecard_rows(main_summary)
        assert _row(rows, model, "1-3")["n"] == "36 pairs / 12 dates"
        # matched sample: leads 4-7 only (NWRFC has no lead 8) -> 4 x 12 = 48
        assert _row(rows, model, "4-8")["n"] == "48 pairs / 12 dates"

    # SPEC QUESTION: 4c says the three metrics are "numbers" without a rounding
    # rule; a tolerance of 0.5 cfs accepts anything from raw floats to whole cfs.
    @pytest.mark.parametrize("model,bucket,bias,mae,rmse", [
        ("nwrfc", "1-3", 40.0, 40.0, 43.205),
        ("nwrfc", "4-8", 110.0, 110.0, 112.250),
        ("resid_cast", "1-3", -20.0, 20.0, 21.602),
        ("resid_cast", "4-8", -55.0, 55.0, 56.125),
        ("ecmwf_mamba", "1-3", 10.0, 10.0, 10.801),
        ("ecmwf_mamba", "4-8", 27.5, 27.5, 28.062),
    ])
    def test_r14_bucket_metrics_are_numbers_in_cfs(self, vp, main_summary, model, bucket,
                                                   bias, mae, rmse):
        row = _row(vp.scorecard_rows(main_summary), model, bucket)
        for key, expected in (("bias_cfs", bias), ("mae_cfs", mae), ("rmse_cfs", rmse)):
            assert isinstance(row[key], (int, float)) and not isinstance(row[key], bool)
            assert row[key] == pytest.approx(expected, abs=0.5)

    def test_bias_keeps_its_sign(self, vp, main_summary):
        rows = vp.scorecard_rows(main_summary)
        assert _row(rows, "resid_cast", "1-3")["bias_cfs"] < 0 < _row(rows, "nwrfc", "1-3")["bias_cfs"]

    @pytest.mark.parametrize("model,bucket,text", [
        ("resid_cast", "1-3", "0.50 (0.50 to 0.50)"),
        ("resid_cast", "4-8", "0.50 (0.50 to 0.50)"),
        ("ecmwf_mamba", "1-3", "0.75 (0.75 to 0.75)"),
        ("ecmwf_mamba", "4-8", "0.75 (0.75 to 0.75)"),
    ])
    def test_r15_skill_vs_nwrfc_is_two_decimals_then_the_interval(self, vp, main_summary,
                                                                 model, bucket, text):
        row = _row(vp.scorecard_rows(main_summary), model, bucket)
        assert h.norm(row["skill_nwrfc"]) == text

    @pytest.mark.parametrize("model,bucket,text", [
        ("nwrfc", "1-3", "-0.33 (-0.33 to -0.33)"),          # 1 - 40/30
        ("nwrfc", "4-8", "-0.69 (-0.69 to -0.69)"),          # 1 - 110/65
        ("resid_cast", "1-3", "0.33 (0.33 to 0.33)"),        # 1 - 20/30
        ("resid_cast", "4-8", "0.15 (0.15 to 0.15)"),        # 1 - 55/65
        ("ecmwf_mamba", "1-3", "0.67 (0.67 to 0.67)"),       # 1 - 10/30
        ("ecmwf_mamba", "4-8", "0.58 (0.58 to 0.58)"),       # 1 - 27.5/65
    ])
    def test_r15_skill_vs_persistence_text(self, vp, main_summary, model, bucket, text):
        row = _row(vp.scorecard_rows(main_summary), model, bucket)
        assert h.norm(row["skill_persistence"]) == text

    def test_nwrfc_row_has_a_dash_for_skill_against_itself(self, vp, main_summary):
        for row in _rows_for(vp.scorecard_rows(main_summary), "nwrfc"):
            assert row["skill_nwrfc"] == "—"

    def test_r15_interval_spanning_zero_reads_not_distinguishable_with_interval(self, vp,
                                                                              main_summary):
        _set_skill(main_summary, "skill_nwrfc", "resid_cast", "1-3",
                   -0.10, -0.42, 0.21, "not_distinguishable")
        _set_skill(main_summary, "skill_persistence", "ecmwf_mamba", "4-8",
                   0.05, -0.30, 0.44, "not_distinguishable")
        rows = vp.scorecard_rows(main_summary)
        # SPEC QUESTION: "followed by the interval" - the interval's format is
        # read as the same "(low to high)" two-decimal form the ok text uses.
        text = h.norm(_row(rows, "resid_cast", "1-3")["skill_nwrfc"])
        assert text.startswith("not distinguishable")
        assert "-0.42 to 0.21" in text
        text = h.norm(_row(rows, "ecmwf_mamba", "4-8")["skill_persistence"])
        assert text.startswith("not distinguishable")
        assert "-0.30 to 0.44" in text
        # the other bucket of the same model is untouched
        assert h.norm(_row(rows, "resid_cast", "4-8")["skill_nwrfc"]) == "0.50 (0.50 to 0.50)"

    def test_r15_insufficient_skill_reads_insufficient_data(self, vp, main_summary):
        _set_skill(main_summary, "skill_persistence", "resid_cast", "4-8",
                   float("nan"), float("nan"), float("nan"), "insufficient")
        rows = vp.scorecard_rows(main_summary)
        assert _row(rows, "resid_cast", "4-8")["skill_persistence"] == "insufficient data"
        assert h.norm(_row(rows, "resid_cast", "1-3")["skill_persistence"]) == "0.33 (0.33 to 0.33)"

    def test_r11_bucket_with_fewer_than_five_pairs_has_none_metrics(self, vp, fv):
        summary = h.summarize(fv, _thin_pairs())
        rows = vp.scorecard_rows(summary)
        for model in ("nwrfc", "resid_cast"):
            # AMENDED 4d-A2: n counts only the leads that entered the bucket (a lead
            # needs >= MIN_PAIRS pairs). Leads 1 and 2 hold 2 pairs each, so neither
            # enters and the bucket reports 0 pairs / 0 dates (was "4 pairs / 2 dates").
            row = _row(rows, model, "1-3")
            assert row["n"] == "0 pairs / 0 dates"
            assert row["bias_cfs"] is None
            assert row["mae_cfs"] is None
            assert row["rmse_cfs"] is None
            # 2 valid dates < 10 -> skill cannot be judged (R15)
            assert row["skill_persistence"] == "insufficient data"
        assert _row(rows, "resid_cast", "1-3")["skill_nwrfc"] == "insufficient data"
        assert _row(rows, "nwrfc", "1-3")["skill_nwrfc"] == "—"

    def test_insufficient_metrics_are_never_nan_or_zero(self, vp, fv):
        rows = vp.scorecard_rows(h.summarize(fv, _thin_pairs()))
        assert rows
        for row in rows:
            for key in ("bias_cfs", "mae_cfs", "rmse_cfs"):
                assert row[key] is None

    def test_single_model_has_only_its_own_rows(self, vp, fv):
        rows = vp.scorecard_rows(h.summarize(fv, _single_pairs()))
        assert len(rows) == 2
        assert {r["model"] for r in rows} == {"ResidCast"}
        assert _row(rows, "resid_cast", "1-3")["leads"] == "1-3"
        row = _row(rows, "resid_cast", "4-8")                   # own leads 4-8 x 12 dates
        assert row["leads"] == "4-8"
        assert row["n"] == "60 pairs / 12 dates"
        assert row["mae_cfs"] == pytest.approx(60.0, abs=0.5)   # mean of 40..80
        # persistence MAE over leads 4-8 = mean(50..90) = 70 -> 1 - 60/70 = 0.14
        assert h.norm(row["skill_persistence"]) == "0.14 (0.14 to 0.14)"

    def test_models_without_pairs_have_no_row(self, vp, fv):
        assert vp.scorecard_rows(h.summarize(fv, h.all_empty_pairs())) == []

    def test_never_raises_on_empty_frames(self, vp):
        rows = vp.scorecard_rows(_hollow_summary(("nwrfc", "resid_cast")))
        assert isinstance(rows, list)
        for row in rows:
            for key in ("bias_cfs", "mae_cfs", "rmse_cfs"):
                assert row[key] is None

    def test_input_summary_is_not_mutated(self, vp, main_summary):
        before = copy.deepcopy(main_summary)
        vp.scorecard_rows(main_summary)
        for key in ("skill_persistence", "skill_nwrfc"):
            pd.testing.assert_frame_equal(main_summary[key], before[key])
        for model in h.MODEL_ORDER:
            pd.testing.assert_frame_equal(main_summary["bucket_scores"][model],
                                          before["bucket_scores"][model])

    @settings(max_examples=40, deadline=None)
    @given(data=st.data())
    def test_property_ok_skill_text_is_skill_and_interval_to_two_decimals(self, vp, _main_summary,
                                                                         data):
        # hundredths, so no rounding ties and no "-0.00"
        lo = data.draw(st.integers(min_value=-300, max_value=95))
        skill = data.draw(st.integers(min_value=lo, max_value=98))
        hi = data.draw(st.integers(min_value=skill, max_value=100))
        model = data.draw(st.sampled_from(["resid_cast", "ecmwf_mamba"]))
        bucket = data.draw(st.sampled_from(["1-3", "4-8"]))
        key = data.draw(st.sampled_from(["skill_persistence", "skill_nwrfc"]))
        summary = copy.deepcopy(_main_summary)
        _set_skill(summary, key, model, bucket, skill / 100, lo / 100, hi / 100, "ok")
        row = _row(vp.scorecard_rows(summary), model, bucket)
        expected = f"{skill / 100:.2f} ({lo / 100:.2f} to {hi / 100:.2f})"
        assert h.norm(row[key]) == expected


# ===========================================================================
# lead_bars_figure
# ===========================================================================

class TestLeadBarsFigure:
    def test_returns_a_figure_with_one_bar_trace_per_model_per_panel(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary)
        assert isinstance(fig, go.Figure)
        bars = [t for t in fig.data if t.type == "bar"]
        assert len(bars) == 6
        for model in h.MODEL_ORDER:
            mine = [t for t in bars if t.name == DISPLAY[model]]
            assert len(mine) == 2
            assert len({t.yaxis or "y" for t in mine}) == 2, "one trace per panel"

    def test_mae_panel_is_stacked_above_the_bias_panel(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary)
        mae_axis = _axis(fig, _bars(fig, "nwrfc", "MAE"), "y")
        bias_axis = _axis(fig, _bars(fig, "nwrfc", "Bias"), "y")
        assert mae_axis.domain[0] >= bias_axis.domain[1], "MAE on top, bias below"

    def test_panels_share_the_lead_axis(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary)
        top, bottom = _bars(fig, "nwrfc", "MAE"), _bars(fig, "nwrfc", "Bias")
        top_ref, bottom_ref = top.xaxis or "x", bottom.xaxis or "x"
        if top_ref != bottom_ref:
            linked = {_axis(fig, top, "x").matches, _axis(fig, bottom, "x").matches}
            assert linked & {top_ref, bottom_ref}, "the two x axes must be linked (matches)"

    def test_axis_titles_carry_the_unit_cfs(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary, unit="cfs")
        assert _title(_axis(fig, _bars(fig, "nwrfc", "MAE"), "y")) == "MAE (cfs)"
        assert _title(_axis(fig, _bars(fig, "nwrfc", "Bias"), "y")) == "Bias (cfs)"

    def test_default_unit_is_cfs(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary)
        assert _title(_axis(fig, _bars(fig, "nwrfc", "MAE"), "y")) == "MAE (cfs)"

    def test_axis_titles_carry_the_unit_cms(self, vp, main_summary):
        # SPEC QUESTION: 4c only shows the cfs titles. R9 says display goes
        # "through the existing unit helpers", whose cms label is "m³/s"
        # (usgs_dashboard.utils.units.unit_label), so that is the reading here.
        fig = vp.lead_bars_figure(main_summary, unit="cms")
        assert _title(_axis(fig, _bars(fig, "nwrfc", "MAE"), "y")) == "MAE (m³/s)"
        assert _title(_axis(fig, _bars(fig, "nwrfc", "Bias"), "y")) == "Bias (m³/s)"

    def test_x_title_is_lead_days(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary)
        titles = {_title(fig.layout[k]) for k in fig.layout if k.startswith("xaxis")}
        assert "Lead (days)" in titles
        assert titles <= {"Lead (days)", ""}

    @pytest.mark.parametrize("model,per_lead", [("nwrfc", 20.0), ("resid_cast", 10.0),
                                                ("ecmwf_mamba", 5.0)])
    def test_r13_mae_bars_per_lead_in_cfs(self, vp, main_summary, model, per_lead):
        fig = vp.lead_bars_figure(main_summary, unit="cfs")
        drawn = _drawn(_bars(fig, model, "MAE"))
        assert set(drawn) == set(range(1, 8))           # matched sample: leads 1-7
        for lead, value in drawn.items():
            assert value == pytest.approx(per_lead * lead, abs=0.01)

    @pytest.mark.parametrize("model,per_lead", [("nwrfc", 20.0), ("resid_cast", -10.0),
                                                ("ecmwf_mamba", 5.0)])
    def test_r13_bias_bars_are_signed(self, vp, main_summary, model, per_lead):
        fig = vp.lead_bars_figure(main_summary, unit="cfs")
        drawn = _drawn(_bars(fig, model, "Bias"))
        assert set(drawn) == set(range(1, 8))
        for lead, value in drawn.items():
            assert value == pytest.approx(per_lead * lead, abs=0.01)

    def test_r2_r10_lead_8_is_not_drawn_when_nwrfc_lacks_it(self, vp, main_summary):
        # resid_cast and mamba have lead 8 but the matched sample does not.
        fig = vp.lead_bars_figure(main_summary)
        for model in h.MODEL_ORDER:
            assert 8 not in _drawn(_bars(fig, model, "MAE"))

    def test_values_convert_to_cms(self, vp, main_summary):
        fig = vp.lead_bars_figure(main_summary, unit="cms")
        mae = _drawn(_bars(fig, "nwrfc", "MAE"))
        bias = _drawn(_bars(fig, "resid_cast", "Bias"))
        for lead in range(1, 8):
            assert mae[lead] == pytest.approx(20.0 * lead / h.CFS_PER_CMS, rel=1e-4)
            assert bias[lead] == pytest.approx(-10.0 * lead / h.CFS_PER_CMS, rel=1e-4)

    def test_r11_insufficient_lead_is_not_drawn(self, vp, fv):
        # lead 4 has 3 pairs (< 5); leads 1-3 have 12 each.
        fig = vp.lead_bars_figure(h.summarize(fv, _partial_pairs()))
        for model in ("resid_cast", "ecmwf_mamba"):
            for word in ("MAE", "Bias"):
                assert set(_drawn(_bars(fig, model, word))) == {1, 2, 3}

    def test_r11_nothing_is_drawn_when_every_lead_is_insufficient(self, vp, fv):
        fig = vp.lead_bars_figure(h.summarize(fv, _thin_pairs()))
        assert isinstance(fig, go.Figure)
        for trace in fig.data:
            if trace.type == "bar":
                assert _drawn(trace) == {}

    def test_single_model_has_two_bar_traces(self, vp, fv):
        fig = vp.lead_bars_figure(h.summarize(fv, _single_pairs()))
        bars = [t for t in fig.data if t.type == "bar"]
        assert [t.name for t in bars] == ["ResidCast", "ResidCast"]
        assert set(_drawn(_bars(fig, "resid_cast", "MAE"))) == set(range(1, 9))

    def test_dark_mode_changes_no_data(self, vp, main_summary):
        light = vp.lead_bars_figure(main_summary, dark_mode=False)
        dark = vp.lead_bars_figure(main_summary, dark_mode=True)
        assert len(light.data) == len(dark.data)
        for a, b in zip(light.data, dark.data):
            assert a.name == b.name
            assert _drawn(a) == _drawn(b)

    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    @pytest.mark.parametrize("dark", [False, True])
    def test_never_raises_on_empty_frames(self, vp, fv, unit, dark):
        for summary in (h.summarize(fv, h.all_empty_pairs()), _hollow_summary()):
            fig = vp.lead_bars_figure(summary, unit=unit, dark_mode=dark)
            assert isinstance(fig, go.Figure)
            for trace in fig.data:
                if trace.type == "bar":
                    assert _drawn(trace) == {}


# ===========================================================================
# error_grid_figure
# ===========================================================================

class TestErrorGridFigure:
    def test_one_heatmap_per_model_with_pairs(self, vp, main_summary):
        fig = vp.error_grid_figure(main_summary)
        assert isinstance(fig, go.Figure)
        assert len(_heatmaps(fig)) == 3
        for model in h.MODEL_ORDER:
            _heatmap_for(fig, main_summary, model)          # asserts exactly one match

    def test_each_model_is_labelled_with_its_display_name(self, vp, main_summary):
        fig = vp.error_grid_figure(main_summary)
        labels = " ".join([(t.name or "") for t in fig.data]
                          + [(a.text or "") for a in fig.layout.annotations])
        for name in DISPLAY.values():
            assert name in labels

    def test_single_model_has_one_heatmap(self, vp, fv):
        summary = h.summarize(fv, _single_pairs())
        fig = vp.error_grid_figure(summary)
        assert len(_heatmaps(fig)) == 1
        _heatmap_for(fig, summary, "resid_cast")

    def test_scale_is_clamped_centred_and_diverging(self, vp, main_summary):
        for trace in _heatmaps(vp.error_grid_figure(main_summary)):
            assert trace.zmin == -100
            assert trace.zmax == 100
            assert trace.zmid == 0
            scale = trace.colorscale
            assert scale is not None and len(scale) >= 3
            assert scale[0][1] != scale[-1][1], "a diverging scale has two different ends"

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_r17_z_is_signed_percent_error_by_issue_date_and_lead(self, vp, main_summary, model):
        fig = vp.error_grid_figure(main_summary)
        cells = _cells(_heatmap_for(fig, main_summary, model))
        expected = _expected_grid(main_summary, model)
        assert expected
        for key, (pct, err_cfs) in expected.items():
            z, custom = cells[key]
            assert z == pytest.approx(pct, abs=0.01)        # |pct| < 100 here: no clamp
            assert _has_value(custom, pct), "unclamped percent must be in customdata"
            assert _has_value(custom, err_cfs), "cfs error must be in customdata"

    def test_r17_known_cell_by_hand(self, vp, main_summary):
        # NWRFC, valid day(1) (observed 1390 cfs), lead 3 -> issued day(4);
        # error +60 cfs = +4.3165 %.
        fig = vp.error_grid_figure(main_summary)
        z, custom = _cells(_heatmap_for(fig, main_summary, "nwrfc"))[(day(4), 3)]
        assert z == pytest.approx(100.0 * 60.0 / 1390.0, abs=0.01)
        assert _has_value(custom, 60.0)

    def test_r17_cells_without_a_pair_are_empty_not_zero(self, vp, main_summary):
        fig = vp.error_grid_figure(main_summary)
        for model in h.MODEL_ORDER:
            trace = _heatmap_for(fig, main_summary, model)
            cells = _cells(trace)
            n_scored = len(_expected_grid(main_summary, model))
            # no error in this scenario is exactly 0 %, so a 0 can only be a
            # missing cell that was filled in.
            assert not [k for k, (z, _) in cells.items() if z == 0]
            assert len(_finite_cells(trace)) == n_scored
            assert len(cells) > n_scored, "the issue-date x lead grid has unpaired corners"

    def test_r17_values_beyond_100_percent_are_clamped_and_kept_in_customdata(self, vp, fv):
        summary = h.summarize(fv, _clamp_pairs())
        fig = vp.error_grid_figure(summary)
        cells = _cells(_heatmap_for(fig, summary, "resid_cast"))

        # valid day(3) lead 2 -> issued day(5); observed 1370 cfs; forecast 3x
        z, custom = cells[(day(5), 2)]
        assert z == pytest.approx(100.0)
        assert _has_value(custom, 200.0), "true percent (+200) must survive in customdata"
        assert _has_value(custom, 2740.0), "cfs error (+2 x 1370) must be in customdata"

        # valid day(2) lead 1 -> issued day(3); observed 1380 cfs; forecast -0.5x
        z, custom = cells[(day(3), 1)]
        assert z == pytest.approx(-100.0)
        assert _has_value(custom, -150.0)
        assert _has_value(custom, -2070.0)

        for key, (z, _) in cells.items():
            if not math.isnan(z):
                assert -100.0 <= z <= 100.0

    def test_r17_unclamped_cells_are_unchanged_next_to_clamped_ones(self, vp, fv):
        summary = h.summarize(fv, _clamp_pairs())
        cells = _cells(_heatmap_for(vp.error_grid_figure(summary), summary, "resid_cast"))
        # valid day(1) lead 3 -> issued day(4); observed 1390; error -30 cfs
        z, custom = cells[(day(4), 3)]
        assert z == pytest.approx(-100.0 * 30.0 / 1390.0, abs=0.01)
        assert _has_value(custom, -30.0)

    def test_r17_observed_zero_is_an_empty_cell_not_zero(self, vp, fv):
        pairs, observed = _zero_observed()
        summary = h.summarize(fv, pairs, observed)
        fig = vp.error_grid_figure(summary)
        heatmaps = _heatmaps(fig)
        assert len(heatmaps) == 1
        cells = _cells(heatmaps[0])
        # valid day(4): lead 1 issued day(5), lead 2 issued day(6)
        for key in ((day(5), 1), (day(6), 2)):
            z, _ = cells[key]
            assert math.isnan(z), f"observed <= 0 at {key} must leave the cell empty"
        assert not [k for k, (z, _) in cells.items() if z == 0]
        assert len(_finite_cells(heatmaps[0])) == 10        # 12 pairs - 2 with observed 0

    def test_hover_shows_true_percent_and_cfs_error_from_customdata(self, vp, main_summary):
        for trace in _heatmaps(vp.error_grid_figure(main_summary)):
            template = trace.hovertemplate or ""
            assert len(re.findall(r"%\{customdata\[\d\]", template)) >= 2
            assert "cfs" in template
            assert "%" in re.sub(r"%\{[^}]*\}", "", template), "a literal percent sign"

    def test_axes_are_lead_and_issue_date(self, vp, main_summary):
        fig = vp.error_grid_figure(main_summary)
        trace = _heatmap_for(fig, main_summary, "resid_cast")
        assert sorted({int(float(x)) for x in trace.x}) == list(range(1, 9))
        issue_dates = {pd.Timestamp(str(y)).date() for y in trace.y}
        assert issue_dates == {k[0] for k in _expected_grid(main_summary, "resid_cast")}

    def test_dark_mode_changes_no_data(self, vp, main_summary):
        light = vp.error_grid_figure(main_summary, dark_mode=False)
        dark = vp.error_grid_figure(main_summary, dark_mode=True)
        for model in h.MODEL_ORDER:
            assert (_finite_cells(_heatmap_for(light, main_summary, model))
                    == _finite_cells(_heatmap_for(dark, main_summary, model)))

    @pytest.mark.parametrize("dark", [False, True])
    def test_never_raises_on_empty_frames(self, vp, fv, dark):
        for summary in (h.summarize(fv, h.all_empty_pairs()), _hollow_summary()):
            fig = vp.error_grid_figure(summary, dark_mode=dark)
            assert isinstance(fig, go.Figure)
            for trace in _heatmaps(fig):
                z = np.array(trace.z, dtype=float) if trace.z is not None else np.array([])
                assert not np.isfinite(z).any()


# ===========================================================================
# coverage_rows
# ===========================================================================

class TestCoverageRows:
    """Mamba's own (unmatched) pairs: leads 1-8 x 12 dates, observed = forecast - 5*lead.

    q25/q75 = forecast -/+ 12 -> inside for leads 1, 2      (5, 10 < 12)
    q05/q95 = forecast -/+ 32 -> inside for leads 1..6      (30 < 32 < 35)
    bucket 1-3: 36 pairs; inside 50 = 24, inside 90 = 36, below q05 = 0
    bucket 4-8: 60 pairs; inside 50 = 0,  inside 90 = 36, below q05 = 24/60 = 40 %
    nothing is above q95.
    """

    def test_one_row_per_bucket_with_the_documented_keys(self, vp, main_summary):
        rows = vp.coverage_rows(main_summary)
        assert isinstance(rows, list) and len(rows) == 2
        for row in rows:
            assert COVERAGE_KEYS <= set(row)
        assert [r["leads"] for r in rows] == ["1-3", "4-8"]

    def test_r16_inside_counts_read_k_of_n_pairs_over_d_dates(self, vp, main_summary):
        rows = vp.coverage_rows(main_summary)
        short, long_ = _row(rows, None, "1-3"), _row(rows, None, "4-8")
        assert short["inside_50"] == "24 of 36 pairs over 12 dates"
        assert short["inside_90"] == "36 of 36 pairs over 12 dates"
        assert long_["inside_50"] == "0 of 60 pairs over 12 dates"
        assert long_["inside_90"] == "36 of 60 pairs over 12 dates"

    def test_r16_tail_shares_are_percent_text(self, vp, main_summary):
        # SPEC QUESTION: "percent text" fixes no number of decimals; "40%",
        # "40.0%" and "40 %" are all accepted.
        rows = vp.coverage_rows(main_summary)
        short, long_ = _row(rows, None, "1-3"), _row(rows, None, "4-8")
        assert re.fullmatch(r"40(\.0+)?\s?%", long_["below_q05"])
        assert re.fullmatch(r"0(\.0+)?\s?%", long_["above_q95"])
        assert re.fullmatch(r"0(\.0+)?\s?%", short["below_q05"])
        assert re.fullmatch(r"0(\.0+)?\s?%", short["above_q95"])

    def test_r16_nominal_levels_are_stated(self, vp, main_summary):
        for row in vp.coverage_rows(main_summary):
            assert row["nominal"] == "50% / 90%"

    def test_no_coverage_gives_no_rows(self, vp, fv):
        summary = h.summarize(fv, _single_pairs())               # no Mamba pairs
        assert summary["coverage"] is None
        assert vp.coverage_rows(summary) == []

    def test_never_raises_on_empty_frames(self, vp, fv):
        assert vp.coverage_rows(h.summarize(fv, h.all_empty_pairs())) == []
        assert vp.coverage_rows(_hollow_summary()) == []
        hollow = _hollow_summary(("ecmwf_mamba",))
        hollow["coverage"] = pd.DataFrame(columns=["n_pairs", "n_dates", "k_50", "k_90",
                                                   "share_below_q05", "share_above_q95",
                                                   "enough_dates"])
        assert vp.coverage_rows(hollow) == []


# ===========================================================================
# build_verification_panel
# ===========================================================================

class TestPanelStatuses:
    def test_disabled_returns_an_empty_list(self, vp):
        assert vp.build_verification_panel({"status": "disabled"}) == []

    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    def test_r25_no_observations_is_one_friendly_alert_and_no_scores(self, vp, unit):
        panel = vp.build_verification_panel({"status": "no_observations"}, unit=unit)
        assert isinstance(panel, list)
        assert len(_alerts(panel)) == 1
        assert h.tree_text(_alerts(panel)[0]) == NO_OBS_MESSAGE
        assert h.tree_text(panel) == NO_OBS_MESSAGE, "a single message and nothing else"
        assert not h.of_type(panel, dcc.Graph)
        assert not (h.tree_ids(panel) & set(PANEL_IDS))

    def test_r24_no_model_has_pairs_is_a_plain_message_and_no_graphs(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, h.all_empty_pairs()))
        assert isinstance(panel, list)
        assert any("no forecasts are verified for this gauge" in h.tree_text(a).lower()
                   for a in _alerts(panel))
        assert not h.of_type(panel, dcc.Graph)

    def test_r24_not_applicable_models_give_the_same_plain_message(self, vp, fv):
        result = h.make_result(fv, h.all_empty_pairs(),
                               statuses={m: "not_applicable" for m in h.MODEL_ORDER})
        panel = vp.build_verification_panel(result)
        assert "no forecasts are verified for this gauge" in h.tree_text(panel).lower()
        assert not h.of_type(panel, dcc.Graph)


class TestPanelWithPairs:
    def test_returns_a_list_with_scorecard_bars_grid_and_coverage(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        assert isinstance(panel, list) and panel
        ids = h.tree_ids(panel)
        for cid in PANEL_IDS + ("verification-coverage",):
            assert cid in ids
        assert isinstance(h.find_by_id(panel, h.LEAD_BARS_ID), dcc.Graph)   # AMENDED 4e 2026-12-27

    def test_each_id_appears_once(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        # AMENDED 4e 2026-12-27: dict ids are counted too.
        all_ids = [h.id_key(c.id) for c in h.walk(panel) if getattr(c, "id", None) is not None]
        for cid in PANEL_IDS + ("verification-coverage",):
            assert all_ids.count(cid) == 1

    def test_scorecard_table_shows_the_scorecard_rows(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        text = h.tree_text(h.find_by_id(panel, "verification-scorecard"))
        for name in DISPLAY.values():
            assert name in text
        assert "36 pairs / 12 dates" in text                     # R11
        assert "48 pairs / 12 dates" in text
        assert "0.50 (0.50 to 0.50)" in text                     # resid vs NWRFC
        assert "0.75 (0.75 to 0.75)" in text                     # mamba vs NWRFC

    def test_r11_scorecard_table_reads_insufficient_data(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _thin_pairs()))
        assert "insufficient data" in h.tree_text(h.find_by_id(panel, "verification-scorecard"))

    def test_lead_bars_graph_holds_the_lead_bars_figure(self, vp, main_result):
        fig = _figure_of(vp.build_verification_panel(main_result), h.LEAD_BARS_ID)   # AMENDED 4e 2026-12-27
        assert len([t for t in fig.data if t.type == "bar"]) == 6
        assert _title(_axis(fig, _bars(fig, "nwrfc", "MAE"), "y")) == "MAE (cfs)"

    def test_unit_cms_reaches_the_lead_bars(self, vp, main_result):
        panel = vp.build_verification_panel(main_result, unit="cms", dark_mode=True)
        fig = _figure_of(panel, h.LEAD_BARS_ID)   # AMENDED 4e 2026-12-27
        assert _title(_axis(fig, _bars(fig, "nwrfc", "MAE"), "y")) == "MAE (m³/s)"
        assert _drawn(_bars(fig, "nwrfc", "MAE"))[1] == pytest.approx(20.0 / h.CFS_PER_CMS, rel=1e-4)

    def test_error_grid_graph_holds_one_heatmap_per_model(self, vp, main_result):
        fig = _figure_of(vp.build_verification_panel(main_result), "verification-error-grid")
        assert len(_heatmaps(fig)) == 3

    def test_r16_coverage_table_shows_counts_and_nominal_levels(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        text = h.tree_text(h.find_by_id(panel, "verification-coverage"))
        assert "24 of 36 pairs over 12 dates" in text
        assert "36 of 60 pairs over 12 dates" in text
        assert "50% / 90%" in text

    def test_r16_too_few_dates_caption_when_no_bucket_has_enough_dates(self, vp, main_result):
        assert not main_result["summary"]["coverage"]["enough_dates"].any()   # 12 dates < 30
        text = h.tree_text(vp.build_verification_panel(main_result)).lower()
        assert "too few dates to judge calibration" in text

    def test_r16_no_caption_when_a_bucket_has_enough_dates(self, vp, main_result):
        main_result["summary"]["coverage"]["enough_dates"] = True
        text = h.tree_text(vp.build_verification_panel(main_result)).lower()
        assert "too few dates to judge calibration" not in text

    def test_no_coverage_table_without_mamba(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _thin_pairs()))
        ids = h.tree_ids(panel)
        assert "verification-coverage" not in ids
        assert "verification-scorecard" in ids

    def test_r10_matched_sample_size_is_shown(self, vp, main_result):
        # SPEC QUESTION: 4c requires "the matched-sample size" without wording.
        # Read as: the number of matched cells (84) appears in text that also
        # uses the word "matched".
        text = h.tree_text(vp.build_verification_panel(main_result)).lower()
        assert "matched" in text
        assert re.search(r"\b84\b", text)

    def test_r26_newest_issue_date_per_model_is_shown(self, vp, main_result):
        # SPEC QUESTION: the date format is not given; ISO (YYYY-MM-DD) is
        # assumed, matching the "2026-12-18" the stage-gauge warning must show.
        newest = {m: main_result["models"][m]["newest_issue"] for m in h.MODEL_ORDER}
        assert newest == {"nwrfc": day(2), "resid_cast": day(2), "ecmwf_mamba": day(1)}
        text = h.tree_text(vp.build_verification_panel(main_result))
        assert "2026-12-22" in text          # NWRFC and ResidCast: lead 1 valid day(1)
        assert "2026-12-23" in text          # Mamba: lead 1 valid on its issue date

    def test_r26_observations_are_labelled_provisional(self, vp, main_result):
        text = h.tree_text(vp.build_verification_panel(main_result))
        assert "observations are provisional" in text.lower()

    # AMENDED 4e 2026-12-27: was ..._says_why_nse_kge_r2_are_absent_and_links_...
    # B9 removes that sentence and keeps the link. Its absence is asserted in
    # tests/test_verification_nse_scatter.py.
    def test_r17_links_to_the_verification_app(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        assert VERIFY_URL in [href.rstrip("/") for href in h.hrefs(panel)]

    def test_r13_bias_sign_convention_is_stated(self, vp, main_result):
        text = h.tree_text(vp.build_verification_panel(main_result))
        assert "positive = over-forecast" in text.lower()

    def test_r26_mamba_lead_1_note_when_mamba_has_pairs(self, vp, main_result):
        text = h.tree_text(vp.build_verification_panel(main_result))
        assert "lead 1 is issued during its valid day" in text

    def test_r26_no_mamba_lead_1_note_without_mamba_pairs(self, vp, fv):
        text = h.tree_text(vp.build_verification_panel(h.make_result(fv, _thin_pairs())))
        assert "lead 1 is issued during its valid day" not in text

    def test_three_models_do_not_say_no_comparison(self, vp, main_result):
        text = h.tree_text(vp.build_verification_panel(main_result)).lower()
        assert "no comparison is available" not in text
        assert "no forecasts are verified" not in text
        assert "unavailable right now" not in text

    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    @pytest.mark.parametrize("dark", [False, True])
    def test_renders_in_both_units_and_themes(self, vp, main_result, unit, dark):
        panel = vp.build_verification_panel(main_result, unit=unit, dark_mode=dark)
        assert set(PANEL_IDS) <= h.tree_ids(panel)


class TestPanelSingleModel:
    def test_r24_one_model_shows_its_scores_and_says_no_comparison(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _single_pairs()))
        assert "no comparison is available" in h.tree_text(panel).lower()
        assert set(PANEL_IDS) <= h.tree_ids(panel)
        scorecard = h.tree_text(h.find_by_id(panel, "verification-scorecard"))
        assert "ResidCast" in scorecard
        assert "60 pairs / 12 dates" in scorecard
        assert "NWRFC" not in scorecard
        assert DISPLAY["ecmwf_mamba"] not in scorecard

    def test_r24_one_model_still_gets_the_standing_notes(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _single_pairs()))
        text = h.tree_text(panel).lower()
        assert "observations are provisional" in text
        assert "positive = over-forecast" in text
        assert "2026-12-22" in text                              # newest ResidCast issue
        assert "verification-coverage" not in h.tree_ids(panel)

    def test_r24_single_mamba_gets_a_coverage_table(self, vp, fv):
        pairs = {"ecmwf_mamba": h.three_model_pairs()["ecmwf_mamba"]}
        panel = vp.build_verification_panel(h.make_result(fv, pairs))
        assert "verification-coverage" in h.tree_ids(panel)
        text = h.tree_text(panel)
        assert "no comparison is available" in text.lower()
        assert "lead 1 is issued during its valid day" in text


class TestPanelPartialFailure:
    def _result(self, fv, down="resid_cast"):
        pairs = h.three_model_pairs()
        del pairs[down]
        return h.make_result(fv, pairs, statuses={down: "unavailable"})

    def test_r25_names_the_model_that_did_not_load(self, vp, fv):
        panel = vp.build_verification_panel(self._result(fv))
        # Section 7 appends "Other models are shown below."; 4c's sentence is a
        # prefix of it, so either wording satisfies this assertion.
        assert UNAVAILABLE.format("ResidCast") in h.tree_text(panel)

    def test_r25_the_models_that_did_load_still_render(self, vp, fv):
        result = self._result(fv)
        panel = vp.build_verification_panel(result)
        assert set(PANEL_IDS) <= h.tree_ids(panel)
        scorecard = h.tree_text(h.find_by_id(panel, "verification-scorecard"))
        assert "NWRFC" in scorecard
        assert DISPLAY["ecmwf_mamba"] in scorecard
        assert "ResidCast" not in scorecard
        fig = _figure_of(panel, "verification-error-grid")
        assert len(_heatmaps(fig)) == 2
        bars = _figure_of(panel, h.LEAD_BARS_ID)   # AMENDED 4e 2026-12-27
        assert {t.name for t in bars.data if t.type == "bar"} == {"NWRFC", DISPLAY["ecmwf_mamba"]}

    def test_r25_two_loaded_models_are_still_a_comparison(self, vp, fv):
        text = h.tree_text(vp.build_verification_panel(self._result(fv))).lower()
        assert "no comparison is available" not in text

    @pytest.mark.parametrize("down", h.MODEL_ORDER)
    def test_r25_message_uses_the_display_name_of_whichever_model_is_down(self, vp, fv, down):
        text = h.tree_text(vp.build_verification_panel(self._result(fv, down)))
        assert UNAVAILABLE.format(DISPLAY[down]) in text
        for other in h.MODEL_ORDER:
            if other != down:
                assert UNAVAILABLE.format(DISPLAY[other]) not in text

    def test_r25_no_data_is_not_reported_as_unavailable(self, vp, fv):
        pairs = h.three_model_pairs()
        del pairs["resid_cast"]
        result = h.make_result(fv, pairs, statuses={"resid_cast": "no_data"})
        text = h.tree_text(vp.build_verification_panel(result))
        assert "unavailable right now" not in text

    def test_r25_unavailable_and_nothing_else_loaded(self, vp, fv):
        # SPEC QUESTION: 4c lists the "unavailable" sentence under the ok-with-
        # pairs bullets, but R25 ("names the one that did not") has no such
        # condition. Read as: when the only candidate model is unreachable the
        # panel shows both the plain no-forecasts message and the named outage,
        # so a service outage is not presented as "this gauge has no forecasts".
        result = h.make_result(fv, h.all_empty_pairs(),
                               statuses={"resid_cast": "unavailable",
                                         "nwrfc": "not_applicable",
                                         "ecmwf_mamba": "not_applicable"})
        panel = vp.build_verification_panel(result)
        text = h.tree_text(panel)
        assert "no forecasts are verified for this gauge" in text.lower()
        assert UNAVAILABLE.format("ResidCast") in text
        assert not h.of_type(panel, dcc.Graph)


class TestPanelStageGauge:
    def test_r8_stage_gauge_shows_a_warning_with_the_cutoff_date(self, vp, fv, main_summary):
        result = h.make_result(fv, h.three_model_pairs(), stage_gauge=True, summary=main_summary)
        panel = vp.build_verification_panel(result)
        hits = [a for a in _alerts(panel) if "2026-12-18" in h.tree_text(a)]
        assert hits, "an alert must name the 2026-12-18 cutoff"
        # SPEC QUESTION: "a warning" is read as a dbc.Alert with color="warning".
        assert all(a.color == "warning" for a in hits)

    def test_r8_no_cutoff_warning_for_an_ordinary_gauge(self, vp, main_result):
        assert main_result["stage_gauge"] is False
        assert "2026-12-18" not in h.tree_text(vp.build_verification_panel(main_result))

    def test_r8_stage_gauge_still_renders_scores(self, vp, fv, main_summary):
        result = h.make_result(fv, h.three_model_pairs(), stage_gauge=True, summary=main_summary)
        assert set(PANEL_IDS) <= h.tree_ids(vp.build_verification_panel(result))


class TestPanelNeverRaises:
    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    def test_ok_result_with_empty_summary_frames(self, vp, fv, unit):
        result = h.make_result(fv, h.all_empty_pairs())
        panel = vp.build_verification_panel(result, unit=unit)
        assert isinstance(panel, list)

    @pytest.mark.parametrize("models", [("nwrfc",), ("ecmwf_mamba",),
                                        ("nwrfc", "resid_cast", "ecmwf_mamba")])
    def test_ok_result_whose_summary_names_models_but_has_empty_frames(self, vp, fv, models):
        # The pairs are real, but every summary frame is empty.
        pairs = {m: h.three_model_pairs()[m] for m in models}
        result = h.make_result(fv, pairs, summary=_hollow_summary(models))
        panel = vp.build_verification_panel(result)
        assert isinstance(panel, list)

    def test_ok_result_with_an_empty_coverage_frame(self, vp, main_result):
        main_result["summary"]["coverage"] = main_result["summary"]["coverage"].iloc[0:0]
        assert isinstance(vp.build_verification_panel(main_result), list)

    def test_ok_result_with_all_insufficient_scores(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _thin_pairs()))
        assert isinstance(panel, list)
        assert set(PANEL_IDS) <= h.tree_ids(panel)
        fig = _figure_of(panel, h.LEAD_BARS_ID)   # AMENDED 4e 2026-12-27
        for trace in fig.data:
            if trace.type == "bar":
                assert _drawn(trace) == {}

    def test_ok_result_with_observed_zero(self, vp, fv):
        pairs, observed = _zero_observed()
        panel = vp.build_verification_panel(h.make_result(fv, pairs, observed=observed))
        assert "verification-error-grid" in h.tree_ids(panel)
