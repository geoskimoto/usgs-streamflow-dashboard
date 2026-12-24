"""Property tests (hypothesis) for usgs_dashboard/utils/forecast_verification.py
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 8).

Written BEFORE the implementation exists. The whole file is skipped when
`hypothesis` is not installed in the venv; seeded numpy versions of the same
invariants run unconditionally in tests/test_forecast_verification.py
(TestSeededInvariants).

Properties
  P1 (R10)  matched-sample scores are invariant to adding a cell only one model has
  P2 (R13)  bias (and MAE, RMSE) of a forecast equal to observed is zero
  P3 (R13)  scaling both series by c > 0 scales MAE/RMSE/bias by c and leaves
            percent bias unchanged
  P4 (R1, R2, R11)  n never exceeds leads x days
  P5 (R15)  skill = 0 when a model's forecasts equal the reference's

All flows are daily-mean cfs. `derandomize=True` makes every run reproducible
(hypothesis derives the seed from the test function), `deadline=None` avoids
timing flakiness on the shared VPS.
"""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, assume, given, settings      # noqa: E402
from hypothesis import strategies as st                          # noqa: E402

OFFSET = {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}         # plan section 3
MODELS = ("nwrfc", "resid_cast", "ecmwf_mamba")
PAIR_COLUMNS = ["model", "issue_date", "valid_date", "lead", "forecast_cfs", "observed_cfs"]
TODAY = date(2026, 12, 24)
WINDOW_DAYS = 14

PROPERTY_SETTINGS = settings(
    max_examples=60, deadline=None, derandomize=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


def day(n):
    return TODAY - timedelta(days=n)


def _as_date(x):
    return x.date() if isinstance(x, (pd.Timestamp, datetime)) else x


def _pairs(model, cells):
    """cells: (valid_date, lead, forecast_cfs, observed_cfs)."""
    recs = [{"model": model, "issue_date": v - timedelta(days=l - OFFSET[model]),
             "valid_date": v, "lead": int(l), "forecast_cfs": float(f), "observed_cfs": float(o)}
            for v, l, f, o in cells]
    return pd.DataFrame(recs, columns=PAIR_COLUMNS)


def _cells(df):
    return {(_as_date(v), int(l)) for v, l in zip(df["valid_date"], df["lead"])}


def _skill_row(df, model, bucket):
    flat = df if {"model", "bucket"} <= set(df.columns) else df.reset_index()
    sel = flat[(flat["model"] == model) & (flat["bucket"] == bucket)]
    return sel.iloc[0] if len(sel) else None


# -- strategies --------------------------------------------------------------

flow_cfs = st.floats(min_value=1.0, max_value=1.0e5, allow_nan=False, allow_infinity=False)
error_cfs = st.floats(min_value=-5.0e3, max_value=5.0e3, allow_nan=False, allow_infinity=False)


@st.composite
def cell_keys(draw, min_size=1, max_lead=8, max_days=WINDOW_DAYS):
    """Unique (days_back, lead) cells of the valid-date x lead grid."""
    return draw(st.lists(st.tuples(st.integers(1, max_days), st.integers(1, max_lead)),
                         min_size=min_size, max_size=max_days * max_lead, unique=True))


@st.composite
def pair_cells(draw, min_size=1, max_lead=8):
    """Cells with one observation per valid date and an independent forecast error per cell."""
    keys = draw(cell_keys(min_size=min_size, max_lead=max_lead))
    days = sorted({k for k, _ in keys})
    obs = {k: draw(flow_cfs) for k in days}
    return [(day(k), lead, obs[k] + draw(error_cfs), obs[k]) for k, lead in keys]


@st.composite
def runs_and_observed(draw):
    """One run per issue date over the last 30 days, leads 0..14, plus a gappy observed series."""
    model = draw(st.sampled_from(MODELS))
    issue_offsets = draw(st.lists(st.integers(0, 30), unique=True, max_size=31))
    runs = []
    for k in issue_offsets:
        leads = draw(st.lists(st.integers(0, 14), unique=True, max_size=15))
        runs.append({"issue_date": day(k),
                     "rows": [{"lead": l,
                               "valid_date": day(k) + timedelta(days=l - OFFSET[model]),
                               "forecast_cfs": draw(flow_cfs)} for l in leads]})
    obs_days = draw(st.lists(st.integers(0, 40), unique=True, max_size=41))
    observed = pd.Series({day(k): draw(flow_cfs) for k in obs_days}, dtype=float)
    return model, runs, observed


# -- P1 ----------------------------------------------------------------------

@PROPERTY_SETTINGS
@given(cells=pair_cells(max_lead=7), shift=error_cfs, extra_day=st.integers(1, WINDOW_DAYS),
       extra_fc=flow_cfs, extra_obs=flow_cfs)
def test_p1_r10_matched_scores_invariant_to_a_cell_only_one_model_has(
        fv, cells, shift, extra_day, extra_fc, extra_obs):
    # lead 8 is never generated above, so (extra_day, 8) is a cell only model A has
    a = _pairs("nwrfc", cells)
    b = _pairs("resid_cast", [(v, l, f + shift, o) for v, l, f, o in cells])
    a_extra = _pairs("nwrfc", cells + [(day(extra_day), 8, extra_fc, extra_obs)])
    base = fv.matched_sample({"nwrfc": a, "resid_cast": b})
    more = fv.matched_sample({"nwrfc": a_extra, "resid_cast": b})
    for m in ("nwrfc", "resid_cast"):
        assert _cells(more[m]) == _cells(base[m]) == _cells(a)
        pd.testing.assert_frame_equal(fv.lead_scores(more[m]), fv.lead_scores(base[m]))
        pd.testing.assert_frame_equal(fv.bucket_scores(more[m]), fv.bucket_scores(base[m]))


# -- P2 ----------------------------------------------------------------------

@PROPERTY_SETTINGS
@given(cells=pair_cells(), model=st.sampled_from(MODELS))
def test_p2_r13_forecast_equal_to_observed_has_zero_bias_mae_rmse(fv, cells, model):
    pairs = _pairs(model, [(v, l, o, o) for v, l, f, o in cells])
    lead = fv.lead_scores(pairs)
    ok = lead[lead["sufficient"].astype(bool)]
    for col in ("bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs"):
        assert np.allclose(ok[col].astype(float), 0.0, atol=1e-9), col
    bucket = fv.bucket_scores(pairs)
    ok_b = bucket[bucket["sufficient"].astype(bool)]
    for col in ("bias_cfs", "mae_cfs", "rmse_cfs"):
        assert np.allclose(ok_b[col].astype(float), 0.0, atol=1e-9), col


# -- P3 ----------------------------------------------------------------------

@PROPERTY_SETTINGS
@given(cells=pair_cells(), c=st.floats(min_value=1e-2, max_value=1e2))
def test_p3_r13_scaling_both_series_scales_mae_and_keeps_percent_bias(fv, cells, c):
    s1 = fv.lead_scores(_pairs("nwrfc", cells))
    s2 = fv.lead_scores(_pairs("nwrfc", [(v, l, c * f, c * o) for v, l, f, o in cells]))
    assert list(s1.index) == list(s2.index)
    assert list(s1["n_pairs"]) == list(s2["n_pairs"])
    assert list(s1["sufficient"]) == list(s2["sufficient"])
    for col in ("mae_cfs", "rmse_cfs", "bias_cfs"):
        assert np.allclose(s2[col].astype(float), c * s1[col].astype(float),
                           rtol=1e-7, atol=1e-6, equal_nan=True), col
    assert np.allclose(s2["pbias_pct"].astype(float), s1["pbias_pct"].astype(float),
                       rtol=1e-7, atol=1e-6, equal_nan=True)
    b1 = fv.bucket_scores(_pairs("nwrfc", cells))
    b2 = fv.bucket_scores(_pairs("nwrfc", [(v, l, c * f, c * o) for v, l, f, o in cells]))
    for col in ("mae_cfs", "rmse_cfs", "bias_cfs"):
        assert np.allclose(b2[col].astype(float), c * b1[col].astype(float),
                           rtol=1e-7, atol=1e-6, equal_nan=True), col


# -- P4 ----------------------------------------------------------------------

@PROPERTY_SETTINGS
@given(data=runs_and_observed())
def test_p4_r1_r2_n_never_exceeds_leads_times_days(fv, data):
    model, runs, observed = data
    pairs = fv.build_pairs(model, runs, observed, today=TODAY, window_days=WINDOW_DAYS)
    assert len(pairs) <= 8 * WINDOW_DAYS
    assert len(_cells(pairs)) == len(pairs)                       # one pair per cell
    if len(pairs):
        assert set(int(l) for l in pairs["lead"]) <= set(range(1, 9))          # R2
        valid = [_as_date(d) for d in pairs["valid_date"]]
        assert min(valid) >= day(WINDOW_DAYS) and max(valid) <= day(1)         # R1, R4
        assert all(d in observed.index for d in valid)                         # R4
    lead = fv.lead_scores(pairs)
    assert (lead["n_pairs"] <= WINDOW_DAYS).all()
    assert (lead["n_dates"] <= lead["n_pairs"]).all()
    bucket = fv.bucket_scores(pairs)
    for label, n_leads in (("1-3", 3), ("4-8", 5)):
        if label in bucket.index:
            assert int(bucket.loc[label, "n_pairs"]) <= n_leads * WINDOW_DAYS
            assert int(bucket.loc[label, "n_dates"]) <= WINDOW_DAYS
    env = fv.envelope(pairs)
    if len(env):
        assert (env["n_leads"] <= 8).all() and len(env) <= WINDOW_DAYS
        assert (env["min_cfs"] <= env["max_cfs"]).all()


# -- P5 ----------------------------------------------------------------------

@st.composite
def full_grid_cells(draw):
    """Leads 1..3 on each of the last 14 days; error magnitude >= 1 cfs so MAE_reference > 0."""
    obs = {k: draw(flow_cfs) for k in range(1, WINDOW_DAYS + 1)}
    cells = []
    for k in range(1, WINDOW_DAYS + 1):
        for lead in (1, 2, 3):
            mag = draw(st.floats(min_value=1.0, max_value=5.0e3))
            sign = draw(st.sampled_from([-1.0, 1.0]))
            cells.append((day(k), lead, obs[k] + sign * mag, obs[k]))
    return cells


@PROPERTY_SETTINGS
@given(cells=full_grid_cells(), other=st.sampled_from(["resid_cast", "ecmwf_mamba"]),
       seed=st.integers(0, 2 ** 16))
def test_p5_r15_skill_is_zero_when_forecasts_equal_the_nwrfc_reference(fv, cells, other, seed):
    models = {"nwrfc": _pairs("nwrfc", cells), other: _pairs(other, cells)}
    observed = pd.Series({day(k): 100.0 + 3.0 * k for k in range(0, 41)}, dtype=float)
    out = fv.skill_scores(models, observed, "nwrfc", n_boot=20, seed=seed)
    row = _skill_row(out, other, "1-3")
    assert row is not None
    assert row["status"] != "insufficient"             # 14 valid dates, MAE_reference >= 1
    assert row["skill"] == pytest.approx(0.0, abs=1e-9)
    assert _skill_row(out, "nwrfc", "1-3") is None


@PROPERTY_SETTINGS
@given(obs_values=st.lists(flow_cfs, min_size=41, max_size=41),
       model=st.sampled_from(MODELS), seed=st.integers(0, 2 ** 16))
def test_p5_r15_skill_is_zero_when_forecasts_equal_persistence(fv, obs_values, model, seed):
    observed = pd.Series({day(40 - i): v for i, v in enumerate(obs_values)}, dtype=float)
    # Persistence for cell (valid v, lead L) is the observation on v - L - 1 for every
    # model (R15). Build forecasts equal to it on leads 1..3 of the last 14 days.
    cells = [(day(k), lead, observed[day(k + lead + 1)], observed[day(k)])
             for k in range(1, WINDOW_DAYS + 1) for lead in (1, 2, 3)]
    pairs = _pairs(model, cells)
    # the persistence the module computes must be the forecasts we built
    pv = fv.persistence_values(pairs, observed)
    assert np.allclose(pv.astype(float).to_numpy(), pairs["forecast_cfs"].to_numpy())
    mae_ref = float(np.mean(np.abs(pairs["forecast_cfs"] - pairs["observed_cfs"])))
    assume(mae_ref > 1e-6)
    row = _skill_row(fv.skill_scores({model: pairs}, observed, "persistence", n_boot=20, seed=seed),
                     model, "1-3")
    assert row is not None
    assert row["skill"] == pytest.approx(0.0, abs=1e-9)
