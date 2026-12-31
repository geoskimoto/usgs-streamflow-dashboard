"""NSE/KGE by lead day and the observed-vs-forecast scatter
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4e,
B1-B9).

Written BEFORE the implementation: `utils/shared_metrics.py`, the `nse`/`kge`
columns of `lead_scores`, `lead_metric_figure`, `scatter_figures`, the metric
and scale controls and their clientside callbacks do not exist yet, so most
tests here are expected to fail until they land.

Expected numbers are derived by hand in comments. Flows are daily-mean discharge
in cfs unless a name says otherwise.

MAIN SCENARIO (helpers.three_model_pairs): 12 valid dates, observed(day k) =
1400 - 10k, so mean 1335 and sum (o - mean)^2 = 100 * 143 = 14300. The error is
a constant e per lead, so at every lead
  NSE = 1 - 12 e^2 / 14300        KGE = 1 - |e| / 1335   (r = alpha = 1)
  nwrfc e = 20 * lead, resid_cast e = -10 * lead, ecmwf_mamba e = 5 * lead
Matched sample = leads 1-7 x 12 dates.

`# SPEC QUESTION:` marks a place where 4e is ambiguous and says which reading
the test encodes.
"""
import ast
import base64
import copy
import json
import math
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import dash_bootstrap_components as dbc
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest
from dash import dcc
from hypothesis import assume, given, settings, strategies as st
from plotly.io.json import to_json_plotly

import app as app_module
from tests import verification_ui_helpers as h
from tests.test_layout_ids import _get_layout, _split_output_key
from tests.verification_ui_helpers import DISPLAY, day

RESID_CAST_METRICS = Path("/home/geoskimoto/projects/resid-cast/evaluation/metrics.py")
VERIFY_URL = "https://verify.streamflows.org"

METRIC_ID = {"type": "verification-metric", "index": "lead"}
METRIC_STORE_ID = {"type": "verification-metric-figures", "index": "lead"}
SCALE_ID = {"type": "verification-scatter-scale", "index": "all"}
SCATTER_STORE_ID = {"type": "verification-scatter-figures", "index": "all"}
METRIC_VALUES = ["mae_bias", "rmse", "nse", "kge"]
LEAD_COLUMNS_BEFORE_4E = {"n_pairs", "n_dates", "bias_cfs", "pbias_pct", "mae_cfs",
                          "rmse_cfs", "sufficient"}
ERROR_PER_LEAD = {"nwrfc": 20.0, "resid_cast": -10.0, "ecmwf_mamba": 5.0}

PROPERTY = settings(max_examples=60, deadline=None, derandomize=True)


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture(scope="module")
def vp():
    from usgs_dashboard.components import verification_panel as vp
    return vp


@pytest.fixture(scope="module")
def sm():
    from usgs_dashboard.utils import shared_metrics as sm
    return sm


@pytest.fixture(scope="module")
def _main_summary(fv):
    return h.summarize(fv, h.three_model_pairs())


@pytest.fixture
def main_summary(_main_summary):
    return copy.deepcopy(_main_summary)


@pytest.fixture
def main_result(fv, main_summary):
    return h.make_result(fv, h.three_model_pairs(), summary=main_summary)


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------

def _frame(per_lead: dict, model="resid_cast") -> pd.DataFrame:
    """Pairs frame from {lead: (observed list, forecast list)}, on consecutive dates."""
    recs = []
    for lead, (obs, fc) in per_lead.items():
        assert len(obs) == len(fc)
        for i, (o, f) in enumerate(zip(obs, fc)):
            valid = day(len(obs) - i)
            recs.append({"model": model,
                         "issue_date": valid - timedelta(days=lead - h.OFFSET[model]),
                         "valid_date": valid, "lead": lead,
                         "forecast_cfs": float(f), "observed_cfs": float(o)})
    return pd.DataFrame(recs, columns=h.PAIR_COLUMNS)


OBS5 = [100.0, 200.0, 300.0, 400.0, 500.0]          # mean 300, sum of squares 100000
GOOD5 = [110.0, 190.0, 320.0, 380.0, 500.0]
BLOWN5 = [100.0, 200.0, 300.0, 400.0, 1500.0]       # perfect but for one event
# GOOD5:  SSE = 100+100+400+400 = 1000            -> NSE = 0.99
#         mean 300; sum sq 95000; cov 97000       -> r = .97/sqrt(.95), alpha = sqrt(.95), beta = 1
# BLOWN5: SSE = 1000^2                            -> NSE = 1 - 10 = -9
#         mean 500; sum sq 1.3e6; cov 3e5         -> r = 3/sqrt(13), alpha = sqrt(13), beta = 5/3
KGE_GOOD5 = 1 - math.hypot(0.97 / math.sqrt(0.95) - 1, math.sqrt(0.95) - 1)
KGE_BLOWN5 = 1 - math.sqrt((3 / math.sqrt(13) - 1) ** 2 + (math.sqrt(13) - 1) ** 2
                           + (5 / 3 - 1) ** 2)


def _partial_pairs():
    """Leads 1-3 on 12 dates; lead 4 on 3 dates only (3 pairs < MIN_PAIRS)."""
    leads = lambda k: (1, 2, 3, 4) if k <= 3 else (1, 2, 3)
    return {"resid_cast": h.make_pairs("resid_cast", leads, lambda l, k: -10.0 * l),
            "ecmwf_mamba": h.make_pairs("ecmwf_mamba", leads, lambda l, k: 5.0 * l,
                                        quantiles=True)}


def _disjoint_pairs():
    """Two models that both have pairs but share no valid date: nothing is matched."""
    return {"nwrfc": h.make_pairs("nwrfc", (1, 2), lambda l, k: 20.0, days=range(12, 6, -1)),
            "resid_cast": h.make_pairs("resid_cast", (1, 2), lambda l, k: -10.0,
                                       days=range(6, 0, -1))}


def _nonpositive_pairs():
    """Lead 1: one observed 0; lead 2: one negative forecast; 6 dates each."""
    observed = h.observed_series({day(4): 0.0})

    def forecast(lead, k, obs):
        return -5.0 if (lead, k) == (2, 2) else obs + 10.0
    return {"resid_cast": h.make_pairs("resid_cast", (1, 2), None, days=range(6, 0, -1),
                                       observed=observed, forecast=forecast)}


def _matched_only(matched: dict) -> dict:
    """The least a scatter needs: 4e says it reads `summary["matched"]` only."""
    return {"models": [m for m in h.MODEL_ORDER if m in matched], "matched": matched}


# ---------------------------------------------------------------------------
# readers
# ---------------------------------------------------------------------------

def _values(v) -> list:
    """Trace array as a list; also decodes plotly's {"dtype", "bdata"} form."""
    if v is None:
        return []
    if isinstance(v, dict) and "bdata" in v:
        return np.frombuffer(base64.b64decode(v["bdata"]), dtype=np.dtype(v["dtype"])).tolist()
    return list(v)


def _title(axis) -> str:
    return (axis.title.text or "") if axis.title else ""


def _lead_axis(fig):
    hits = [fig.layout[k] for k in fig.layout
            if k.startswith("xaxis") and _title(fig.layout[k]) == "Lead (days)"]
    assert len(hits) == 1, "exactly one x axis is titled 'Lead (days)'"
    return hits[0]


def _n_ticks(fig) -> dict:
    """{lead: tick text} for the ticks that state a sample size."""
    axis = _lead_axis(fig)
    assert axis.tickmode in (None, "array")
    values, texts = _values(axis.tickvals), _values(axis.ticktext)
    assert len(values) == len(texts)
    return {int(v): t for v, t in zip(values, texts) if "n=" in t}


def _drawn(trace) -> dict:
    return {int(x): float(y) for x, y in zip(_values(trace.x), _values(trace.y))
            if y is not None and not math.isnan(float(y))}


def _bars(fig) -> dict:
    """{model key: bar trace} for a one-panel figure."""
    bars = [t for t in fig.data if t.type == "bar"]
    out = {t.meta["model"]: t for t in bars}
    assert len(out) == len(bars), "one bar trace per model"
    return out


def _markers(fig) -> dict:
    """{lead: marker trace}, traces without points left out."""
    hits = [t for t in fig.data if t.mode == "markers" and len(_values(t.x))]
    out = {int(t.meta["lead"]): t for t in hits}
    assert len(out) == len(hits), "one marker trace per lead"
    return out


def _points(fig) -> dict:
    """{lead: sorted [(x, y)]} of the plotted points."""
    return {lead: sorted((float(x), float(y)) for x, y in zip(_values(t.x), _values(t.y)))
            for lead, t in _markers(fig).items()}


def _expected_points(frame, factor=1.0) -> dict:
    return {int(lead): sorted(zip(g["observed_cfs"] * factor, g["forecast_cfs"] * factor))
            for lead, g in frame.groupby("lead")}


def _assert_same_points(got, want):
    assert set(got) == set(want)
    for lead in want:
        assert len(got[lead]) == len(want[lead])
        assert np.allclose(got[lead], want[lead], rtol=1e-6)


def _ranges(fig):
    return tuple(fig.layout.xaxis.range), tuple(fig.layout.yaxis.range)


def _assert_axes_equal_shared_and_cover(figs: dict, log: bool):
    seen = set()
    for fig in figs.values():
        x_range, y_range = _ranges(fig)
        assert x_range == pytest.approx(y_range)
        seen.add(tuple(round(float(v), 9) for v in x_range))
        lo, hi = x_range
        assert lo < hi
        for points in _points(fig).values():
            for value in (v for p in points for v in p):
                # plotly gives the range of a log axis in powers of ten
                value = math.log10(value) if log else value
                assert lo - 1e-9 <= value <= hi + 1e-9
    assert len(seen) == 1, "the range is identical across models"


def _colour(trace) -> str:
    """Whatever decides a marker trace's colour, comparable between traces."""
    m = trace.marker
    colour = m.color
    if colour is not None and not isinstance(colour, (str, int, float)):
        colour = sorted({str(c) for c in _values(colour)})
    scale = None if m.colorscale is None else [list(c) for c in m.colorscale]
    assert colour is not None, "the lead colour must be set, not left to the template"
    return json.dumps([colour, scale, m.cmin, m.cmax, m.coloraxis])


def _of_id_type(node, id_type) -> list:
    return [c for c in h.walk(node)
            if isinstance(getattr(c, "id", None), dict) and c.id.get("type") == id_type]


def _options(control) -> list:
    return [(o["value"], o["label"]) for o in control.options]


def _card_with(panel, wanted_id):
    hits = [c for c in h.of_type(panel, dbc.Card) if h.find_by_id(c, wanted_id) is not None]
    assert len(hits) == 1, f"exactly one card holds {wanted_id}"
    return hits[0]


def _strict_json(obj):
    """Encode as Dash does; NaN/Infinity tokens (invalid JSON for a browser) fail."""
    def reject(token):
        raise AssertionError(f"{token} is not valid JSON")
    return json.loads(to_json_plotly(obj), parse_constant=reject)


def _assert_summary_unchanged(before, after):
    for key in ("matched", "lead_scores"):
        assert list(before[key]) == list(after[key])
        for model in before[key]:
            pd.testing.assert_frame_equal(before[key][model], after[key][model])
    assert before["models"] == after["models"]


# ===========================================================================
# B1 shared metric definition
# ===========================================================================

def _function_source(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    hits = [n for n in ast.parse(text).body
            if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(hits) == 1, f"{path} must define {name} once"
    return ast.get_source_segment(text, hits[0])


class TestB1SharedMetrics:
    @pytest.mark.parametrize("name", ["nse", "kge"])
    def test_b1_function_source_is_verbatim_from_resid_cast(self, name):
        try:
            theirs = _function_source(RESID_CAST_METRICS, name)
        except OSError:                      # absent, or unreadable by the deploy user
            pytest.skip("resid-cast checkout is not available")
        import usgs_dashboard.utils as utils_pkg
        ours = Path(utils_pkg.__file__).parent / "shared_metrics.py"
        assert ours.exists(), "usgs_dashboard/utils/shared_metrics.py is missing"
        assert _function_source(ours, name) == theirs

    def test_b1_is_a_copy_not_an_import_from_the_other_project(self, sm):
        for name in ("nse", "kge"):
            assert getattr(sm, name).__module__ == "usgs_dashboard.utils.shared_metrics"

    @pytest.mark.parametrize("pred,nse,kge", [
        (OBS5, 1.0, 1.0),
        (GOOD5, 0.99, KGE_GOOD5),
        (BLOWN5, -9.0, KGE_BLOWN5),
    ])
    def test_b1_hand_computed_values(self, sm, pred, nse, kge):
        assert sm.nse(OBS5, pred) == pytest.approx(nse)
        assert sm.kge(OBS5, pred) == pytest.approx(kge)

    def test_b1_argument_order_is_observed_then_predicted(self, sm):
        # Swapped: SSE 1e6 over the forecast's 1.3e6 -> 1 - 1/1.3.
        assert sm.nse(BLOWN5, OBS5) == pytest.approx(1 - 1 / 1.3)
        assert sm.nse(OBS5, BLOWN5) == pytest.approx(-9.0)

    def test_b1_constant_observations_are_undefined(self, sm):
        assert math.isnan(sm.nse([5.0] * 5, OBS5))
        assert math.isnan(sm.kge([5.0] * 5, OBS5))


# ===========================================================================
# B2 lead_scores gains nse and kge
# ===========================================================================

class TestB2LeadScores:
    def test_b2_adds_exactly_two_float_columns(self, fv):
        s = fv.lead_scores(h.three_model_pairs()["nwrfc"])
        assert set(s.columns) == LEAD_COLUMNS_BEFORE_4E | {"nse", "kge"}
        assert s["nse"].dtype == float and s["kge"].dtype == float

    def test_b2_empty_pairs_still_have_the_columns(self, fv):
        s = fv.lead_scores(h.empty_pairs("nwrfc"))
        assert len(s) == 0
        assert {"nse", "kge"} <= set(s.columns)

    def test_b2_hand_computed_per_lead_and_one_blown_event(self, fv):
        s = fv.lead_scores(_frame({1: (OBS5, GOOD5), 2: (OBS5, BLOWN5)}))
        assert s.loc[1, "nse"] == pytest.approx(0.99)
        assert s.loc[1, "kge"] == pytest.approx(KGE_GOOD5)
        assert s.loc[2, "nse"] == pytest.approx(-9.0)
        assert s.loc[2, "kge"] == pytest.approx(KGE_BLOWN5)

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_b2_main_scenario(self, fv, model):
        s = fv.lead_scores(h.three_model_pairs()[model])
        for lead in s.index:
            err = ERROR_PER_LEAD[model] * lead
            assert s.loc[lead, "nse"] == pytest.approx(1 - 12 * err ** 2 / 14300)
            assert s.loc[lead, "kge"] == pytest.approx(1 - abs(err) / 1335)

    def test_b2_constant_observations_are_nan_and_other_scores_stay(self, fv):
        s = fv.lead_scores(_frame({1: ([200.0] * 6, [210.0, 190.0] * 3),
                                   2: (OBS5, GOOD5)}))
        assert math.isnan(s.loc[1, "nse"]) and math.isnan(s.loc[1, "kge"])
        assert s.loc[1, "mae_cfs"] == pytest.approx(10.0)
        assert s.loc[1, "rmse_cfs"] == pytest.approx(10.0)
        assert bool(s.loc[1, "sufficient"])
        assert s.loc[2, "nse"] == pytest.approx(0.99), "one undefined lead leaves the others"

    def test_b2_constant_forecast_has_nse_but_no_kge(self, fv):
        # Forecasting the observed mean every day: NSE 0 by definition; the
        # correlation in KGE is undefined.
        s = fv.lead_scores(_frame({1: (OBS5, [300.0] * 5)}))
        assert s.loc[1, "nse"] == pytest.approx(0.0)
        assert math.isnan(s.loc[1, "kge"])

    def test_b2_min_pairs_threshold(self, fv):
        n = fv.MIN_PAIRS
        obs = [100.0 * (i + 1) for i in range(n)]
        s = fv.lead_scores(_frame({1: (obs, obs), 2: (obs[:-1], obs[:-1])}))
        assert s.loc[1, "nse"] == pytest.approx(1.0)
        assert s.loc[1, "kge"] == pytest.approx(1.0)
        assert math.isnan(s.loc[2, "nse"]) and math.isnan(s.loc[2, "kge"])

    def test_b2_bucket_and_skill_scores_do_not_gain_them(self, fv):
        pairs = h.three_model_pairs()
        buckets = fv.bucket_scores(pairs["nwrfc"])
        skill = fv.skill_scores(pairs, h.observed_series(), "persistence", n_boot=20, seed=0)
        for frame in (buckets, skill):
            assert len(frame)
            assert not {"nse", "kge"} & set(frame.reset_index().columns)

    def test_b2_input_pairs_are_not_mutated(self, fv):
        pairs = _frame({1: (OBS5, GOOD5)})
        before = pairs.copy(deep=True)
        assert "nse" in fv.lead_scores(pairs).columns
        pd.testing.assert_frame_equal(pairs, before)


# Constants whose floating-point mean can differ from the value itself, depending
# on n: the variance is then tiny instead of zero and the zero checks inside
# shared_metrics miss it. That file is verbatim (B1), so lead_scores must guard.
ROUNDING_CONSTANTS = [0.1, 12.3, 101.7]
ROUNDING_N = [5, 6, 7, 11, 13, 14]


@pytest.mark.parametrize("n", ROUNDING_N)
@pytest.mark.parametrize("constant", ROUNDING_CONSTANTS)
class TestB2ConstantSeriesWithARoundingMean:
    def test_b2_constant_observations_have_no_nse_or_kge(self, fv, constant, n):
        forecast = [constant + 1.0 + i for i in range(n)]       # errors 1, 2, ..., n
        s = fv.lead_scores(_frame({1: ([constant] * n, forecast)}))
        assert math.isnan(s.loc[1, "nse"])
        assert math.isnan(s.loc[1, "kge"])
        assert s.loc[1, "bias_cfs"] == pytest.approx((n + 1) / 2)
        assert s.loc[1, "mae_cfs"] == pytest.approx((n + 1) / 2)
        assert s.loc[1, "rmse_cfs"] == pytest.approx(math.sqrt((n + 1) * (2 * n + 1) / 6))

    def test_b2_constant_forecast_has_no_kge_but_keeps_nse(self, fv, constant, n):
        # Observations constant + 1..n: sum of squares n(n^2-1)/12, SSE n(n+1)(2n+1)/6.
        observed = [constant + 1.0 + i for i in range(n)]
        s = fv.lead_scores(_frame({1: (observed, [constant] * n)}))
        assert math.isnan(s.loc[1, "kge"])
        assert s.loc[1, "nse"] == pytest.approx(1 - 2 * (2 * n + 1) / (n - 1))
        assert s.loc[1, "mae_cfs"] == pytest.approx((n + 1) / 2)


def test_b2_small_but_real_variation_is_still_scored(fv):
    # Deviations -.1 -.05 0 .05 .1: sum of squares 0.025. Forecast 0.05 high on
    # every day: SSE 5 * 0.0025 = 0.0125, so NSE = 0.5; r = alpha = 1, so
    # KGE = 1 - 0.05 / 100.1.
    observed = [100.0, 100.05, 100.1, 100.15, 100.2]
    s = fv.lead_scores(_frame({1: (observed, [o + 0.05 for o in observed])}))
    assert s.loc[1, "nse"] == pytest.approx(0.5, abs=1e-6)
    assert s.loc[1, "kge"] == pytest.approx(1 - 0.05 / 100.1, abs=1e-6)


# Whole-cfs flows, so SSE is exact and a tie in RMSE is a true tie.
_flow = st.integers(min_value=0, max_value=5000)


@st.composite
def _matched_models(draw):
    """Three models over the same (valid date, lead) cells and the same observations."""
    n = draw(st.integers(min_value=5, max_value=14))
    leads = draw(st.lists(st.integers(1, 8), min_size=1, max_size=3, unique=True))
    obs = draw(st.lists(_flow, min_size=n, max_size=n))
    column = st.lists(_flow, min_size=n, max_size=n)
    return {m: _frame({lead: (obs, draw(column)) for lead in leads}, model=m)
            for m in h.MODEL_ORDER}


class TestB2Properties:
    @PROPERTY
    @given(pairs=_matched_models())
    def test_b2_property_nse_and_kge_never_exceed_one(self, fv, pairs):
        for frame in pairs.values():
            s = fv.lead_scores(frame)
            assert (s["nse"].dropna() <= 1.0).all()
            assert (s["kge"].dropna() <= 1.0 + 1e-12).all()

    @PROPERTY
    @given(pairs=_matched_models())
    def test_b2_property_nse_ranks_models_exactly_as_rmse_does(self, fv, pairs):
        # Same observations, so NSE = 1 - n RMSE^2 / const: strictly decreasing in RMSE.
        assume(pairs["nwrfc"]["observed_cfs"].nunique() > 1)
        scores = {m: fv.lead_scores(f) for m, f in fv.matched_sample(pairs).items()}
        for lead in scores["nwrfc"].index:
            for a in h.MODEL_ORDER:
                for b in h.MODEL_ORDER:
                    lower_rmse = scores[a].loc[lead, "rmse_cfs"] < scores[b].loc[lead, "rmse_cfs"]
                    higher_nse = scores[a].loc[lead, "nse"] > scores[b].loc[lead, "nse"]
                    assert lower_rmse == higher_nse


# ===========================================================================
# B3 sample size on the lead axis
# ===========================================================================

def _lead_figure(vp, kind, summary, **kw):
    if kind == "mae_bias":
        return vp.lead_bars_figure(summary, **kw)
    return vp.lead_metric_figure(summary, kind, **kw)


@pytest.mark.parametrize("kind", METRIC_VALUES)
class TestB3SampleSizeTicks:
    def test_b3_tick_reads_lead_and_n_for_matched_leads_only(self, vp, main_summary, kind):
        # Lead 8 has no matched pair (NWRFC stops at 7), so it states no n.
        fig = _lead_figure(vp, kind, main_summary)
        assert _n_ticks(fig) == {lead: f"{lead}<br>n=12" for lead in range(1, 8)}

    def test_b3_lead_with_too_few_pairs_is_still_labelled(self, vp, fv, kind):
        fig = _lead_figure(vp, kind, h.summarize(fv, _partial_pairs()))
        assert _n_ticks(fig) == {1: "1<br>n=12", 2: "2<br>n=12", 3: "3<br>n=12", 4: "4<br>n=3"}

    def test_b3_the_tick_of_an_undrawn_lead_is_within_view(self, vp, fv, kind):
        # SPEC QUESTION: 4e does not say how. "So a missing bar is explained"
        # needs lead 4 to be on screen, and an automatic range follows the bars.
        # Read as: either the axis range covers the lead or a trace lists it.
        fig = _lead_figure(vp, kind, h.summarize(fv, _partial_pairs()))
        assert 4 in _n_ticks(fig)
        axis_range = _lead_axis(fig).range
        listed = any(4 in [int(x) for x in _values(t.x)] for t in fig.data)
        assert listed or (axis_range is not None and axis_range[0] <= 4 <= axis_range[1])

    def test_b3_bar_x_values_stay_numeric_leads(self, vp, main_summary, kind):
        fig = _lead_figure(vp, kind, main_summary)
        assert _n_ticks(fig)
        for trace in fig.data:
            assert all(isinstance(x, (int, float, np.number)) for x in _values(trace.x))
            assert set(_drawn(trace)) == set(range(1, 8))


# ===========================================================================
# B4 lead_metric_figure
# ===========================================================================

def _with_nse(summary, value_by_model, column="nse"):
    """The main summary with one model-wide constant score per lead."""
    for model, value in value_by_model.items():
        summary["lead_scores"][model][column] = float(value)
    return summary


class TestB4LeadMetricFigure:
    @pytest.mark.parametrize("bad", ["mae", "mae_bias", "NSE", "r2", "", None])
    def test_b4_unknown_metric_is_a_value_error(self, vp, main_summary, bad):
        with pytest.raises(ValueError):
            vp.lead_metric_figure(main_summary, bad)

    @pytest.mark.parametrize("metric", ["rmse", "nse", "kge"])
    def test_b4_one_named_bar_trace_per_model_with_meta(self, vp, main_summary, metric):
        fig = vp.lead_metric_figure(main_summary, metric)
        assert isinstance(fig, go.Figure)
        assert [t.type for t in fig.data] == ["bar"] * 3
        assert [t.name for t in fig.data] == [DISPLAY[m] for m in h.MODEL_ORDER]
        assert [dict(t.meta) for t in fig.data] == [
            {"model": m, "metric": metric.upper()} for m in h.MODEL_ORDER]
        assert len({t.yaxis or "y" for t in fig.data}) == 1, "one panel"

    @pytest.mark.parametrize("metric,unit,title", [
        ("rmse", "cfs", "RMSE (cfs)"), ("rmse", "cms", "RMSE (m³/s)"),
        ("nse", "cfs", "NSE"), ("nse", "cms", "NSE"),
        ("kge", "cfs", "KGE"), ("kge", "cms", "KGE")])
    def test_b4_axis_titles(self, vp, main_summary, metric, unit, title):
        fig = vp.lead_metric_figure(main_summary, metric, unit=unit)
        assert _title(fig.layout.yaxis) == title
        assert _title(fig.layout.xaxis) == "Lead (days)"

    @pytest.mark.parametrize("unit,factor", [("cfs", 1.0), ("cms", 1 / h.CFS_PER_CMS)])
    def test_b4_rmse_converts_with_the_unit(self, vp, main_summary, unit, factor):
        bars = _bars(vp.lead_metric_figure(main_summary, "rmse", unit=unit))
        for model, per_lead in ERROR_PER_LEAD.items():
            assert _drawn(bars[model]) == pytest.approx(
                {lead: abs(per_lead) * lead * factor for lead in range(1, 8)})

    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    def test_b4_nse_and_kge_do_not_convert(self, vp, main_summary, unit):
        nse = _bars(vp.lead_metric_figure(main_summary, "nse", unit=unit))
        kge = _bars(vp.lead_metric_figure(main_summary, "kge", unit=unit))
        for model, per_lead in ERROR_PER_LEAD.items():
            err = {lead: per_lead * lead for lead in range(1, 8)}
            assert _drawn(nse[model]) == pytest.approx(
                {lead: 1 - 12 * e ** 2 / 14300 for lead, e in err.items()})
            assert _drawn(kge[model]) == pytest.approx(
                {lead: 1 - abs(e) / 1335 for lead, e in err.items()})

    @pytest.mark.parametrize("metric", ["rmse", "nse", "kge"])
    def test_b4_insufficient_lead_is_not_drawn(self, vp, fv, metric):
        bars = _bars(vp.lead_metric_figure(h.summarize(fv, _partial_pairs()), metric))
        assert set(bars) == {"resid_cast", "ecmwf_mamba"}
        for trace in bars.values():
            assert set(_drawn(trace)) == {1, 2, 3}

    def test_b4_undefined_nse_is_not_drawn_but_its_rmse_is(self, vp, fv):
        pairs = {"resid_cast": _frame({1: ([200.0] * 6, [210.0, 190.0] * 3),
                                       2: (OBS5, GOOD5)})}
        summary = h.summarize(fv, pairs)
        assert set(_drawn(_bars(vp.lead_metric_figure(summary, "nse"))["resid_cast"])) == {2}
        assert set(_drawn(_bars(vp.lead_metric_figure(summary, "kge"))["resid_cast"])) == {2}
        assert set(_drawn(_bars(vp.lead_metric_figure(summary, "rmse"))["resid_cast"])) == {1, 2}

    @pytest.mark.parametrize("constant", ROUNDING_CONSTANTS)
    def test_b4_constant_observations_with_a_rounding_mean_draw_no_skill_bar(self, vp, fv,
                                                                            constant):
        pairs = {"resid_cast": _frame({1: ([constant] * 7, [constant + 1.0 + i for i in range(7)]),
                                       2: (OBS5, GOOD5)})}
        summary = h.summarize(fv, pairs)
        for metric, leads in (("nse", {2}), ("kge", {2}), ("rmse", {1, 2})):
            bars = _bars(vp.lead_metric_figure(summary, metric))
            assert set(_drawn(bars["resid_cast"])) == leads
        # The undefined lead must not drag the axis down to -2 either.
        assert vp.lead_metric_figure(summary, "nse").layout.yaxis.range[0] > -2.0

    @pytest.mark.parametrize("metric", ["nse", "kge"])
    @pytest.mark.parametrize("worst,low,high", [
        (0.9, -0.1, -0.1),       # good scores: never above -0.1
        # SPEC QUESTION: "a small margin" has no size; anything up to 0.5 is accepted.
        (0.0, -0.5, -0.1),
        (-0.5, -1.0, -0.5),
        (-1.99, -2.0, -1.99),
        (-2.0, -2.0, -2.0),
        (-50.0, -2.0, -2.0),     # never below -2
    ])
    def test_b4_y_range(self, vp, main_summary, metric, worst, low, high):
        summary = _with_nse(main_summary, {"nwrfc": 0.95, "resid_cast": worst,
                                           "ecmwf_mamba": 0.95}, column=metric)
        bottom, top = vp.lead_metric_figure(summary, metric).layout.yaxis.range
        assert top == 1
        assert low - 1e-9 <= bottom <= high + 1e-9
        if worst == -0.5:
            assert bottom < worst, "a margin is left below the smallest bar"

    def test_b4_blown_lead_keeps_its_true_value_in_trace_and_hover(self, vp, fv):
        summary = h.summarize(fv, {"resid_cast": _frame({1: (OBS5, GOOD5), 2: (OBS5, BLOWN5)})})
        fig = vp.lead_metric_figure(summary, "nse")
        trace = _bars(fig)["resid_cast"]
        assert _drawn(trace) == pytest.approx({1: 0.99, 2: -9.0})
        assert fig.layout.yaxis.range[0] == pytest.approx(-2.0)
        # %{y} is the trace's own value; anything clamped would show as customdata/text.
        assert "%{y" in (trace.hovertemplate or "")

    def test_b4_rmse_axis_does_not_get_the_skill_range(self, vp, main_summary):
        axis_range = vp.lead_metric_figure(main_summary, "rmse").layout.yaxis.range
        assert axis_range is None or (axis_range[1] is None or axis_range[1] >= 140.0)

    @pytest.mark.parametrize("metric", ["rmse", "nse", "kge"])
    def test_b4_dark_mode_changes_no_data(self, vp, main_summary, metric):
        light = _bars(vp.lead_metric_figure(main_summary, metric))
        dark = _bars(vp.lead_metric_figure(main_summary, metric, dark_mode=True))
        assert {m: _drawn(t) for m, t in light.items()} == {m: _drawn(t) for m, t in dark.items()}

    @pytest.mark.parametrize("metric", ["rmse", "nse", "kge"])
    @pytest.mark.parametrize("pairs", [h.all_empty_pairs, _disjoint_pairs])
    def test_b4_nothing_matched_draws_nothing_and_does_not_raise(self, vp, fv, metric, pairs):
        fig = vp.lead_metric_figure(h.summarize(fv, pairs()), metric)
        assert all(_drawn(t) == {} for t in fig.data)
        _strict_json(fig)

    @pytest.mark.parametrize("metric", ["rmse", "nse", "kge"])
    def test_b4_summary_is_not_mutated(self, vp, main_summary, metric):
        before = copy.deepcopy(main_summary)
        vp.lead_metric_figure(main_summary, metric, unit="cms", dark_mode=True)
        _assert_summary_unchanged(before, main_summary)

    @PROPERTY
    @given(values=st.lists(st.floats(min_value=-1e4, max_value=1.0), min_size=3, max_size=3))
    def test_b4_property_y_range_bounds(self, vp, _main_summary, values):
        summary = _with_nse(copy.deepcopy(_main_summary), dict(zip(h.MODEL_ORDER, values)))
        fig = vp.lead_metric_figure(summary, "nse")
        bottom, top = fig.layout.yaxis.range
        assert top == 1
        assert -2.0 <= bottom <= -0.1
        assert bottom <= max(min(values), -2.0), "only bars below -2 are cut"
        for model, value in zip(h.MODEL_ORDER, values):
            assert set(_drawn(_bars(fig)[model]).values()) == {value}


# ===========================================================================
# B5 scatter_figures
# ===========================================================================

def _hover_text(trace, i) -> str:
    """The hover text of point i, with d3 number/date formats ignored."""
    template = trace.hovertemplate
    if template is None:
        text = trace.hovertext if trace.hovertext is not None else trace.text
        return text if isinstance(text, str) else str(_values(text)[i])
    custom = trace.customdata

    def fill(match):
        name = re.split(r"[:|]", match.group(1))[0]
        if name in ("x", "y"):
            return str(_values(getattr(trace, name))[i])
        if name in ("text", "hovertext"):
            return str(_values(getattr(trace, name))[i])
        if name in ("fullData.name", "data.name"):
            return trace.name
        hit = re.fullmatch(r"customdata(?:\[(\d+)\])?", name)
        if hit:
            row = custom[i]
            return str(row if hit.group(1) is None else row[int(hit.group(1))])
        hit = re.fullmatch(r"(?:fullData\.)?meta(?:\.|\[)'?(\w+)'?\]?", name)
        if hit:
            return str(trace.meta[hit.group(1)])
        return match.group(0)
    return re.sub(r"%\{([^}]+)\}", fill, template)


def _date_forms(d) -> list:
    return [d.isoformat(), f"{d:%b} {d.day}", f"{d.day} {d:%b}", f"{d:%b %d}"]


class TestB5ScatterFigures:
    def test_b5_one_figure_per_model_in_model_order_titled_by_display_name(self, vp, main_summary):
        figs = vp.scatter_figures(main_summary)
        assert list(figs) == list(h.MODEL_ORDER)
        for model, fig in figs.items():
            assert isinstance(fig, go.Figure)
            assert fig.layout.title.text == DISPLAY[model]

    def test_b5_order_comes_from_the_models_not_the_matched_dict(self, vp, main_summary):
        main_summary["matched"] = dict(reversed(list(main_summary["matched"].items())))
        assert list(vp.scatter_figures(main_summary)) == list(h.MODEL_ORDER)

    def test_b5_points_are_the_matched_pairs_observed_on_x(self, vp, main_summary):
        # resid_cast and mamba do have lead 8, but it is not matched.
        figs = vp.scatter_figures(main_summary)
        for model, fig in figs.items():
            assert set(_points(fig)) == set(range(1, 8))
            _assert_same_points(_points(fig), _expected_points(main_summary["matched"][model]))
        # By hand: nwrfc lead 1 on day(1): observed 1390, forecast 1410.
        assert (1390.0, 1410.0) in _points(figs["nwrfc"])[1]

    def test_b5_reads_nothing_but_the_matched_pairs(self, vp, main_summary):
        figs = vp.scatter_figures(_matched_only(main_summary["matched"]))
        for model, fig in figs.items():
            _assert_same_points(_points(fig), _expected_points(main_summary["matched"][model]))

    def test_b5_lead_with_too_few_pairs_to_score_is_still_plotted(self, vp, fv):
        # The scatter shows pairs, not scores; MIN_PAIRS does not apply.
        figs = vp.scatter_figures(h.summarize(fv, _partial_pairs()))
        assert list(figs) == ["resid_cast", "ecmwf_mamba"]
        assert all(len(_points(f)[4]) == 3 for f in figs.values())

    def test_b5_marker_traces_are_named_by_lead_with_meta(self, vp, main_summary):
        for model, fig in vp.scatter_figures(main_summary).items():
            markers = _markers(fig)
            assert list(markers) == list(range(1, 8)), "leads in order"
            for lead, trace in markers.items():
                assert trace.name == f"Lead {lead}"
                assert dict(trace.meta) == {"model": model, "lead": lead}

    @pytest.mark.parametrize("log", [False, True])
    def test_b5_one_dashed_one_to_one_line_and_no_other_trace(self, vp, main_summary, log):
        for fig in vp.scatter_figures(main_summary, log=log).values():
            lines = [t for t in fig.data if t.mode == "lines"]
            assert [t.name for t in lines] == ["1:1"]
            assert lines[0].line.dash not in (None, "solid")
            x, y = _values(lines[0].x), _values(lines[0].y)
            assert len(x) >= 2 and x == pytest.approx(y) and x[0] != x[-1]
            assert len(fig.data) == len(_markers(fig)) + 1
            if log:
                assert min(x) > 0

    @pytest.mark.parametrize("log", [False, True])
    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    def test_b5_ranges_are_equal_shared_and_hold_every_point(self, vp, main_summary, log, unit):
        figs = vp.scatter_figures(main_summary, unit=unit, log=log)
        assert len(figs) == 3
        _assert_axes_equal_shared_and_cover(figs, log)

    def test_b5_range_follows_the_worst_model_and_a_blown_forecast(self, vp, fv):
        obs = {1: (OBS5, OBS5)}
        summary = h.summarize(fv, {"nwrfc": _frame(obs, "nwrfc"),
                                   "resid_cast": _frame({1: (OBS5, BLOWN5)})})
        figs = vp.scatter_figures(summary)
        _assert_axes_equal_shared_and_cover(figs, log=False)
        assert _ranges(figs["nwrfc"])[0][1] >= 1500.0

    @pytest.mark.parametrize("log", [False, True])
    def test_b5_identical_values_still_give_a_usable_range(self, vp, fv, log):
        summary = h.summarize(fv, {"resid_cast": _frame({1: ([200.0] * 5, [200.0] * 5)})})
        _assert_axes_equal_shared_and_cover(vp.scatter_figures(summary, log=log), log)

    @pytest.mark.parametrize("unit,label,factor", [("cfs", "cfs", 1.0),
                                                   ("cms", "m³/s", 1 / h.CFS_PER_CMS)])
    def test_b5_unit_converts_points_and_titles(self, vp, main_summary, unit, label, factor):
        for model, fig in vp.scatter_figures(main_summary, unit=unit).items():
            assert _title(fig.layout.xaxis) == f"Observed ({label})"
            assert _title(fig.layout.yaxis) == f"Forecast ({label})"
            _assert_same_points(_points(fig),
                                _expected_points(main_summary["matched"][model], factor))

    def test_b5_a_lead_keeps_its_colour_across_models_with_different_leads(self, vp, main_summary):
        # The real matched sample has equal leads; the rule must not rely on it.
        full = {l: _colour(t) for l, t in _markers(vp.scatter_figures(main_summary)["nwrfc"]).items()}
        assert len(set(full.values())) == len(full), "different leads, different colours"
        for model, keep in (("nwrfc", [2, 5, 7]), ("resid_cast", [5, 6, 7]), ("ecmwf_mamba", [7])):
            frame = main_summary["matched"][model]
            main_summary["matched"][model] = frame[frame["lead"].isin(keep)].reset_index(drop=True)
        for fig in vp.scatter_figures(main_summary).values():
            for lead, trace in _markers(fig).items():
                assert _colour(trace) == full[lead]

    def test_b5_legend_is_horizontal_below_the_plot(self, vp, main_summary):
        for fig in vp.scatter_figures(main_summary).values():
            legend = fig.layout.legend
            assert legend.orientation == "h"
            below = legend.y is not None and (
                legend.y < 0 or (legend.yref == "container" and legend.y <= 0.2))
            assert below

    def test_b5_hover_shows_dates_lead_and_both_flows(self, vp, main_summary):
        # SPEC QUESTION: the date format is not given; ISO or month-day is accepted.
        # Mamba lead 3 valid on day(1) = 2026-12-23: issued 2 days before (offset 1),
        # observed 1390, forecast 1405.
        trace = _markers(vp.scatter_figures(main_summary)["ecmwf_mamba"])[3]
        i = _values(trace.x).index(1390.0)
        text = _hover_text(trace, i)
        assert any(form in text for form in _date_forms(day(3))), "issue date"
        assert any(form in text for form in _date_forms(day(1))), "valid date"
        assert re.search(r"lead\D{0,5}3\b", text, re.I)
        numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))]
        assert any(abs(n - 1390.0) < 0.5 for n in numbers), "observed"
        assert any(abs(n - 1405.0) < 0.5 for n in numbers), "forecast"

    def test_b5_linear_by_default_and_log_on_request(self, vp, main_summary):
        for fig in vp.scatter_figures(main_summary).values():
            assert fig.layout.xaxis.type != "log" and fig.layout.yaxis.type != "log"
        for fig in vp.scatter_figures(main_summary, log=True).values():
            assert fig.layout.xaxis.type == "log" and fig.layout.yaxis.type == "log"

    def test_b5_log_leaves_out_nonpositive_pairs_and_linear_keeps_them(self, vp, fv):
        summary = h.summarize(fv, _nonpositive_pairs())
        frame = summary["matched"]["resid_cast"]
        positive = frame[(frame["observed_cfs"] > 0) & (frame["forecast_cfs"] > 0)]
        assert (len(frame), len(positive)) == (12, 9)     # day(4) at both leads, one forecast
        linear, log = vp.scatter_figures(summary), vp.scatter_figures(summary, log=True)
        _assert_same_points(_points(linear["resid_cast"]), _expected_points(frame))
        _assert_same_points(_points(log["resid_cast"]), _expected_points(positive))
        _assert_axes_equal_shared_and_cover(linear, log=False)
        _assert_axes_equal_shared_and_cover(log, log=True)

    def test_b5_log_with_no_positive_pair_keeps_the_model_without_points(self, vp, fv):
        # SPEC QUESTION: the model has matched pairs, so it keeps its key (and its
        # place in the stored lists) even when none can be drawn on a log axis.
        summary = h.summarize(fv, {"resid_cast": _frame({1: ([0.0] * 5, [10.0] * 5)})})
        figs = vp.scatter_figures(summary, log=True)
        assert list(figs) == ["resid_cast"]
        assert _points(figs["resid_cast"]) == {}
        _strict_json(figs)

    @pytest.mark.parametrize("log", [False, True])
    @pytest.mark.parametrize("pairs", [h.all_empty_pairs, _disjoint_pairs])
    def test_b5_no_matched_pairs_gives_an_empty_dict(self, vp, fv, pairs, log):
        assert vp.scatter_figures(h.summarize(fv, pairs()), log=log) == {}

    def test_b5_model_without_matched_pairs_is_left_out(self, vp, fv):
        pairs = h.three_model_pairs()
        del pairs["resid_cast"]
        summary = h.summarize(fv, h.with_all_models(pairs))
        assert list(vp.scatter_figures(summary)) == ["nwrfc", "ecmwf_mamba"]

    def test_b5_dark_mode_changes_no_data(self, vp, main_summary):
        light, dark = vp.scatter_figures(main_summary), vp.scatter_figures(main_summary,
                                                                          dark_mode=True)
        for model in light:
            assert _points(light[model]) == _points(dark[model])
            assert _ranges(light[model]) == _ranges(dark[model])

    @pytest.mark.parametrize("log", [False, True])
    def test_b5_summary_is_not_mutated(self, vp, main_summary, log):
        before = copy.deepcopy(main_summary)
        vp.scatter_figures(main_summary, unit="cms", dark_mode=True, log=log)
        _assert_summary_unchanged(before, main_summary)

    @PROPERTY
    @given(pairs=_matched_models(), log=st.booleans())
    def test_b5_property_every_pair_is_plotted_once_within_shared_ranges(self, vp, pairs, log):
        figs = vp.scatter_figures(_matched_only(pairs), log=log)
        assert list(figs) == list(h.MODEL_ORDER)
        drawn = 0
        for model, fig in figs.items():
            frame = pairs[model]
            if log:
                frame = frame[(frame["observed_cfs"] > 0) & (frame["forecast_cfs"] > 0)]
            _assert_same_points(_points(fig), _expected_points(frame))
            drawn += len(frame)
        if drawn:
            _assert_axes_equal_shared_and_cover(figs, log)


# ===========================================================================
# B6 lead-bars card
# ===========================================================================

def _y_title(fig) -> str:
    return _title(go.Figure(fig).layout.yaxis)


class TestB6MetricCard:
    @pytest.fixture
    def panel(self, vp, main_result):
        return vp.build_verification_panel(main_result)

    def test_b6_card_holds_heading_dropdown_store_and_graph(self, panel):
        card = _card_with(panel, METRIC_ID)
        assert "Error by lead day (matched sample)" in h.tree_text(card)
        assert isinstance(h.find_by_id(card, METRIC_ID), dcc.Dropdown)
        assert isinstance(h.find_by_id(card, METRIC_STORE_ID), dcc.Store)
        assert isinstance(h.find_by_id(card, h.LEAD_BARS_ID), dcc.Graph)

    def test_b6_the_old_string_id_is_gone(self, panel):
        assert h.find_by_id(panel, "verification-lead-bars") is None
        assert len(_of_id_type(panel, "verification-lead-bars")) == 1

    def test_b6_dropdown_options_default_and_persistence(self, panel):
        dropdown = h.find_by_id(panel, METRIC_ID)
        assert _options(dropdown) == [("mae_bias", "MAE and bias"), ("rmse", "RMSE"),
                                      ("nse", "NSE"), ("kge", "KGE")]
        assert dropdown.value == "mae_bias"
        assert dropdown.clearable is False
        assert dropdown.persistence
        assert dropdown.persistence_type == "session"

    @pytest.mark.parametrize("unit,label", [("cfs", "cfs"), ("cms", "m³/s")])
    def test_b6_store_has_one_figure_per_option_in_the_unit(self, vp, main_result, unit, label):
        panel = vp.build_verification_panel(main_result, unit=unit)
        data = h.find_by_id(panel, METRIC_STORE_ID).data
        assert set(data) == set(METRIC_VALUES)
        assert {k: _y_title(f) for k, f in data.items()} == {
            "mae_bias": f"MAE ({label})", "rmse": f"RMSE ({label})", "nse": "NSE", "kge": "KGE"}
        assert _drawn(_bars(go.Figure(data["nse"]))["nwrfc"])[1] == pytest.approx(
            1 - 12 * 400 / 14300)

    def test_b6_graph_starts_with_the_mae_bias_figure(self, panel):
        graph = h.find_by_id(panel, h.LEAD_BARS_ID)
        stored = h.find_by_id(panel, METRIC_STORE_ID).data["mae_bias"]
        assert _strict_json(graph.figure) == _strict_json(stored)


# ===========================================================================
# B7 scatter card
# ===========================================================================

def _span(value):
    """Column count of a dbc.Col size, which may be an int, str or {"size": n}."""
    if isinstance(value, dict):
        value = value.get("size")
    return int(value) if str(value).isdigit() else value


class TestB7ScatterCard:
    @pytest.fixture
    def panel(self, vp, main_result):
        return vp.build_verification_panel(main_result)

    def test_b7_card_follows_the_lead_bars_card_and_holds_everything(self, panel):
        card = _card_with(panel, SCALE_ID)
        assert "Observed vs forecast (matched sample)" in h.tree_text(card)
        assert h.find_by_id(card, SCATTER_STORE_ID) is not None
        assert len(_of_id_type(card, "verification-scatter")) == 3
        cards = h.of_type(panel, dbc.Card)
        # SPEC QUESTION: "after the lead bars" is read as directly after.
        assert cards.index(card) == cards.index(_card_with(panel, h.LEAD_BARS_ID)) + 1

    def test_b7_scale_control(self, panel):
        control = h.find_by_id(panel, SCALE_ID)
        assert isinstance(control, dbc.RadioItems)
        assert _options(control) == [("linear", "Linear"), ("log", "Log")]
        assert control.value == "linear"

    def test_b7_one_graph_per_model_starting_linear(self, panel):
        graphs = _of_id_type(panel, "verification-scatter")
        assert all(isinstance(g, dcc.Graph) for g in graphs)
        assert [g.id["index"] for g in graphs] == list(h.MODEL_ORDER)
        stored = h.find_by_id(panel, SCATTER_STORE_ID).data["linear"]
        assert [_strict_json(g.figure) for g in graphs] == [_strict_json(f) for f in stored]

    def test_b7_store_has_both_scales_in_model_order(self, panel):
        store = h.find_by_id(panel, SCATTER_STORE_ID)
        assert isinstance(store, dcc.Store)
        assert set(store.data) == {"linear", "log"}
        for scale, figs in store.data.items():
            figs = [go.Figure(f) for f in figs]
            assert [f.layout.title.text for f in figs] == [DISPLAY[m] for m in h.MODEL_ORDER]
            assert all((f.layout.xaxis.type == "log") == (scale == "log") for f in figs)

    def test_b7_unit_reaches_both_scales(self, vp, main_result):
        panel = vp.build_verification_panel(main_result, unit="cms", dark_mode=True)
        data = h.find_by_id(panel, SCATTER_STORE_ID).data
        for fig in data["linear"] + data["log"]:
            assert _title(go.Figure(fig).layout.xaxis) == "Observed (m³/s)"

    def test_b7_each_graph_has_its_own_responsive_column(self, panel):
        columns = [c for c in h.of_type(panel, dbc.Col) if _of_id_type(c, "verification-scatter")]
        assert [len(_of_id_type(c, "verification-scatter")) for c in columns] == [1, 1, 1]
        rows = [r for r in h.of_type(panel, dbc.Row)
                if len(_of_id_type(r, "verification-scatter")) == 3]
        assert rows, "the columns share one row, so they can sit side by side"
        for col in columns:
            sizes = {k: _span(getattr(col, k, None))
                     for k in ("width", "xs", "sm", "md", "lg", "xl")}
            # Bootstrap: with no smaller size set, a col-lg-* is full width below lg.
            assert all(sizes[k] in (None, 12) for k in ("width", "xs", "sm")), "phones"
            large = [sizes[k] for k in ("xl", "lg", "md") if sizes[k] is not None]
            assert large and large[0] != 12, "large screens"

    def test_b7_stored_lists_stay_aligned_when_log_can_draw_nothing(self, vp, fv):
        pairs = {"resid_cast": _frame({1: ([0.0] * 5, [10.0] * 5)})}
        panel = vp.build_verification_panel(h.make_result(fv, pairs))
        data = h.find_by_id(panel, SCATTER_STORE_ID).data
        assert len(data["linear"]) == len(data["log"]) == 1

    def test_b7_no_matched_pairs_is_a_plain_message_without_controls(self, vp, fv):
        panel = vp.build_verification_panel(h.make_result(fv, _disjoint_pairs()))
        assert "No matched forecast pairs yet." in h.tree_text(panel)
        for id_type in ("verification-scatter", "verification-scatter-scale",
                        "verification-scatter-figures"):
            assert _of_id_type(panel, id_type) == []

    def test_b7_message_is_absent_when_there_are_matched_pairs(self, panel):
        assert _of_id_type(panel, "verification-scatter")
        assert "No matched forecast pairs yet." not in h.tree_text(panel)


# ===========================================================================
# the panel as a whole
# ===========================================================================

class TestPanelWithControls:
    @pytest.mark.parametrize("unit", ["cfs", "cms"])
    @pytest.mark.parametrize("dark", [False, True])
    @pytest.mark.parametrize("pairs", [h.three_model_pairs, _partial_pairs, _nonpositive_pairs,
                                       _disjoint_pairs])
    def test_panel_is_valid_json_for_dash(self, vp, fv, pairs, unit, dark):
        panel = vp.build_verification_panel(h.make_result(fv, pairs()), unit=unit, dark_mode=dark)
        assert h.find_by_id(panel, METRIC_STORE_ID) is not None
        _strict_json(panel)

    def test_no_id_is_used_twice(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        ids = [json.dumps(c.id, sort_keys=True) for c in h.walk(panel)
               if getattr(c, "id", None) is not None]
        assert json.dumps(SCALE_ID, sort_keys=True) in ids
        assert len(ids) == len(set(ids))

    def test_building_the_panel_does_not_mutate_the_result(self, vp, main_result):
        before = copy.deepcopy(main_result)
        vp.build_verification_panel(main_result, unit="cms", dark_mode=True)
        _assert_summary_unchanged(before["summary"], main_result["summary"])
        for model, frame in before["pairs"].items():
            pd.testing.assert_frame_equal(frame, main_result["pairs"][model])


# ===========================================================================
# B8 clientside switching
# ===========================================================================

CONTROL_TYPES = {"verification-metric", "verification-metric-figures", "verification-lead-bars",
                 "verification-scatter-scale", "verification-scatter-figures",
                 "verification-scatter"}


def _id_type(cid):
    if isinstance(cid, str) and cid.startswith("{"):
        cid = json.loads(cid)
    return cid.get("type") if isinstance(cid, dict) else None


def _registered() -> dict:
    """{output graph type: [(key, spec)]} for callbacks touching any 4e component."""
    hits = {}
    for key, spec in app_module.app.callback_map.items():
        outputs = {_id_type(o) for o in _split_output_key(key)}
        used = {_id_type(i["id"]) for i in spec["inputs"] + spec["state"]}
        if (outputs | used) & CONTROL_TYPES:
            for out in outputs:
                hits.setdefault(out, []).append((key, spec))
    return hits


def _enabled() -> bool:
    """As in test_verification_layout.py: enabled exactly when the tabs are served."""
    return h.find_by_id(_get_layout(), "detail-analysis-tabs") is not None


SWITCHES = [("verification-lead-bars", "verification-metric", "verification-metric-figures"),
            ("verification-scatter", "verification-scatter-scale", "verification-scatter-figures")]


class TestB8ClientsideSwitching:
    def test_b8_registered_exactly_when_verification_is_enabled(self):
        expected = {graph for graph, _, _ in SWITCHES} if _enabled() else set()
        hits = _registered()
        assert set(hits) == expected
        assert all(len(v) == 1 for v in hits.values()), "two callbacks in all"

    @pytest.fixture
    def enabled(self):
        if not _enabled():
            pytest.skip("verification is disabled")

    @pytest.mark.parametrize("graph,control,store", SWITCHES)
    def test_b8_control_drives_the_figure_from_the_store(self, enabled, graph, control, store):
        assert graph in _registered(), f"no callback writes {graph}"
        key, spec = _registered()[graph][0]
        assert key.strip(".").endswith(".figure")
        inputs = {(_id_type(i["id"]), i["property"]) for i in spec["inputs"]}
        used = inputs | {(_id_type(i["id"]), i["property"]) for i in spec["state"]}
        assert (control, "value") in inputs
        assert (store, "data") in used

    @pytest.mark.parametrize("graph,control,store", SWITCHES)
    def test_b8_has_no_server_side_function(self, enabled, graph, control, store):
        assert graph in _registered(), f"no callback writes {graph}"
        key, spec = _registered()[graph][0]
        assert spec.get("callback") is None
        client = [c for c in app_module.app._callback_list if c["output"] == key]
        assert len(client) == 1 and client[0]["clientside_function"]

    @pytest.mark.parametrize("graph,control,store,data,choice,expected", [
        SWITCHES[0] + ({m: {"data": [], "layout": {"title": m}} for m in METRIC_VALUES}, "nse",
                       {"data": [], "layout": {"title": "nse"}}),
        SWITCHES[1] + ({"linear": [{"data": [], "layout": {"title": "a"}},
                                   {"data": [], "layout": {"title": "b"}}],
                        "log": [{"data": [], "layout": {"title": "c"}},
                                {"data": [], "layout": {"title": "d"}}]}, "log",
                       [{"data": [], "layout": {"title": "c"}},
                        {"data": [], "layout": {"title": "d"}}]),
    ])
    def test_b8_javascript_picks_the_stored_figure(self, enabled, graph, control, store, data,
                                                   choice, expected):
        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        assert graph in _registered(), f"no callback writes {graph}"
        key, spec = _registered()[graph][0]
        client = next(c for c in app_module.app._callback_list if c["output"] == key)
        ref = client["clientside_function"]
        scripts = [s for s in app_module.app._inline_scripts if ref["function_name"] in s]
        if not scripts:
            pytest.skip("the function lives in an asset file, not inline")
        args = []
        for item in spec["inputs"] + spec["state"]:
            value = {control: choice, store: data}.get(_id_type(item["id"]))
            wildcard = json.loads(item["id"]).get("index") if item["id"].startswith("{") else None
            args.append([value] if wildcard == ["ALL"] else value)     # ALL passes a list
        program = (
            "global.window = {dash_clientside: {no_update: 'NO_UPDATE'}};\n"
            + "\n".join(scripts)
            + f"\nconst f = window.dash_clientside[{json.dumps(ref['namespace'])}]"
              f"[{json.dumps(ref['function_name'])}];"
              f"\nconsole.log(JSON.stringify(f(...{json.dumps(args)})));")
        run = subprocess.run([node, "-e", program], capture_output=True, text=True, timeout=30)
        assert run.returncode == 0, run.stderr
        assert json.loads(run.stdout) == expected


# ===========================================================================
# B9 wording
# ===========================================================================

class TestB9Wording:
    @pytest.fixture
    def panel(self, vp, main_result):
        return vp.build_verification_panel(main_result)

    def test_b9_not_shown_sentence_is_gone_and_the_link_stays(self, panel):
        assert "are not shown" not in h.tree_text(panel)
        assert VERIFY_URL in [href.rstrip("/") for href in h.hrefs(panel)]

    def test_b9_lead_bars_card_states_the_caveats(self, panel):
        # Only the facts 4e lists are checked, not the sentence that carries them.
        text = h.tree_text(_card_with(panel, h.LEAD_BARS_ID)).lower()
        assert "nse" in text and "kge" in text
        assert "observed mean" in text
        assert "two weeks" in text
        assert "one event" in text and "steady" in text
        assert "-2" in text, "bars reaching the bottom edge go below -2"

    def test_b9_no_model_is_labelled_best(self, vp, main_result):
        panel = vp.build_verification_panel(main_result)
        assert not re.search(r"\b(best|winner)\b", h.tree_text(panel), re.I)


# ===========================================================================
# gaps found by the independent mutation review (2026-12-27)
# ===========================================================================

FIGURE_BACKGROUND = {False: "#FFFFFF", True: "#142133"}      # keyed by dark mode
LEADS = range(1, 9)
SCORE_COLUMNS = {"mae_bias": ["mae_cfs", "bias_cfs"], "rmse": ["rmse_cfs"],
                 "nse": ["nse"], "kge": ["kge"]}


@pytest.fixture(scope="module")
def theme():
    from usgs_dashboard.utils import plot_theme
    return plot_theme


def _luminance(colour: str) -> float:
    """WCAG relative luminance (CIE Y, white = 1) of '#rrggbb'."""
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", colour), f"{colour} is not #rrggbb"
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), linear))


def _lightness(colour: str) -> float:
    """CIE L*, 0 (black) to 100 (white)."""
    y = _luminance(colour)
    return 116 * y ** (1 / 3) - 16 if y > (6 / 29) ** 3 else y * (29 / 3) ** 3


def _contrast(a: str, b: str) -> float:
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("dark", [False, True])
class TestLeadColours:
    def test_b5_eight_leads_have_eight_colours(self, theme, dark):
        assert len({theme.verification_lead_color(l, dark).lower() for l in LEADS}) == 8

    def test_b5_lightness_is_sequential_with_distinguishable_steps(self, theme, dark):
        # Either direction is sequential; a reversal or a near-tie is not.
        lightness = [_lightness(theme.verification_lead_color(l, dark)) for l in LEADS]
        steps = np.diff(lightness)
        shown = [round(v, 1) for v in lightness]
        assert (steps > 0).all() or (steps < 0).all(), f"L* is not monotonic: {shown}"
        assert np.abs(steps).min() >= 3.0, f"adjacent leads are too alike: {shown}"

    @pytest.mark.parametrize("lead", LEADS)
    def test_b5_lead_colour_is_visible_on_the_background(self, theme, dark, lead):
        colour = theme.verification_lead_color(lead, dark)
        assert _contrast(colour, FIGURE_BACKGROUND[dark]) >= 1.5, colour


def _sentences(node) -> list:
    """Lower-case sentences; a decimal point does not end one."""
    return re.split(r"\.(?:\s|$)", h.tree_text(node).replace("−", "-").lower())


class TestCardExplanations:
    @pytest.fixture
    def panel(self, vp, main_result):
        return vp.build_verification_panel(main_result)

    @pytest.fixture
    def lead_card(self, panel):
        return _sentences(_card_with(panel, h.LEAD_BARS_ID))

    def test_b9_missing_skill_bar_under_steady_flow_is_explained(self, lead_card):
        assert any("undefined" in s and ("steady" in s or "constant" in s) for s in lead_card)

    def test_b9_lead_with_too_few_pairs_is_explained(self, fv, lead_card):
        assert fv.MIN_PAIRS == 5
        assert any("fewer than 5" in s and "is not drawn" in s for s in lead_card)

    def test_b9_kge_of_forecasting_the_observed_mean_is_stated(self, lead_card):
        # r = 0, alpha = 0, beta = 1 -> KGE = 1 - sqrt(2) = -0.41, not 0 as for NSE.
        assert any("-0.41" in s and "kge" in s and "mean" in s for s in lead_card)

    def test_b7_scatter_card_says_which_side_is_over_forecast(self, panel):
        card = _sentences(_card_with(panel, SCALE_ID))
        assert any(re.search(r"above the (?:\w+ )?1:1 line.*\bover-?forecast", s) for s in card)


_DATE = r"\d{4}-\d\d-\d\d|[A-Z][a-z]{2} \d{1,2}|\d{1,2} [A-Z][a-z]{2}"


def _date_after(word: str, text: str) -> str:
    hit = re.search(rf"\b(?i:{word})\b.*?({_DATE})", text, re.S)
    assert hit, f"no date after {word!r} in {text!r}"
    return hit.group(1)


@pytest.mark.parametrize("log", [False, True])
def test_b5_hover_labels_the_issue_and_valid_dates_correctly(vp, main_summary, log):
    for model, fig in vp.scatter_figures(main_summary, log=log).items():
        # Observed flow is unique per date: observed(day k) = 1400 - 10k.
        for lead, trace in _markers(fig).items():
            assert trace.hovertemplate
            for i, observed in enumerate(_values(trace.x)):
                valid = day(round((1400 - observed) / 10))
                issued = valid - timedelta(days=lead - h.OFFSET[model])
                text = _hover_text(trace, i)
                assert _date_after("issued", text) in _date_forms(issued)
                assert _date_after("valid", text) in _date_forms(valid)


@pytest.mark.parametrize("kind", METRIC_VALUES)
class TestLeadFigureDetails:
    def test_b3_hover_states_the_pair_count_of_that_lead(self, vp, fv, kind):
        # Lead 1 on 12 dates, lead 2 on 9, lead 3 on 7.
        counts = {1: 12, 2: 9, 3: 7}
        leads = lambda k: [l for l, n in counts.items() if k <= n]
        summary = h.summarize(fv, {"resid_cast": h.make_pairs("resid_cast", leads,
                                                              lambda l, k: -10.0 * l)})
        for trace in _lead_figure(vp, kind, summary).data:
            assert set(_drawn(trace)) == set(counts)
            for i, lead in enumerate(_values(trace.x)):
                n = rf"{counts[int(lead)]}(?:\.0)?"
                text = _hover_text(trace, i)
                assert re.search(rf"\bn\s*[=:]\s*{n}(?![\d.])|\b{n} (?:\w+ )?pairs|pairs\W+{n}(?![\d.])",
                                 text, re.I), text

    def test_b4_models_are_grouped_side_by_side(self, vp, main_summary, kind):
        assert _lead_figure(vp, kind, main_summary).layout.barmode == "group"

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    @pytest.mark.parametrize("lead", [1, 4, 7])
    def test_b4_nan_at_a_sufficient_lead_is_left_out(self, vp, main_summary, kind, model, lead):
        # First, middle and last position: min()/max() with a NaN depend on order.
        columns = SCORE_COLUMNS[kind]
        if kind in ("nse", "kge"):
            _with_nse(main_summary, dict.fromkeys(h.MODEL_ORDER, -0.5), column=kind)
        scores = main_summary["lead_scores"][model]
        assert bool(scores.loc[lead, "sufficient"])
        scores.loc[lead, columns] = float("nan")
        fig = _lead_figure(vp, kind, main_summary)
        for trace in fig.data:
            assert all(y is None or math.isfinite(y) for y in _values(trace.y))
            missing = {lead} if trace.meta["model"] == model else set()
            assert set(_drawn(trace)) == set(range(1, 8)) - missing
        for key in fig.layout:
            if key.startswith("yaxis") and fig.layout[key].range is not None:
                assert all(v is None or math.isfinite(v) for v in fig.layout[key].range)
        if kind in ("nse", "kge"):
            bottom, top = fig.layout.yaxis.range
            assert top == 1 and -1.0 <= bottom < -0.5, "the range follows the drawn bars"


class TestDarkModeReachesStoredFigures:
    @pytest.fixture(params=[False, True], ids=["light", "dark"])
    def dark(self, request):
        return request.param

    @pytest.fixture
    def panel(self, vp, main_result, dark):
        return vp.build_verification_panel(main_result, dark_mode=dark)

    @staticmethod
    def _assert_themed(theme, fig, dark):
        want, other = (theme.apply_theme(go.Figure(), d).layout.template for d in (dark, not dark))
        assert want != other
        assert go.Figure(fig).layout.template == want

    @pytest.mark.parametrize("kind", METRIC_VALUES)
    def test_b6_stored_metric_figure_follows_the_mode(self, theme, panel, dark, kind):
        self._assert_themed(theme, h.find_by_id(panel, METRIC_STORE_ID).data[kind], dark)

    @pytest.mark.parametrize("scale", ["linear", "log"])
    def test_b7_stored_scatter_and_its_lead_colours_follow_the_mode(self, theme, panel, dark, scale):
        figs = h.find_by_id(panel, SCATTER_STORE_ID).data[scale]
        assert len(figs) == 3
        for fig in figs:
            self._assert_themed(theme, fig, dark)
            for lead, trace in _markers(go.Figure(fig)).items():
                assert trace.marker.color == theme.verification_lead_color(lead, dark)

    def test_b5_the_two_modes_use_different_lead_colours(self, theme):
        light, dark = ([theme.verification_lead_color(l, d) for l in LEADS] for d in (False, True))
        assert light != dark
