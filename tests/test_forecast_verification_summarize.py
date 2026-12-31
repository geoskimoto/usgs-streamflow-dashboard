"""fv.summarize -- the one-call summary the data layer hands to the tab and overlay
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4b;
serves R10, R24 and the data side of R25).

Written BEFORE the implementation exists. `forecast_verification.py` is already
there, `summarize` is not, so every test here is expected to fail with
AttributeError until it lands. The module is imported through the `fv` fixture
(as tests/test_forecast_verification.py does) so a missing name fails tests one
by one instead of aborting collection.

Expected numbers are worked out by hand from the plan and stated in comments.
Where section 4b defines a key as "the <4a function> of ...", the test also
compares against that already-specified, separately-tested 4a function, because
that sentence IS the specification of the key.

`# SPEC QUESTION:` marks a reading the plan does not settle. The implementer
raises it with the test author; the test is not edited to fit the code.

Units: every flow in this file is daily-mean cfs.
"""
import numbers
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

OFFSET = {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}     # plan section 3
MODEL_ORDER = ["nwrfc", "resid_cast", "ecmwf_mamba"]          # plan section 4b
QCOLS = ("q05_cfs", "q25_cfs", "q50_cfs", "q75_cfs", "q95_cfs")
PAIR_COLUMNS = ["model", "issue_date", "valid_date", "lead",
                "forecast_cfs", "observed_cfs"]
SUMMARY_KEYS = {"models", "matched", "lead_scores", "bucket_scores",
                "skill_persistence", "skill_nwrfc", "coverage", "error_grid",
                "lines", "envelopes", "n_matched_cells"}
PER_MODEL_KEYS = ("lead_scores", "bucket_scores", "error_grid", "lines", "envelopes")

TODAY = date(2026, 12, 24)
N_BOOT = 40          # small on purpose: these tests pin wiring, not the bootstrap
SEED = 7             # recorded seed


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


# ---------------------------------------------------------------------------
# helpers (test-side only; same shapes as tests/test_forecast_verification.py)
# ---------------------------------------------------------------------------

def day(n):
    """Calendar date n days before TODAY."""
    return TODAY - timedelta(days=n)


def _as_date(x):
    if isinstance(x, (pd.Timestamp, datetime)):
        return x.date()
    return x


def _observed():
    """Daily-mean observed cfs for day(40) .. TODAY: day(k) -> 1040 - k."""
    dates = [day(40) + timedelta(days=i) for i in range(41)]
    return pd.Series([1000.0 + i for i in range(41)], index=dates, dtype=float)


def _pairs(model, cells, quantiles=False):
    """Hand-built pairs frame. cells: iterable of (valid_date, lead, error_cfs).

    observed is taken from _observed(); forecast = observed + error. With
    quantiles=True the five quantile columns are q50 = forecast and a fixed
    +-50 / +-200 cfs spread, so |error| <= 50 is inside q25-q75.
    """
    obs = _observed()
    recs = []
    for valid, lead, err in cells:
        ob = float(obs[valid])
        fc = ob + float(err)
        rec = {"model": model,
               "issue_date": valid - timedelta(days=lead - OFFSET[model]),
               "valid_date": valid, "lead": int(lead),
               "forecast_cfs": fc, "observed_cfs": ob}
        if quantiles:
            rec.update({"q05_cfs": fc - 200.0, "q25_cfs": fc - 50.0, "q50_cfs": fc,
                        "q75_cfs": fc + 50.0, "q95_cfs": fc + 200.0})
        recs.append(rec)
    cols = PAIR_COLUMNS + (list(QCOLS) if quantiles else [])
    return pd.DataFrame(recs, columns=cols)


def _empty_pairs():
    return pd.DataFrame(columns=PAIR_COLUMNS)


def _cells(df):
    return {(_as_date(v), int(l)) for v, l in zip(df["valid_date"], df["lead"])}


def _summarize(fv, pairs_by_model, **kw):
    kw.setdefault("n_boot", N_BOOT)
    kw.setdefault("seed", SEED)
    return fv.summarize(pairs_by_model, _observed(), **kw)


# The reference case. Lead 1 only, valid dates day(6) .. day(1).
#   nwrfc        day(6)..day(1)  6 pairs: error +10 on day(6)..day(2), +100 on day(1)
#   resid_cast   day(6)..day(2)  5 pairs: error -20 each
#   ecmwf_mamba  day(5)..day(1)  5 pairs: error +30 each, with quantiles
# nwrfc x resid_cast matched cells: day(6)..day(2)            -> 5
# all three matched cells:           day(5)..day(2)            -> 4
# nwrfc lead-1 MAE: matched with resid_cast = 10; own (unmatched) = (5*10+100)/6 = 25
def _nwrfc_pairs():
    return _pairs("nwrfc", [(day(k), 1, 10.0) for k in (6, 5, 4, 3, 2)] + [(day(1), 1, 100.0)])


def _resid_pairs():
    return _pairs("resid_cast", [(day(k), 1, -20.0) for k in (6, 5, 4, 3, 2)])


def _mamba_pairs():
    return _pairs("ecmwf_mamba", [(day(k), 1, 30.0) for k in (5, 4, 3, 2, 1)], quantiles=True)


def _two_models():
    return {"nwrfc": _nwrfc_pairs(), "resid_cast": _resid_pairs()}


def _three_models():
    return {"nwrfc": _nwrfc_pairs(), "resid_cast": _resid_pairs(),
            "ecmwf_mamba": _mamba_pairs()}


def _skill_case():
    """12 valid dates x leads 1-2, two models -> enough dates for skill (>= 10)."""
    nw, rc = [], []
    for k in range(1, 13):
        for lead in (1, 2):
            nw.append((day(k), lead, 40.0 + 3 * k + lead))
            rc.append((day(k), lead, 15.0 - 2 * k + 5 * lead))
    return {"nwrfc": _pairs("nwrfc", nw), "resid_cast": _pairs("resid_cast", rc)}


# ---------------------------------------------------------------------------
# keys and types
# ---------------------------------------------------------------------------

class TestKeysAndTypes:
    def test_summarize_returns_dict_with_every_documented_key(self, fv):
        out = _summarize(fv, _three_models())
        assert isinstance(out, dict)
        assert SUMMARY_KEYS <= set(out), f"missing keys: {SUMMARY_KEYS - set(out)}"

    def test_summarize_value_types(self, fv):
        out = _summarize(fv, _three_models())
        assert isinstance(out["models"], list)
        assert isinstance(out["matched"], dict)
        for key in PER_MODEL_KEYS:
            assert isinstance(out[key], dict), key
            for model, frame in out[key].items():
                assert isinstance(frame, pd.DataFrame), (key, model)
        assert isinstance(out["skill_persistence"], pd.DataFrame)
        assert isinstance(out["skill_nwrfc"], pd.DataFrame)
        assert isinstance(out["coverage"], pd.DataFrame)
        assert isinstance(out["n_matched_cells"], numbers.Integral)
        assert not isinstance(out["n_matched_cells"], bool)

    def test_per_model_frames_have_the_4a_columns(self, fv):
        out = _summarize(fv, _three_models())
        for model in MODEL_ORDER:
            assert {"n_pairs", "n_dates", "bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs",
                    "sufficient"} <= set(out["lead_scores"][model].columns)
            assert {"leads", "n_pairs", "n_dates", "bias_cfs", "mae_cfs", "rmse_cfs",
                    "sufficient"} <= set(out["bucket_scores"][model].columns)
            assert {"issue_date", "lead", "pct_error", "error_cfs"} <= set(
                out["error_grid"][model].columns)
            assert {"valid_date", "mean_cfs", "n_leads"} <= set(out["lines"][model].columns)
            assert {"valid_date", "min_cfs", "max_cfs", "n_leads"} <= set(
                out["envelopes"][model].columns)

    def test_summarize_does_not_mutate_its_inputs(self, fv):
        pairs = _three_models()
        before = {m: df.copy(deep=True) for m, df in pairs.items()}
        _summarize(fv, pairs)
        assert list(pairs) == list(before)
        for m in before:
            pd.testing.assert_frame_equal(pairs[m], before[m])


# ---------------------------------------------------------------------------
# models: which, and in what order
# ---------------------------------------------------------------------------

class TestModels:
    def test_models_are_listed_in_nwrfc_resid_cast_mamba_order(self, fv):
        shuffled = {"ecmwf_mamba": _mamba_pairs(), "resid_cast": _resid_pairs(),
                    "nwrfc": _nwrfc_pairs()}
        assert _summarize(fv, shuffled)["models"] == MODEL_ORDER

    def test_models_order_holds_for_a_two_model_subset(self, fv):
        out = _summarize(fv, {"ecmwf_mamba": _mamba_pairs(), "nwrfc": _nwrfc_pairs()})
        assert out["models"] == ["nwrfc", "ecmwf_mamba"]

    def test_models_lists_only_models_that_have_pairs(self, fv):
        out = _summarize(fv, {"nwrfc": _nwrfc_pairs(), "resid_cast": _empty_pairs(),
                              "ecmwf_mamba": _mamba_pairs()})
        assert out["models"] == ["nwrfc", "ecmwf_mamba"]

    def test_per_model_dicts_are_keyed_by_exactly_the_models_with_pairs(self, fv):
        out = _summarize(fv, _three_models())
        for key in PER_MODEL_KEYS:
            assert set(out[key]) == set(MODEL_ORDER), key


# ---------------------------------------------------------------------------
# R10: comparison scores on the matched sample
# ---------------------------------------------------------------------------

class TestMatchedScores:
    def test_lead_scores_are_computed_on_the_matched_sample_r10(self, fv):
        out = _summarize(fv, _two_models())
        row = out["lead_scores"]["nwrfc"].loc[1]
        # matched with resid_cast: day(6)..day(2), every error +10
        assert int(row["n_pairs"]) == 5
        assert int(row["n_dates"]) == 5
        assert row["mae_cfs"] == pytest.approx(10.0)
        assert row["bias_cfs"] == pytest.approx(10.0)
        assert row["rmse_cfs"] == pytest.approx(10.0)

    def test_lead_scores_differ_from_the_models_own_unmatched_scores_r10(self, fv):
        """Guards against scoring the raw input: own-sample MAE is 25, not 10."""
        own = fv.lead_scores(_nwrfc_pairs()).loc[1]
        assert own["mae_cfs"] == pytest.approx(25.0)          # (5*10 + 100) / 6
        got = _summarize(fv, _two_models())["lead_scores"]["nwrfc"].loc[1]
        assert got["mae_cfs"] != pytest.approx(own["mae_cfs"])

    def test_bucket_scores_are_computed_on_the_matched_sample_r10(self, fv):
        out = _summarize(fv, _two_models())
        row = out["bucket_scores"]["nwrfc"].loc["1-3"]
        assert int(row["n_pairs"]) == 5
        assert row["mae_cfs"] == pytest.approx(10.0)
        assert row["bias_cfs"] == pytest.approx(10.0)
        assert tuple(row["leads"]) == (1,)

    def test_other_models_scores_are_on_the_same_matched_cells_r10(self, fv):
        out = _summarize(fv, _two_models())
        row = out["lead_scores"]["resid_cast"].loc[1]
        assert int(row["n_pairs"]) == 5
        assert row["bias_cfs"] == pytest.approx(-20.0)
        assert row["mae_cfs"] == pytest.approx(20.0)

    def test_three_models_match_on_the_cells_all_three_have_r10(self, fv):
        # all three share day(5)..day(2) only -> 4 pairs each, below MIN_PAIRS = 5
        out = _summarize(fv, _three_models())
        for model in MODEL_ORDER:
            row = out["lead_scores"][model].loc[1]
            assert int(row["n_pairs"]) == 4, model
            assert not bool(row["sufficient"]), model
            assert pd.isna(row["mae_cfs"]), model

    def test_lead_and_bucket_scores_equal_the_4a_functions_of_the_matched_sample(self, fv):
        pairs = _three_models()
        out = _summarize(fv, pairs)
        matched = fv.matched_sample(pairs)
        for model in MODEL_ORDER:
            pd.testing.assert_frame_equal(out["lead_scores"][model],
                                          fv.lead_scores(matched[model]))
            pd.testing.assert_frame_equal(out["bucket_scores"][model],
                                          fv.bucket_scores(matched[model]))

    def test_matched_holds_the_matched_sample_of_the_input(self, fv):
        out = _summarize(fv, _two_models())
        want = {(day(k), 1) for k in (6, 5, 4, 3, 2)}
        assert _cells(out["matched"]["nwrfc"]) == want
        assert _cells(out["matched"]["resid_cast"]) == want


class TestMatchedCellCount:
    def test_n_matched_cells_counts_cells_every_model_has(self, fv):
        assert _summarize(fv, _two_models())["n_matched_cells"] == 5
        assert _summarize(fv, _three_models())["n_matched_cells"] == 4

    def test_n_matched_cells_is_zero_when_models_share_no_cell(self, fv):
        pairs = {"nwrfc": _pairs("nwrfc", [(day(k), 1, 10.0) for k in (6, 5)]),
                 "resid_cast": _pairs("resid_cast", [(day(k), 2, 5.0) for k in (6, 5)])}
        out = _summarize(fv, pairs)
        assert out["n_matched_cells"] == 0
        # each model still has its own-sample products
        assert len(out["error_grid"]["nwrfc"]) == 2
        assert len(out["error_grid"]["resid_cast"]) == 2

    def test_n_matched_cells_ignores_models_without_pairs(self, fv):
        out = _summarize(fv, {"nwrfc": _nwrfc_pairs(), "resid_cast": _resid_pairs(),
                              "ecmwf_mamba": _empty_pairs()})
        assert out["n_matched_cells"] == 5

    def test_n_matched_cells_counts_cells_not_pairs(self, fv):
        # two leads on the same valid date are two cells
        pairs = {"nwrfc": _pairs("nwrfc", [(day(3), 1, 1.0), (day(3), 2, 1.0), (day(2), 1, 1.0)]),
                 "resid_cast": _pairs("resid_cast", [(day(3), 1, 2.0), (day(3), 2, 2.0)])}
        assert _summarize(fv, pairs)["n_matched_cells"] == 2


# ---------------------------------------------------------------------------
# own (unmatched) pairs: error_grid, envelopes, coverage
# ---------------------------------------------------------------------------

class TestOwnSampleProducts:
    def test_error_grid_uses_each_models_own_unmatched_pairs(self, fv):
        out = _summarize(fv, _two_models())
        grid = out["error_grid"]["nwrfc"]
        assert len(grid) == 6                       # includes day(1), which is unmatched
        cfs_errors = sorted(float(e) for e in grid["error_cfs"])
        assert cfs_errors == pytest.approx([10.0] * 5 + [100.0])
        assert len(out["error_grid"]["resid_cast"]) == 5

    def test_error_grid_equals_4a_error_grid_of_own_pairs(self, fv):
        pairs = _three_models()
        out = _summarize(fv, pairs)
        for model in MODEL_ORDER:
            pd.testing.assert_frame_equal(out["error_grid"][model], fv.error_grid(pairs[model]))

    def test_envelopes_use_each_models_own_unmatched_pairs(self, fv):
        out = _summarize(fv, _two_models())
        env = out["envelopes"]["nwrfc"]
        dates = {_as_date(d) for d in env["valid_date"]}
        assert dates == {day(k) for k in (6, 5, 4, 3, 2, 1)}   # day(1) is unmatched
        last = env[[_as_date(d) == day(1) for d in env["valid_date"]]].iloc[0]
        assert last["max_cfs"] == pytest.approx(_observed()[day(1)] + 100.0)

    def test_envelopes_equal_4a_envelope_of_own_pairs(self, fv):
        pairs = _three_models()
        out = _summarize(fv, pairs)
        for model in MODEL_ORDER:
            pd.testing.assert_frame_equal(out["envelopes"][model], fv.envelope(pairs[model]))

    def test_coverage_uses_mambas_own_unmatched_pairs(self, fv):
        # mamba has 5 own pairs; only 4 are in the three-way matched sample
        out = _summarize(fv, _three_models())
        row = out["coverage"].loc["1-3"]
        assert int(row["n_pairs"]) == 5
        assert int(row["n_dates"]) == 5
        # every error is +30 cfs: observed = forecast - 30, inside q25-q75 (+-50)
        assert int(row["k_50"]) == 5
        assert int(row["k_90"]) == 5

    def test_coverage_equals_4a_coverage_of_mambas_own_pairs(self, fv):
        pairs = _three_models()
        pd.testing.assert_frame_equal(_summarize(fv, pairs)["coverage"],
                                      fv.coverage(pairs["ecmwf_mamba"]))

    def test_coverage_is_none_when_mamba_key_is_missing(self, fv):
        assert _summarize(fv, _two_models())["coverage"] is None

    def test_coverage_is_none_when_mamba_frame_is_empty(self, fv):
        pairs = dict(_two_models(), ecmwf_mamba=_empty_pairs())
        assert _summarize(fv, pairs)["coverage"] is None

    def test_lines_are_flattened_lines_of_the_input(self, fv):
        pairs = _three_models()
        out = _summarize(fv, pairs)
        want = fv.flattened_lines(pairs)
        assert set(out["lines"]) == set(MODEL_ORDER)
        for model in MODEL_ORDER:
            pd.testing.assert_frame_equal(out["lines"][model], want[model])


# ---------------------------------------------------------------------------
# models without pairs
# ---------------------------------------------------------------------------

class TestModelsWithoutPairs:
    @pytest.mark.parametrize("variant", ["empty_frame", "missing_key"])
    def test_model_without_pairs_appears_in_no_per_model_dict(self, fv, variant):
        pairs = _two_models()
        if variant == "empty_frame":
            pairs["ecmwf_mamba"] = _empty_pairs()
        out = _summarize(fv, pairs)
        for key in PER_MODEL_KEYS:
            assert "ecmwf_mamba" not in out[key], key
            assert set(out[key]) == {"nwrfc", "resid_cast"}, key

    def test_model_without_pairs_does_not_empty_the_others(self, fv):
        with_empty = _summarize(fv, dict(_two_models(), ecmwf_mamba=_empty_pairs()))
        without = _summarize(fv, _two_models())
        assert with_empty["n_matched_cells"] == without["n_matched_cells"] == 5
        for model in ("nwrfc", "resid_cast"):
            assert int(with_empty["lead_scores"][model].loc[1, "n_pairs"]) == 5
            pd.testing.assert_frame_equal(with_empty["lead_scores"][model],
                                          without["lead_scores"][model])
            pd.testing.assert_frame_equal(with_empty["bucket_scores"][model],
                                          without["bucket_scores"][model])

    def test_no_model_has_pairs_returns_an_empty_summary_without_raising(self, fv):
        # R24: "a gauge with none shows a plain message" -- the data side must
        # hand back an empty summary, not an exception.
        for pairs in ({}, {m: _empty_pairs() for m in MODEL_ORDER}):
            out = _summarize(fv, pairs)
            assert SUMMARY_KEYS <= set(out)
            assert out["models"] == []
            for key in PER_MODEL_KEYS:
                assert out[key] == {}, key
            assert out["coverage"] is None
            assert out["n_matched_cells"] == 0
            assert isinstance(out["skill_persistence"], pd.DataFrame)
            assert isinstance(out["skill_nwrfc"], pd.DataFrame)


# ---------------------------------------------------------------------------
# R24: a single model
# ---------------------------------------------------------------------------

class TestSingleModel:
    @pytest.mark.parametrize("model", MODEL_ORDER)
    def test_single_model_input_works_r24(self, fv, model):
        own = _three_models()[model]
        out = _summarize(fv, {model: own})
        assert out["models"] == [model]
        for key in PER_MODEL_KEYS:
            assert set(out[key]) == {model}, key
        assert len(out["error_grid"][model]) == len(own)
        assert isinstance(out["skill_persistence"], pd.DataFrame)
        assert isinstance(out["skill_nwrfc"], pd.DataFrame)

    def test_single_model_scores_are_its_own_scores_r24(self, fv):
        # SPEC QUESTION: with one model the "matched sample" is read as that
        # model's whole sample (nothing to match against), so n_matched_cells is
        # its number of cells and its scores are its own-sample scores.
        out = _summarize(fv, {"nwrfc": _nwrfc_pairs()})
        assert out["n_matched_cells"] == 6
        row = out["lead_scores"]["nwrfc"].loc[1]
        assert int(row["n_pairs"]) == 6
        assert row["mae_cfs"] == pytest.approx(25.0)

    def test_single_nwrfc_has_no_skill_against_itself_r24(self, fv):
        out = _summarize(fv, {"nwrfc": _nwrfc_pairs()})
        assert len(out["skill_nwrfc"]) == 0

    def test_single_non_mamba_model_has_no_coverage(self, fv):
        assert _summarize(fv, {"resid_cast": _resid_pairs()})["coverage"] is None

    def test_single_mamba_model_has_coverage(self, fv):
        out = _summarize(fv, {"ecmwf_mamba": _mamba_pairs()})
        assert int(out["coverage"].loc["1-3", "n_pairs"]) == 5


# ---------------------------------------------------------------------------
# skill frames, seed and determinism
# ---------------------------------------------------------------------------

class TestSkillAndDeterminism:
    def test_skill_frames_are_the_4a_skill_scores_frames(self, fv):
        pairs = _skill_case()
        out = _summarize(fv, pairs, n_boot=N_BOOT, seed=SEED)
        pd.testing.assert_frame_equal(
            out["skill_persistence"],
            fv.skill_scores(pairs, _observed(), "persistence", n_boot=N_BOOT, seed=SEED))
        pd.testing.assert_frame_equal(
            out["skill_nwrfc"],
            fv.skill_scores(pairs, _observed(), "nwrfc", n_boot=N_BOOT, seed=SEED))

    def test_skill_frames_have_the_4a_columns_and_real_rows(self, fv):
        out = _summarize(fv, _skill_case())
        for key in ("skill_persistence", "skill_nwrfc"):
            flat = out[key].reset_index()
            assert {"skill", "ci_low", "ci_high", "n_pairs", "n_dates", "status"} <= set(flat.columns)
            assert len(flat) > 0, key
        flat = out["skill_nwrfc"].reset_index()
        assert "nwrfc" not in set(flat["model"])          # no skill against itself
        assert "resid_cast" in set(flat["model"])
        # 12 valid dates >= MIN_SKILL_DATES, so the 1-3 bucket is actually scored
        scored = out["skill_persistence"].reset_index()
        scored = scored[scored["bucket"] == "1-3"]
        assert (scored["status"] != "insufficient").all()

    def test_same_seed_gives_identical_summaries(self, fv):
        a = _summarize(fv, _skill_case(), n_boot=N_BOOT, seed=SEED)
        b = _summarize(fv, _skill_case(), n_boot=N_BOOT, seed=SEED)
        assert a["models"] == b["models"]
        assert a["n_matched_cells"] == b["n_matched_cells"]
        pd.testing.assert_frame_equal(a["skill_persistence"], b["skill_persistence"])
        pd.testing.assert_frame_equal(a["skill_nwrfc"], b["skill_nwrfc"])
        for key in PER_MODEL_KEYS:
            assert set(a[key]) == set(b[key])
            for model in a[key]:
                pd.testing.assert_frame_equal(a[key][model], b[key][model])

    def test_seed_and_n_boot_are_passed_through_to_the_bootstrap(self, fv):
        pairs = _skill_case()
        for seed in (0, 1, 12345):                 # recorded seeds
            out = fv.summarize(pairs, _observed(), n_boot=25, seed=seed)
            pd.testing.assert_frame_equal(
                out["skill_persistence"],
                fv.skill_scores(pairs, _observed(), "persistence", n_boot=25, seed=seed))

    def test_n_boot_and_seed_are_keyword_only(self, fv):
        with pytest.raises(TypeError):
            fv.summarize(_two_models(), _observed(), N_BOOT, SEED)

    def test_defaults_are_usable_without_n_boot_or_seed(self, fv):
        out = fv.summarize(_two_models(), _observed())
        assert out["models"] == ["nwrfc", "resid_cast"]


# ---------------------------------------------------------------------------
# property: structure follows the cell sets, whatever they are
# ---------------------------------------------------------------------------

def test_property_matched_cells_and_model_keys_follow_the_input_cells(fv):
    """For arbitrary cell sets per model: `models` is exactly the non-empty models
    in canonical order, every per-model dict is keyed by them, n_matched_cells is
    the size of the intersection of their cell sets, and error_grid keeps each
    model's own row count. derandomize=True makes the run reproducible."""
    hypothesis = pytest.importorskip("hypothesis")
    from hypothesis import given, settings, strategies as st

    cell = st.tuples(st.integers(min_value=1, max_value=6), st.integers(min_value=1, max_value=3))
    cell_sets = st.fixed_dictionaries(
        {m: st.sets(cell, max_size=10) for m in MODEL_ORDER})

    @settings(max_examples=40, deadline=None, derandomize=True)
    @given(cell_sets)
    def check(sets):
        pairs = {m: _pairs(m, [(day(k), lead, 5.0 * k - lead) for k, lead in sorted(cells)],
                           quantiles=(m == "ecmwf_mamba"))
                 for m, cells in sets.items()}
        out = fv.summarize(pairs, _observed(), n_boot=5, seed=SEED)
        present = [m for m in MODEL_ORDER if sets[m]]
        assert out["models"] == present
        for key in PER_MODEL_KEYS:
            assert set(out[key]) == set(present), key
        common = set.intersection(*(sets[m] for m in present)) if present else set()
        assert out["n_matched_cells"] == len(common)
        for m in present:
            assert len(out["error_grid"][m]) == len(sets[m])
            assert int(out["lead_scores"][m]["n_pairs"].sum()) == len(common)
        assert (out["coverage"] is None) == (not sets["ecmwf_mamba"])

    check()
