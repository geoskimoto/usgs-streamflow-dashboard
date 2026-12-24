"""Recent forecast verification, pure module
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, R1-R20, section 4a).

Written BEFORE the implementation exists. Every test is expected to fail with
ModuleNotFoundError until usgs_dashboard/utils/forecast_verification.py lands.
The module is imported through the `fv` fixture (not at file top) so that a
missing module fails these tests one by one instead of aborting collection of
the whole suite.

Expected numbers are computed by hand from section 3 and stated in comments.
They are not copied from any implementation. Each test names the R-number(s)
it pins. `# SPEC QUESTION:` marks a place where the plan is ambiguous and the
test encodes the most defensible reading; the implementer must raise the
question with the test author, never edit the test.

READINGS OF SECTION 4a THE TESTS DEPEND ON
  * Date columns hold calendar dates; the helpers accept datetime.date or
    pandas Timestamps when reading results back.
  * A model/lead/bucket that has no pairs may be absent from a score frame or
    present with n_pairs == 0 / sufficient False; both are accepted.
  * skill_scores exposes `model` and `bucket` either as columns or as index
    levels with those names.
  * `share_below_q05` / `share_above_q95` are fractions of n_pairs (0..1).

Units: every flow in this file is cfs (daily mean), as the column names say.
"""
import json
import logging
import math
import os
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

LOGGER_NAME = "usgs_dashboard.utils.forecast_verification"
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

# Lead offsets as the plan defines them (section 3, Definitions). Hard-coded
# here on purpose: the tests must not read them back from the module.
OFFSET = {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}
QCOLS = ("q05_cfs", "q25_cfs", "q50_cfs", "q75_cfs", "q95_cfs")
REQUIRED_PAIR_COLUMNS = ["model", "issue_date", "valid_date", "lead",
                         "forecast_cfs", "observed_cfs"]

TODAY = date(2026, 12, 24)
SEEDS = list(range(10))          # recorded seeds for the seeded invariant tests


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


# ---------------------------------------------------------------------------
# helpers (test-side only)
# ---------------------------------------------------------------------------

def day(n):
    """Calendar date n days before TODAY (n=0 is the current local day)."""
    return TODAY - timedelta(days=n)


def _as_date(x):
    if isinstance(x, (pd.Timestamp, datetime)):
        return x.date()
    return x


def _obs(start, n, fn=lambda i: 1000.0 + i, drop=()):
    """Daily-mean observed cfs for n consecutive days from `start`, indexed by date."""
    dates = [start + timedelta(days=i) for i in range(n)]
    s = pd.Series([float(fn(i)) for i in range(n)], index=dates, dtype=float)
    return s.drop(list(drop)) if len(drop) else s


def _full_obs():
    """Observations for 40 days back through TODAY inclusive: day(k) -> 1040 - k."""
    return _obs(day(40), 41)


def _run(model, issue, lead_to_fc, shift=0, quantiles=None):
    """A run in the section-4a shape. valid = issue + (lead - offset) days (+shift)."""
    rows = []
    for lead, fc in lead_to_fc.items():
        row = {"lead": lead,
               "valid_date": issue + timedelta(days=lead - OFFSET[model] + shift),
               "forecast_cfs": float(fc)}
        if quantiles is not None:
            row.update(quantiles(lead, fc))
        rows.append(row)
    return {"issue_date": issue, "rows": rows}


def _pairs(model, cells):
    """Hand-built pairs frame. cells: (valid_date, lead, forecast_cfs, observed_cfs[, {q: v}])."""
    recs = []
    for c in cells:
        valid, lead, fc, ob = c[:4]
        rec = {"model": model,
               "issue_date": valid - timedelta(days=lead - OFFSET[model]),
               "valid_date": valid, "lead": int(lead),
               "forecast_cfs": float(fc), "observed_cfs": float(ob)}
        if len(c) > 4:
            rec.update(c[4])
        recs.append(rec)
    cols = REQUIRED_PAIR_COLUMNS + ([q for q in QCOLS if recs and q in recs[0]])
    return pd.DataFrame(recs, columns=cols)


def _cells(df):
    return {(_as_date(v), int(l)) for v, l in zip(df["valid_date"], df["lead"])}


def _by_cell(df):
    return {(_as_date(r.valid_date), int(r.lead)): r for r in df.itertuples()}


def _row(df, key):
    """Row of an index-keyed score frame, or None when the key is absent."""
    if key not in df.index:
        return None
    return df.loc[key]


def _no_score(row):
    """True when a lead/bucket with no pairs is absent or flagged not sufficient."""
    return row is None or (int(row["n_pairs"]) == 0 and not bool(row["sufficient"]))


def _skill_row(df, model, bucket):
    flat = df if {"model", "bucket"} <= set(df.columns) else df.reset_index()
    assert {"model", "bucket"} <= set(flat.columns), (
        "skill_scores must expose 'model' and 'bucket' as columns or named index levels")
    sel = flat[(flat["model"] == model) & (flat["bucket"] == bucket)]
    return sel.iloc[0] if len(sel) else None


def _warnings(caplog):
    return [r for r in caplog.records
            if r.name == LOGGER_NAME and r.levelno == logging.WARNING]


def _nan(x):
    return x is None or (isinstance(x, float) and math.isnan(x)) or pd.isna(x)


# ---------------------------------------------------------------------------
# constants (section 4a)
# ---------------------------------------------------------------------------

class TestConstants:
    def test_constants_match_section_4a(self, fv):
        assert tuple(fv.COMMON_LEADS) == (1, 2, 3, 4, 5, 6, 7, 8)                 # R2
        assert dict(fv.LEAD_OFFSET) == {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}
        assert tuple(tuple(b) for b in fv.LEAD_BUCKETS) == ((1, 3), (4, 8))      # R14
        assert fv.MIN_PAIRS == 5                                                 # R11
        assert fv.MIN_SKILL_DATES == 10                                          # R15
        assert fv.MIN_CALIBRATION_DATES == 30                                    # R16
        assert tuple(fv.QUANTILE_COLUMNS) == QCOLS


# ---------------------------------------------------------------------------
# build_pairs: R1-R4, R8, R9
# ---------------------------------------------------------------------------

class TestBuildPairsLeadOffsets:
    def test_r3_mamba_lead1_valid_on_issue_date_is_accepted(self, fv):
        # Mamba offset is 1: lead 1 valid on the issue date, lead 2 the day after...
        issue = day(5)
        run = _run("ecmwf_mamba", issue, {1: 500.0, 2: 510.0, 3: 520.0})
        assert run["rows"][0]["valid_date"] == issue
        pairs = fv.build_pairs("ecmwf_mamba", [run], _full_obs(), today=TODAY)
        # valid dates day(5), day(4), day(3) -> 3 pairs
        assert len(pairs) == 3
        assert _cells(pairs) == {(day(5), 1), (day(4), 2), (day(3), 3)}
        assert {_as_date(d) for d in pairs["issue_date"]} == {issue}

    def test_r3_mamba_run_off_by_one_day_is_rejected_whole_and_logged(self, fv, caplog):
        # Every row is one day late (lead 1 valid on issue+1, the NWRFC convention).
        bad = _run("ecmwf_mamba", day(8), {1: 500.0, 2: 510.0, 3: 520.0}, shift=1)
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs("ecmwf_mamba", [bad], _full_obs(), today=TODAY)
        assert len(pairs) == 0
        assert _warnings(caplog), "rejected run must be logged at WARNING"

    def test_r3_one_inconsistent_row_rejects_the_whole_run_not_just_that_row(self, fv, caplog):
        bad = _run("ecmwf_mamba", day(8), {1: 500.0, 2: 510.0, 3: 520.0})
        bad["rows"][1]["valid_date"] += timedelta(days=1)       # only lead 2 is wrong
        good = _run("ecmwf_mamba", day(4), {1: 700.0, 2: 710.0})
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs("ecmwf_mamba", [bad, good], _full_obs(), today=TODAY)
        # nothing from the bad run (not even its consistent leads 1 and 3); the
        # good run is untouched.
        assert {_as_date(d) for d in pairs["issue_date"]} == {day(4)}
        assert _cells(pairs) == {(day(4), 1), (day(3), 2)}
        assert _warnings(caplog)

    @pytest.mark.parametrize("model", ["nwrfc", "resid_cast"])
    def test_r3_offset_zero_sources_accept_lead1_valid_day_after_issue(self, fv, model):
        issue = day(6)
        run = _run(model, issue, {1: 300.0, 2: 310.0})
        assert run["rows"][0]["valid_date"] == issue + timedelta(days=1)
        pairs = fv.build_pairs(model, [run], _full_obs(), today=TODAY)
        assert _cells(pairs) == {(day(5), 1), (day(4), 2)}

    @pytest.mark.parametrize("model", ["nwrfc", "resid_cast"])
    @pytest.mark.parametrize("shift", [-1, 1])
    def test_r3_offset_zero_sources_reject_run_off_by_a_day_and_log(self, fv, caplog, model, shift):
        # shift=-1 is exactly Mamba's convention (lead 1 valid on the issue date).
        bad = _run(model, day(8), {1: 300.0, 2: 310.0, 3: 320.0}, shift=shift)
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs(model, [bad], _full_obs(), today=TODAY)
        assert len(pairs) == 0
        assert _warnings(caplog)

    def test_r3_same_run_is_valid_for_one_source_and_rejected_for_the_other(self, fv):
        # The offset is per source: the identical rows are a good Mamba run and a
        # bad NWRFC run.
        run = _run("ecmwf_mamba", day(6), {1: 1.0, 2: 2.0})
        assert len(fv.build_pairs("ecmwf_mamba", [run], _full_obs(), today=TODAY)) == 2
        assert len(fv.build_pairs("nwrfc", [run], _full_obs(), today=TODAY)) == 0


class TestBuildPairsLeadsAndWindow:
    def test_r2_lead_zero_and_leads_above_eight_never_become_pairs_nwrfc(self, fv):
        # issue day(12), leads 0..10 -> valid day(12)..day(2): all in the window and
        # all observed, so only the lead rule can remove anything.
        run = _run("nwrfc", day(12), {l: 100.0 + l for l in range(0, 11)})
        pairs = fv.build_pairs("nwrfc", [run], _full_obs(), today=TODAY)
        assert sorted(int(l) for l in pairs["lead"]) == [1, 2, 3, 4, 5, 6, 7, 8]

    def test_r2_mamba_leads_nine_to_fourteen_never_become_pairs(self, fv):
        # issue day(13), leads 1..14 -> valid day(13)..day(0). Leads 9..13 are valid
        # on observed days inside the window and must still be dropped.
        run = _run("ecmwf_mamba", day(13), {l: 100.0 + l for l in range(1, 15)})
        pairs = fv.build_pairs("ecmwf_mamba", [run], _full_obs(), today=TODAY)
        assert sorted(int(l) for l in pairs["lead"]) == [1, 2, 3, 4, 5, 6, 7, 8]

    def test_r1_r4_window_is_today_minus_14_through_today_minus_1(self, fv):
        # One lead-1 NWRFC run per valid date day(16)..day(0) and one for tomorrow.
        runs = [_run("nwrfc", day(k + 1), {1: 100.0 + k}) for k in range(-1, 17)]
        obs = _full_obs()                      # includes TODAY, day(15) and day(16)
        pairs = fv.build_pairs("nwrfc", runs, obs, today=TODAY)
        valid = sorted(_as_date(d) for d in pairs["valid_date"])
        # exactly the last 14 complete days: day(14) .. day(1)
        assert valid == [day(k) for k in range(14, 0, -1)]

    def test_r4_current_local_day_is_excluded_even_when_an_observation_exists(self, fv):
        obs = _full_obs()
        assert TODAY in obs.index              # provisional value for today exists
        run = _run("nwrfc", day(2), {1: 10.0, 2: 20.0})      # valid day(1), day(0)
        pairs = fv.build_pairs("nwrfc", [run], obs, today=TODAY)
        assert _cells(pairs) == {(day(1), 1)}

    def test_r1_window_days_argument_shortens_the_window(self, fv):
        runs = [_run("nwrfc", day(k + 1), {1: 100.0}) for k in range(0, 15)]
        pairs = fv.build_pairs("nwrfc", runs, _full_obs(), today=TODAY, window_days=7)
        assert sorted(_as_date(d) for d in pairs["valid_date"]) == [day(k) for k in range(7, 0, -1)]

    def test_r4_valid_date_without_observation_is_excluded_not_filled(self, fv):
        obs = _full_obs().drop([day(5)])       # gap on day(5)
        run = _run("nwrfc", day(8), {l: 50.0 * l for l in range(1, 6)})  # valid day(7)..day(3)
        pairs = fv.build_pairs("nwrfc", [run], obs, today=TODAY)
        assert _cells(pairs) == {(day(7), 1), (day(6), 2), (day(4), 4), (day(3), 5)}
        # the neighbours keep their own observations: day(k) -> 1040 - k
        got = {c: float(r.observed_cfs) for c, r in _by_cell(pairs).items()}
        assert got == {(day(7), 1): 1033.0, (day(6), 2): 1034.0,
                       (day(4), 4): 1036.0, (day(3), 5): 1037.0}

    def test_r4_nan_observation_counts_as_missing(self, fv):
        obs = _full_obs()
        obs[day(6)] = np.nan
        run = _run("nwrfc", day(8), {1: 1.0, 2: 2.0, 3: 3.0})   # valid day(7), day(6), day(5)
        pairs = fv.build_pairs("nwrfc", [run], obs, today=TODAY)
        assert _cells(pairs) == {(day(7), 1), (day(5), 3)}
        assert not pairs["observed_cfs"].isna().any()

    def test_r4_forecast_for_a_future_day_is_never_paired(self, fv):
        run = _run("nwrfc", day(1), {1: 5.0, 2: 6.0, 3: 7.0})   # valid TODAY, +1, +2
        pairs = fv.build_pairs("nwrfc", [run], _full_obs(), today=TODAY)
        assert len(pairs) == 0

    def test_r1_no_runs_gives_no_pairs(self, fv):
        assert len(fv.build_pairs("resid_cast", [], _full_obs(), today=TODAY)) == 0

    def test_r1_no_observations_gives_no_pairs(self, fv):
        run = _run("nwrfc", day(8), {1: 1.0, 2: 2.0})
        empty = pd.Series([], index=pd.Index([], dtype=object), dtype=float)
        assert len(fv.build_pairs("nwrfc", [run], empty, today=TODAY)) == 0


class TestBuildPairsColumnsAndExclusion:
    @pytest.mark.parametrize("model", ["nwrfc", "resid_cast", "ecmwf_mamba"])
    def test_r1_r9_columns_and_values_are_cfs_passed_through_unchanged(self, fv, model):
        issue = day(9)
        run = _run(model, issue, {1: 123.25, 2: 456.5})
        pairs = fv.build_pairs(model, [run], _full_obs(), today=TODAY)
        assert set(REQUIRED_PAIR_COLUMNS) <= set(pairs.columns)
        assert set(pairs["model"]) == {model}
        got = {int(r.lead): (float(r.forecast_cfs), float(r.observed_cfs),
                             _as_date(r.valid_date), _as_date(r.issue_date))
               for r in pairs.itertuples()}
        v1 = issue + timedelta(days=1 - OFFSET[model])
        v2 = issue + timedelta(days=2 - OFFSET[model])
        obs = _full_obs()
        assert got == {1: (123.25, float(obs[v1]), v1, issue),
                       2: (456.5, float(obs[v2]), v2, issue)}

    def test_r5_r16_quantile_columns_are_carried_when_present(self, fv):
        q = lambda lead, fc: {"q05_cfs": fc - 40, "q25_cfs": fc - 20, "q50_cfs": fc - 3,
                              "q75_cfs": fc + 20, "q95_cfs": fc + 40}
        run = _run("ecmwf_mamba", day(6), {1: 500.0, 2: 600.0}, quantiles=q)
        pairs = fv.build_pairs("ecmwf_mamba", [run], _full_obs(), today=TODAY)
        assert set(QCOLS) <= set(pairs.columns)
        r1 = _by_cell(pairs)[(day(6), 1)]
        assert (r1.forecast_cfs, r1.q05_cfs, r1.q25_cfs, r1.q50_cfs, r1.q75_cfs, r1.q95_cfs) == \
            (500.0, 460.0, 480.0, 497.0, 520.0, 540.0)
        # R5: the line/score value is the mean series, never q50
        assert (pairs["forecast_cfs"] != pairs["q50_cfs"]).all()

    def test_r8_exclude_issue_before_drops_earlier_issue_dates_only(self, fv):
        cutoff = date(2026, 12, 18)
        runs = [_run("nwrfc", date(2026, 12, d), {1: 10.0 * d, 2: 11.0 * d}) for d in (17, 18, 19)]
        obs = _full_obs()
        all_pairs = fv.build_pairs("nwrfc", runs, obs, today=TODAY)
        assert {_as_date(d) for d in all_pairs["issue_date"]} == {date(2026, 12, d) for d in (17, 18, 19)}
        kept = fv.build_pairs("nwrfc", runs, obs, today=TODAY, exclude_issue_before=cutoff)
        # "issue date before 2026-12-18" is excluded; the 18th itself stays.
        assert {_as_date(d) for d in kept["issue_date"]} == {date(2026, 12, 18), date(2026, 12, 19)}
        assert len(kept) == 4

    def test_r8_exclusion_is_by_issue_date_not_valid_date(self, fv):
        # issue 12-16 (before the cutoff), lead 5 valid 12-21 (after it): still excluded.
        run = _run("resid_cast", date(2026, 12, 16), {5: 77.0})
        kept = fv.build_pairs("resid_cast", [run], _full_obs(), today=TODAY,
                              exclude_issue_before=date(2026, 12, 18))
        assert len(kept) == 0


# ---------------------------------------------------------------------------
# normalisers on hand-built payloads: R5, R6, R7
# ---------------------------------------------------------------------------

def _nwrfc_body(run_date, lead_to_fc, shift=0, observed=999.0):
    leads = list(lead_to_fc)
    return {
        "run_date": [run_date.isoformat()] * len(leads),
        "lead_date": [(run_date + timedelta(days=l + shift)).isoformat() for l in leads],
        "lead_day": leads,
        "observed_cfs": [observed] * len(leads),
        "forecast_cfs": [float(lead_to_fc[l]) for l in leads],
    }


def _rc_entry(issued, lead_to_vals, correction="corrected", extra_variants=()):
    """ResidCast payload entry; lead_to_vals: lead -> (nwrfc_value_cfs, corrected_value_cfs)."""
    def variant(vals, name):
        return {"model_name": name, "residual_type": "composite", "is_general": False,
                "artifact_id": 1, "artifact_hash": "0" * 64,
                "issued_at": f"{issued.isoformat()}T00:00:00",
                "predictions": [{"lead_day": l,
                                 "lead_date": (issued + timedelta(days=l)).isoformat(),
                                 "nwrfc_value_cfs": float(n), "corrected_value_cfs": float(c)}
                                for l, (n, c) in vals.items()]}
    forecasts = [variant(lead_to_vals, "selection")]
    forecasts += [variant(v, f"other{i}") for i, v in enumerate(extra_variants)]
    return {"station": "TEST1", "run_id": 1, "run_status": "partial",
            "correction": correction, "forecasts": forecasts}


def _mamba_body(issue, issued_at, n_leads=3, is_current=True, window_start_utc_hour=7, base=1000.0):
    leads = []
    for l in range(1, n_leads + 1):
        m = base + 10.0 * l
        leads.append({"lead": l, "valid_date": (issue + timedelta(days=l - 1)).isoformat(),
                      "mean_cfs": m, "q05_cfs": m - 200, "q25_cfs": m - 100,
                      "q50_cfs": m - 25, "q75_cfs": m + 100, "q95_cfs": m + 200,
                      "n_members": 50, "quality_flags": [], "quality_severity": "informational"})
    return {"basin": {"basin_key": "hysets_test", "window_start_utc_hour": window_start_utc_hour},
            "run": {"issue_date": issue.isoformat(), "issued_at": issued_at,
                    "is_current": is_current, "status": "success",
                    "window_start_utc_hour": window_start_utc_hour},
            "units": "cfs", "status": "ok", "leads": leads}


def _rows_by_lead(run):
    return {int(r["lead"]): r for r in run["rows"]}


def _issue_dates(runs):
    return [_as_date(r["issue_date"]) for r in runs]


class TestNormalizeNwrfc:
    def test_parallel_arrays_become_runs_with_forecast_values(self, fv):
        body = _nwrfc_body(date(2026, 12, 20), {1: 111.0, 2: 222.0, 3: 333.0}, observed=5.0)
        runs = fv.normalize_nwrfc([body])
        assert _issue_dates(runs) == [date(2026, 12, 20)]
        rows = _rows_by_lead(runs[0])
        assert {l: (_as_date(r["valid_date"]), float(r["forecast_cfs"])) for l, r in rows.items()} == {
            1: (date(2026, 12, 21), 111.0), 2: (date(2026, 12, 22), 222.0),
            3: (date(2026, 12, 23), 333.0)}          # forecast_cfs, never observed_cfs (5.0)

    def test_error_bodies_are_skipped(self, fv):
        good = _nwrfc_body(date(2026, 12, 20), {1: 1.0})
        runs = fv.normalize_nwrfc([{"detail": "Not found."}, good, {}, {"error": "boom"}])
        assert _issue_dates(runs) == [date(2026, 12, 20)]

    def test_only_error_bodies_gives_no_runs(self, fv):
        assert list(fv.normalize_nwrfc([{"detail": "Not found."}])) == []
        assert list(fv.normalize_nwrfc([])) == []

    def test_runs_are_returned_newest_first(self, fv):
        bodies = [_nwrfc_body(date(2026, 12, d), {1: 1.0}) for d in (18, 20, 19)]
        assert _issue_dates(fv.normalize_nwrfc(bodies)) == [date(2026, 12, 20), date(2026, 12, 19),
                                                            date(2026, 12, 18)]

    def test_r3_stated_lead_is_kept_so_build_pairs_can_reject_a_misaligned_body(self, fv, caplog):
        # lead_day 1 is stated for a lead_date two days after the run date. The
        # normaliser must not "repair" the lead from the dates.
        bad = _nwrfc_body(day(8), {1: 1.0, 2: 2.0}, shift=1)
        good = _nwrfc_body(day(5), {1: 3.0, 2: 4.0})
        runs = fv.normalize_nwrfc([bad, good])
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs("nwrfc", runs, _full_obs(), today=TODAY)
        assert {_as_date(d) for d in pairs["issue_date"]} == {day(5)}
        assert _warnings(caplog)


class TestNormalizeResidCast:
    def test_corrected_run_uses_issued_at_date_and_corrected_value(self, fv):
        entry = _rc_entry(date(2026, 12, 20), {0: (100.0, 101.0), 1: (200.0, 212.0), 2: (300.0, 323.0)})
        runs = fv.normalize_resid_cast([entry])
        assert _issue_dates(runs) == [date(2026, 12, 20)]
        rows = _rows_by_lead(runs[0])
        # value is corrected_value_cfs (212, 323), not nwrfc_value_cfs (200, 300)
        assert (_as_date(rows[1]["valid_date"]), float(rows[1]["forecast_cfs"])) == (date(2026, 12, 21), 212.0)
        assert (_as_date(rows[2]["valid_date"]), float(rows[2]["forecast_cfs"])) == (date(2026, 12, 22), 323.0)

    @pytest.mark.parametrize("correction", ["uncorrected", "raw", "none", "", None])
    def test_r7_run_that_is_not_corrected_yields_no_run(self, fv, correction):
        bad = _rc_entry(date(2026, 12, 21), {1: (1.0, 2.0)}, correction=correction)
        good = _rc_entry(date(2026, 12, 20), {1: (3.0, 4.0)})
        assert _issue_dates(fv.normalize_resid_cast([bad, good])) == [date(2026, 12, 20)]
        assert list(fv.normalize_resid_cast([bad])) == []

    def test_r7_uncorrected_run_contributes_no_pairs_for_its_issue_date(self, fv):
        bad = _rc_entry(day(6), {1: (1.0, 2.0), 2: (1.0, 2.0)}, correction="uncorrected")
        good = _rc_entry(day(5), {1: (3.0, 4.0)})
        pairs = fv.build_pairs("resid_cast", fv.normalize_resid_cast([bad, good]),
                               _full_obs(), today=TODAY)
        assert {_as_date(d) for d in pairs["issue_date"]} == {day(5)}

    def test_value_comes_from_the_first_forecast_variant(self, fv):
        # Plan Q5: the variant the service's selection mode serves is first; others ignored.
        entry = _rc_entry(date(2026, 12, 20), {1: (200.0, 212.0)},
                          extra_variants=[{1: (200.0, 9999.0)}])
        runs = fv.normalize_resid_cast([entry])
        assert len(runs) == 1
        assert float(_rows_by_lead(runs[0])[1]["forecast_cfs"]) == 212.0

    def test_runs_are_returned_newest_first(self, fv):
        payload = [_rc_entry(date(2026, 12, d), {1: (1.0, 2.0)}) for d in (18, 20, 19)]
        assert _issue_dates(fv.normalize_resid_cast(payload)) == [
            date(2026, 12, 20), date(2026, 12, 19), date(2026, 12, 18)]

    def test_empty_payload_gives_no_runs(self, fv):
        assert list(fv.normalize_resid_cast([])) == []


class TestNormalizeMamba:
    def test_r5_value_is_mean_cfs_not_q50_and_quantiles_are_carried(self, fv):
        body = _mamba_body(date(2026, 12, 20), "2026-12-20T11:12:09Z")
        runs = fv.normalize_mamba([body])
        assert _issue_dates(runs) == [date(2026, 12, 20)]
        rows = _rows_by_lead(runs[0])
        # lead 2: mean 1020, q50 995 (deliberately different)
        r2 = rows[2]
        assert _as_date(r2["valid_date"]) == date(2026, 12, 21)
        assert float(r2["forecast_cfs"]) == 1020.0
        assert float(r2["forecast_cfs"]) != float(r2["q50_cfs"])
        assert [float(r2[q]) for q in QCOLS] == [820.0, 920.0, 995.0, 1120.0, 1220.0]

    def test_r6_non_current_run_yields_no_run(self, fv):
        old = _mamba_body(date(2026, 12, 20), "2026-12-20T11:00:00Z", is_current=False)
        cur = _mamba_body(date(2026, 12, 19), "2026-12-19T11:00:00Z")
        assert _issue_dates(fv.normalize_mamba([old, cur])) == [date(2026, 12, 19)]

    def test_r6_only_the_current_run_of_an_issue_date_is_used(self, fv):
        superseded = _mamba_body(date(2026, 12, 20), "2026-12-20T09:00:00Z", is_current=False, base=5000.0)
        current = _mamba_body(date(2026, 12, 20), "2026-12-20T11:00:00Z", base=1000.0)
        runs = fv.normalize_mamba([superseded, current])
        assert _issue_dates(runs) == [date(2026, 12, 20)]
        assert float(_rows_by_lead(runs[0])[1]["forecast_cfs"]) == 1010.0

    def test_r6_late_reissue_yields_no_run(self, fv):
        # issue date 12-14, issued 2026-12-15T14:04:57Z. Local = UTC - 7 h = 12-15 07:04:57,
        # which is not the issue date -> late re-issue -> no run.
        late = _mamba_body(date(2026, 12, 14), "2026-12-15T14:04:57Z")
        assert list(fv.normalize_mamba([late])) == []

    def test_r6_local_date_uses_window_start_utc_hour_not_the_utc_date(self, fv):
        # 2026-12-15T03:00Z is still 12-14 20:00 local (UTC-7): the UTC date differs
        # from the issue date but the local date does not -> accepted.
        ok = _mamba_body(date(2026, 12, 14), "2026-12-15T03:00:00Z", window_start_utc_hour=7)
        assert _issue_dates(fv.normalize_mamba([ok])) == [date(2026, 12, 14)]

    def test_r6_window_start_utc_hour_decides_the_boundary(self, fv):
        # 2026-12-15T07:30Z: minus 7 h -> 12-15 00:30 (late); minus 8 h -> 12-14 23:30 (on time).
        late = _mamba_body(date(2026, 12, 14), "2026-12-15T07:30:00Z", window_start_utc_hour=7)
        on_time = _mamba_body(date(2026, 12, 14), "2026-12-15T07:30:00Z", window_start_utc_hour=8)
        assert list(fv.normalize_mamba([late])) == []
        assert _issue_dates(fv.normalize_mamba([on_time])) == [date(2026, 12, 14)]

    def test_r6_late_or_superseded_run_contributes_no_pairs(self, fv):
        late = _mamba_body(day(9), f"{day(8).isoformat()}T14:00:00Z")
        old = _mamba_body(day(7), f"{day(7).isoformat()}T11:00:00Z", is_current=False)
        good = _mamba_body(day(5), f"{day(5).isoformat()}T11:00:00Z")
        pairs = fv.build_pairs("ecmwf_mamba", fv.normalize_mamba([late, old, good]),
                               _full_obs(), today=TODAY)
        assert {_as_date(d) for d in pairs["issue_date"]} == {day(5)}
        assert _cells(pairs) == {(day(5), 1), (day(4), 2), (day(3), 3)}

    def test_runs_are_returned_newest_first(self, fv):
        bodies = [_mamba_body(date(2026, 12, d), f"2026-12-{d}T11:00:00Z") for d in (18, 20, 19)]
        assert _issue_dates(fv.normalize_mamba(bodies)) == [
            date(2026, 12, 20), date(2026, 12, 19), date(2026, 12, 18)]


# ---------------------------------------------------------------------------
# matched sample: R10
# ---------------------------------------------------------------------------

D1, D2, D3 = day(3), day(2), day(1)


class TestMatchedSample:
    def test_r10_keeps_only_cells_every_model_has(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 10, 100), (D1, 2, 20, 100), (D2, 1, 30, 200)])
        b = _pairs("resid_cast", [(D1, 1, 11, 100), (D2, 1, 31, 200), (D2, 2, 41, 200)])
        out = fv.matched_sample({"nwrfc": a, "resid_cast": b})
        common = {(D1, 1), (D2, 1)}
        assert _cells(out["nwrfc"]) == common
        assert _cells(out["resid_cast"]) == common
        # each model keeps its own forecasts on the shared cells
        assert {c: float(r.forecast_cfs) for c, r in _by_cell(out["nwrfc"]).items()} == {
            (D1, 1): 10.0, (D2, 1): 30.0}
        assert {c: float(r.forecast_cfs) for c, r in _by_cell(out["resid_cast"]).items()} == {
            (D1, 1): 11.0, (D2, 1): 31.0}

    def test_r10_three_models_use_the_three_way_intersection(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 1, 9), (D2, 1, 1, 9), (D3, 1, 1, 9)])
        b = _pairs("resid_cast", [(D1, 1, 2, 9), (D2, 1, 2, 9)])
        c = _pairs("ecmwf_mamba", [(D2, 1, 3, 9), (D3, 1, 3, 9)])
        out = fv.matched_sample({"nwrfc": a, "resid_cast": b, "ecmwf_mamba": c})
        for m in ("nwrfc", "resid_cast", "ecmwf_mamba"):
            assert _cells(out[m]) == {(D2, 1)}

    def test_r10_same_valid_date_at_a_different_lead_is_not_a_match(self, fv):
        # a cell is (valid date, lead): same date, different lead -> no common cell
        a = _pairs("nwrfc", [(D1, 1, 1, 9)])
        b = _pairs("resid_cast", [(D1, 2, 2, 9)])
        out = fv.matched_sample({"nwrfc": a, "resid_cast": b})
        assert len(out["nwrfc"]) == 0 and len(out["resid_cast"]) == 0

    def test_r10_model_with_no_pairs_does_not_empty_the_others(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 10, 100), (D2, 1, 30, 200)])
        b = _pairs("resid_cast", [(D1, 1, 11, 100), (D2, 2, 41, 200)])
        empty = _pairs("ecmwf_mamba", [])
        out = fv.matched_sample({"nwrfc": a, "resid_cast": b, "ecmwf_mamba": empty})
        assert _cells(out["nwrfc"]) == {(D1, 1)}
        assert _cells(out["resid_cast"]) == {(D1, 1)}
        assert "ecmwf_mamba" not in out or len(out["ecmwf_mamba"]) == 0

    def test_r10_none_for_a_missing_model_is_ignored(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 10, 100), (D2, 1, 30, 200)])
        out = fv.matched_sample({"nwrfc": a, "resid_cast": None})
        assert _cells(out["nwrfc"]) == {(D1, 1), (D2, 1)}

    def test_r10_single_model_is_returned_whole(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 10, 100), (D1, 2, 20, 100), (D2, 1, 30, 200)])
        out = fv.matched_sample({"nwrfc": a})
        assert _cells(out["nwrfc"]) == _cells(a)

    def test_r10_does_not_mutate_its_input(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 10, 100), (D1, 2, 20, 100)])
        b = _pairs("resid_cast", [(D1, 1, 11, 100)])
        a_before, b_before = a.copy(deep=True), b.copy(deep=True)
        fv.matched_sample({"nwrfc": a, "resid_cast": b})
        pd.testing.assert_frame_equal(a, a_before)
        pd.testing.assert_frame_equal(b, b_before)


# ---------------------------------------------------------------------------
# per-lead scores: R11, R13
# ---------------------------------------------------------------------------

def _lead_cells(lead, errors, observed=None, first_day=14):
    """One pair per valid date day(first_day), day(first_day-1), ... with f = o + error."""
    observed = observed if observed is not None else [100.0] * len(errors)
    return [(day(first_day - i), lead, o + e, o) for i, (e, o) in enumerate(zip(errors, observed))]


class TestLeadScores:
    def test_r13_bias_pbias_mae_rmse_hand_computed(self, fv):
        # lead 1: errors (f - o) = +10, -20, +30, -40, +50 ; observed 100,100,100,100,1100
        #   bias  = (10-20+30-40+50)/5            = 6
        #   pbias = 100 * 30 / 1500               = 2.0   (NOT the mean of per-pair
        #           percent errors, which is (10-20+30-40+4.545)/5 = -3.09)
        #   MAE   = (10+20+30+40+50)/5            = 30
        #   RMSE  = sqrt((100+400+900+1600+2500)/5) = sqrt(1100) = 33.1662479
        # lead 2: five pairs all -7 -> bias -7, MAE 7, RMSE 7, pbias = 100*(-35)/500 = -7
        cells = _lead_cells(1, [10, -20, 30, -40, 50], [100, 100, 100, 100, 1100])
        cells += _lead_cells(2, [-7] * 5)
        s = fv.lead_scores(_pairs("nwrfc", cells))
        r1, r2 = s.loc[1], s.loc[2]
        assert (int(r1["n_pairs"]), int(r1["n_dates"]), bool(r1["sufficient"])) == (5, 5, True)
        assert r1["bias_cfs"] == pytest.approx(6.0)
        assert r1["pbias_pct"] == pytest.approx(2.0)
        assert r1["mae_cfs"] == pytest.approx(30.0)
        assert r1["rmse_cfs"] == pytest.approx(math.sqrt(1100.0))
        assert r2["bias_cfs"] == pytest.approx(-7.0)
        assert r2["mae_cfs"] == pytest.approx(7.0)
        assert r2["rmse_cfs"] == pytest.approx(7.0)
        assert r2["pbias_pct"] == pytest.approx(-7.0)

    def test_r13_has_the_columns_of_section_4a(self, fv):
        s = fv.lead_scores(_pairs("nwrfc", _lead_cells(1, [1, 2, 3, 4, 5])))
        assert {"n_pairs", "n_dates", "bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs",
                "sufficient"} <= set(s.columns)

    def test_r13_percent_bias_is_positive_for_over_forecast_negative_for_under(self, fv):
        over = fv.lead_scores(_pairs("nwrfc", _lead_cells(1, [50] * 5)))       # f=150, o=100
        under = fv.lead_scores(_pairs("nwrfc", _lead_cells(1, [-25] * 5)))     # f=75,  o=100
        assert over.loc[1, "pbias_pct"] == pytest.approx(50.0)
        assert over.loc[1, "bias_cfs"] == pytest.approx(50.0)
        assert under.loc[1, "pbias_pct"] == pytest.approx(-25.0)
        assert under.loc[1, "bias_cfs"] == pytest.approx(-25.0)

    def test_r13_percent_bias_is_nan_when_sum_of_observed_is_zero(self, fv):
        # o = 0 on all five dates, f = 10: bias/MAE/RMSE are all 10, pbias is "n/a".
        s = fv.lead_scores(_pairs("nwrfc", _lead_cells(1, [10] * 5, [0.0] * 5)))
        r = s.loc[1]
        assert bool(r["sufficient"]) is True
        assert _nan(r["pbias_pct"])
        assert r["bias_cfs"] == pytest.approx(10.0)
        assert r["mae_cfs"] == pytest.approx(10.0)
        assert r["rmse_cfs"] == pytest.approx(10.0)

    def test_r13_percent_bias_is_nan_when_sum_of_observed_is_negative(self, fv):
        # o = -10 (reverse flow), f = 0: the formula would give -100; the plan says n/a.
        s = fv.lead_scores(_pairs("nwrfc", _lead_cells(1, [10] * 5, [-10.0] * 5)))
        assert _nan(s.loc[1, "pbias_pct"])
        assert s.loc[1, "bias_cfs"] == pytest.approx(10.0)

    def test_r11_four_pairs_is_insufficient_and_metrics_are_nan(self, fv):
        cells = _lead_cells(1, [10, 20, 30, 40]) + _lead_cells(2, [10, 20, 30, 40, 50])
        s = fv.lead_scores(_pairs("nwrfc", cells))
        r1, r2 = s.loc[1], s.loc[2]
        assert int(r1["n_pairs"]) == 4 and int(r1["n_dates"]) == 4
        assert bool(r1["sufficient"]) is False
        for col in ("bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs"):
            assert _nan(r1[col]), col
        # exactly five pairs is enough: MAE = (10+20+30+40+50)/5 = 30
        assert int(r2["n_pairs"]) == 5 and bool(r2["sufficient"]) is True
        assert r2["mae_cfs"] == pytest.approx(30.0)

    def test_r11_n_dates_counts_distinct_valid_dates(self, fv):
        s = fv.lead_scores(_pairs("nwrfc", _lead_cells(3, [1] * 7)))
        assert (int(s.loc[3, "n_pairs"]), int(s.loc[3, "n_dates"])) == (7, 7)

    def test_r2_r13_index_is_leads_within_one_to_eight_and_empty_leads_have_no_score(self, fv):
        s = fv.lead_scores(_pairs("nwrfc", _lead_cells(4, [1] * 5)))
        assert set(int(l) for l in s.index) <= set(range(1, 9))
        assert 4 in s.index
        for lead in (1, 2, 3, 5, 6, 7, 8):
            assert _no_score(_row(s, lead)), lead

    def test_r13_empty_pairs_scores_nothing(self, fv):
        s = fv.lead_scores(_pairs("nwrfc", []))
        for lead in range(1, 9):
            assert _no_score(_row(s, lead))


# ---------------------------------------------------------------------------
# bucket scores: R11, R14
# ---------------------------------------------------------------------------

class TestBucketScores:
    def _unequal(self):
        # lead 1: 10 pairs, error +10 each ; lead 2: 5 pairs, error -40 each
        return _pairs("nwrfc", _lead_cells(1, [10] * 10) + _lead_cells(2, [-40] * 5))

    def test_r14_leads_are_weighted_equally_not_by_pair_count(self, fv):
        # per-lead: MAE 10 and 40, MSE 100 and 1600, bias +10 and -40
        #   equal-weight (R14): MAE (10+40)/2 = 25 ; RMSE sqrt((100+1600)/2) = sqrt(850)
        #                       = 29.1548 ; bias (10-40)/2 = -15
        #   pooled (wrong):     MAE 300/15 = 20 ; RMSE sqrt(9000/15) = 24.49 ; bias -6.67
        #   mean of per-lead RMSE (also wrong) = 25
        b = fv.bucket_scores(self._unequal())
        r = b.loc["1-3"]
        assert r["mae_cfs"] == pytest.approx(25.0)
        assert r["rmse_cfs"] == pytest.approx(math.sqrt(850.0))
        assert r["bias_cfs"] == pytest.approx(-15.0)

    def test_r11_r14_bucket_reports_leads_pairs_and_distinct_dates(self, fv):
        r = fv.bucket_scores(self._unequal()).loc["1-3"]
        assert tuple(int(l) for l in r["leads"]) == (1, 2)      # lead 3 has no pairs
        assert int(r["n_pairs"]) == 15
        assert int(r["n_dates"]) == 10        # lead 2's five dates are among lead 1's ten
        assert bool(r["sufficient"]) is True

    def test_r14_bucket_without_pairs_has_no_score(self, fv):
        b = fv.bucket_scores(self._unequal())
        r = _row(b, "4-8")
        assert _no_score(r)
        if r is not None:
            assert tuple(r["leads"]) == ()
            assert _nan(r["mae_cfs"])

    def test_r14_second_bucket_lists_only_leads_that_have_pairs(self, fv):
        # lead 4: errors +6 x5 ; lead 6: errors -2 x5 ; lead 7: +100 x5
        #   MAE (6+2+100)/3 = 36 ; bias (6-2+100)/3 = 34.6667 ;
        #   RMSE sqrt((36+4+10000)/3) = sqrt(3346.6667) = 57.8504
        cells = _lead_cells(4, [6] * 5) + _lead_cells(6, [-2] * 5) + _lead_cells(7, [100] * 5)
        r = fv.bucket_scores(_pairs("resid_cast", cells)).loc["4-8"]
        assert tuple(int(l) for l in r["leads"]) == (4, 6, 7)
        assert r["mae_cfs"] == pytest.approx(36.0)
        assert r["bias_cfs"] == pytest.approx(104.0 / 3.0)
        assert r["rmse_cfs"] == pytest.approx(math.sqrt(10040.0 / 3.0))
        assert int(r["n_pairs"]) == 15 and int(r["n_dates"]) == 5

    def test_r14_leads_do_not_leak_between_buckets(self, fv):
        # lead 3 (bucket 1-3) error 10 ; lead 4 (bucket 4-8) error 1000
        cells = _lead_cells(3, [10] * 5) + _lead_cells(4, [1000] * 5)
        b = fv.bucket_scores(_pairs("nwrfc", cells))
        assert b.loc["1-3", "mae_cfs"] == pytest.approx(10.0)
        assert b.loc["4-8", "mae_cfs"] == pytest.approx(1000.0)
        assert tuple(b.loc["1-3", "leads"]) == (3,)
        assert tuple(b.loc["4-8", "leads"]) == (4,)

    def test_r11_bucket_with_fewer_than_five_pairs_is_insufficient(self, fv):
        # 2 + 2 = 4 pairs in bucket 1-3
        cells = _lead_cells(1, [10, 10]) + _lead_cells(2, [20, 20])
        r = fv.bucket_scores(_pairs("nwrfc", cells)).loc["1-3"]
        assert int(r["n_pairs"]) == 4
        assert bool(r["sufficient"]) is False
        for col in ("bias_cfs", "mae_cfs", "rmse_cfs"):
            assert _nan(r[col]), col

    def test_r11_r14_bucket_sufficiency_counts_the_buckets_pairs(self, fv):
        # SPEC QUESTION: R11 gates "a score with fewer than 5 pairs" and 4a leaves out
        # of a bucket only "a lead with no pairs". Reading used here: the bucket is
        # sufficient when the bucket as a whole has >= 5 pairs, and a lead with 1-4
        # pairs still enters the equal-weight mean with its own MAE.
        #   lead 1: 3 pairs, error 10 ; lead 2: 3 pairs, error 30 -> n=6, MAE (10+30)/2 = 20
        cells = _lead_cells(1, [10] * 3) + _lead_cells(2, [30] * 3)
        r = fv.bucket_scores(_pairs("nwrfc", cells)).loc["1-3"]
        assert int(r["n_pairs"]) == 6
        assert bool(r["sufficient"]) is True
        assert tuple(int(l) for l in r["leads"]) == (1, 2)
        assert r["mae_cfs"] == pytest.approx(20.0)

    def test_r14_custom_buckets_argument(self, fv):
        # one bucket 1-8 over the unequal case: MAE (10+40)/2 = 25
        b = fv.bucket_scores(self._unequal(), buckets=((1, 8),))
        assert list(b.index) == ["1-8"]
        assert b.loc["1-8", "mae_cfs"] == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# R12: scores come from pairs, never from the flattened line
# ---------------------------------------------------------------------------

class TestScoresComeFromPairs:
    def _case(self):
        # six valid dates; lead 1 forecasts o+50, lead 2 forecasts o-50.
        # The flattened line (mean over leads) equals the observation on every date.
        cells = []
        for i in range(6):
            o = 1000.0 + 100.0 * i
            cells += [(day(6 - i), 1, o + 50.0, o), (day(6 - i), 2, o - 50.0, o)]
        return _pairs("resid_cast", cells)

    def test_r12_flattened_line_has_zero_error_on_every_valid_date(self, fv):
        pairs = self._case()
        line = fv.flattened_lines({"resid_cast": pairs})["resid_cast"]
        obs = {_as_date(v): o for v, o in zip(pairs["valid_date"], pairs["observed_cfs"])}
        assert len(line) == 6
        for r in line.itertuples():
            assert r.mean_cfs == pytest.approx(obs[_as_date(r.valid_date)])
            assert int(r.n_leads) == 2

    def test_r12_per_lead_mae_is_fifty_although_the_line_is_perfect(self, fv):
        s = fv.lead_scores(self._case())
        assert s.loc[1, "mae_cfs"] == pytest.approx(50.0)
        assert s.loc[2, "mae_cfs"] == pytest.approx(50.0)
        assert s.loc[1, "bias_cfs"] == pytest.approx(50.0)
        assert s.loc[2, "bias_cfs"] == pytest.approx(-50.0)
        assert s.loc[1, "rmse_cfs"] == pytest.approx(50.0)

    def test_r12_bucket_mae_is_fifty_although_the_line_is_perfect(self, fv):
        r = fv.bucket_scores(self._case()).loc["1-3"]
        assert r["mae_cfs"] == pytest.approx(50.0)     # a line-based score would be 0
        assert r["rmse_cfs"] == pytest.approx(50.0)
        assert r["bias_cfs"] == pytest.approx(0.0)     # (+50 - 50)/2


# ---------------------------------------------------------------------------
# persistence reference: R15
# ---------------------------------------------------------------------------

class TestPersistenceValues:
    @pytest.mark.parametrize("model, days_before_issue", [
        ("nwrfc", 1),        # lead-1 valid = issue+1 ; minus 2 days = issue-1
        ("resid_cast", 1),   # same offset as NWRFC
        ("ecmwf_mamba", 2),  # lead-1 valid = issue    ; minus 2 days = issue-2
    ])
    def test_r15_reference_date_arithmetic_per_model(self, fv, model, days_before_issue):
        obs = _full_obs()                                  # day(k) -> 1040 - k
        pairs = _pairs(model, [(day(5), 1, 0, 0), (day(5), 3, 0, 0), (day(2), 8, 0, 0)])
        pv = fv.persistence_values(pairs, obs)
        expected = [float(obs[_as_date(i) - timedelta(days=days_before_issue)])
                    for i in pairs["issue_date"]]
        assert list(pv.index) == list(pairs.index)
        assert [float(x) for x in pv] == expected

    def test_r15_literal_dates_nwrfc_and_mamba(self, fv):
        obs = _full_obs()
        # NWRFC issued 12-18: lead-1 valid 12-19, reference day 12-17 = day(7) -> 1033
        n = _pairs("nwrfc", [(date(2026, 12, 21), 3, 0, 0)])
        assert _as_date(n["issue_date"].iloc[0]) == date(2026, 12, 18)
        assert float(fv.persistence_values(n, obs).iloc[0]) == 1033.0
        # Mamba issued 12-18: lead-1 valid 12-18, reference day 12-16 = day(8) -> 1032
        m = _pairs("ecmwf_mamba", [(date(2026, 12, 20), 3, 0, 0)])
        assert _as_date(m["issue_date"].iloc[0]) == date(2026, 12, 18)
        assert float(fv.persistence_values(m, obs).iloc[0]) == 1032.0

    def test_r15_reference_is_held_flat_across_the_leads_of_a_run(self, fv):
        obs = _full_obs()
        issue = day(10)
        pairs = _pairs("nwrfc", [(issue + timedelta(days=l), l, 0, 0) for l in range(1, 9)])
        pv = fv.persistence_values(pairs, obs)
        assert set(float(x) for x in pv) == {float(obs[day(11)])}

    def test_r15_reference_is_identical_for_every_model_on_the_same_cell(self, fv):
        obs = _full_obs()
        cells = [(day(k), l, 0, 0) for k in (1, 4, 7) for l in (1, 2, 5, 8)]
        got = {m: [float(x) for x in fv.persistence_values(_pairs(m, cells), obs)]
               for m in ("nwrfc", "resid_cast", "ecmwf_mamba")}
        assert got["nwrfc"] == got["resid_cast"] == got["ecmwf_mamba"]
        # cell (valid v, lead L) -> observation on v - L - 1
        assert got["nwrfc"] == [float(obs[day(k) - timedelta(days=l + 1)])
                                for k in (1, 4, 7) for l in (1, 2, 5, 8)]

    def test_r15_reference_never_uses_data_from_the_issue_date_or_later(self, fv):
        # No-leakage check: obs is strictly increasing in time (1040 - k), so a
        # reference value below obs[issue_date] proves it is from an earlier day.
        obs = _full_obs()
        for model in ("nwrfc", "resid_cast", "ecmwf_mamba"):
            pairs = _pairs(model, [(day(k), l, 0, 0) for k in (1, 5) for l in (1, 4, 8)])
            pv = fv.persistence_values(pairs, obs)
            for ref, issue in zip(pv, pairs["issue_date"]):
                assert float(ref) < float(obs[_as_date(issue)])

    def test_r15_missing_reference_observation_is_nan_not_a_neighbouring_day(self, fv):
        obs = _full_obs().drop([day(6)])
        pairs = _pairs("nwrfc", [(day(4), 1, 0, 0),     # issue day(5) -> reference day(6): missing
                                 (day(3), 1, 0, 0)])    # issue day(4) -> reference day(5): 1035
        pv = fv.persistence_values(pairs, obs)
        assert _nan(pv.iloc[0])
        assert float(pv.iloc[1]) == 1035.0

    def test_r15_result_is_aligned_to_a_non_default_index(self, fv):
        obs = _full_obs()
        pairs = _pairs("nwrfc", [(day(4), 1, 0, 0), (day(3), 1, 0, 0), (day(2), 1, 0, 0)])
        pairs.index = [7, 3, 11]
        pv = fv.persistence_values(pairs, obs)
        assert list(pv.index) == [7, 3, 11]
        assert [float(x) for x in pv] == [1034.0, 1035.0, 1036.0]   # day(6), day(5), day(4)


# ---------------------------------------------------------------------------
# skill: R15
# ---------------------------------------------------------------------------

BASE = day(40)


def _ramp(d):
    """Observed cfs rising 10 cfs per day: the persistence error for a cell at
    lead L is exactly 10 * (L + 1) cfs (reference day is valid - L - 1)."""
    return 100.0 + 10.0 * (d - BASE).days


def _ramp_obs(drop=()):
    return _obs(BASE, 41, fn=lambda i: 100.0 + 10.0 * i, drop=drop)


def _ramp_pairs(model, lead_to_error, n_dates=12, per_date_error=None, last=1):
    """Pairs on valid dates day(last + n_dates - 1) .. day(last), f = ramp + error.
    lead_to_error: lead -> constant error, or lead -> function(i) of the date index."""
    cells = []
    for i in range(n_dates):
        v = day(last + n_dates - 1 - i)
        for lead, err in lead_to_error.items():
            e = err(i) if callable(err) else err
            if e is None:
                continue
            cells.append((v, lead, _ramp(v) + e, _ramp(v)))
    return _pairs(model, cells)


class TestSkillScores:
    def test_r15_skill_formula_against_persistence(self, fv):
        # 12 valid dates, leads 1 and 2 on every date.
        #   model errors: lead 1 +5, lead 2 -15 -> bucket MAE (5+15)/2 = 10
        #   persistence errors: lead 1 20, lead 2 30 -> bucket MAE 25
        #   skill = 1 - 10/25 = 0.6 ; identical in every date resample, so the
        #   interval is degenerate at 0.6 and does not span 0 -> "ok".
        pairs = _ramp_pairs("nwrfc", {1: 5.0, 2: -15.0})
        out = fv.skill_scores({"nwrfc": pairs}, _ramp_obs(), "persistence", n_boot=200, seed=0)
        r = _skill_row(out, "nwrfc", "1-3")
        assert r["skill"] == pytest.approx(0.6)
        assert r["ci_low"] == pytest.approx(0.6)
        assert r["ci_high"] == pytest.approx(0.6)
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (24, 12)
        assert r["status"] == "ok"

    def test_r15_skill_has_the_columns_of_section_4a(self, fv):
        out = fv.skill_scores({"nwrfc": _ramp_pairs("nwrfc", {1: 5.0})}, _ramp_obs(),
                              "persistence", n_boot=50, seed=0)
        flat = out if {"model", "bucket"} <= set(out.columns) else out.reset_index()
        assert {"model", "bucket", "skill", "ci_low", "ci_high", "n_pairs", "n_dates",
                "status"} <= set(flat.columns)
        assert set(flat["status"]) <= {"ok", "not_distinguishable", "insufficient"}

    def test_r15_negative_skill_when_worse_than_persistence(self, fv):
        # lead 1 only: model error 60, persistence error 20 -> skill = 1 - 60/20 = -2
        pairs = _ramp_pairs("resid_cast", {1: 60.0})
        r = _skill_row(fv.skill_scores({"resid_cast": pairs}, _ramp_obs(), "persistence",
                                       n_boot=200, seed=0), "resid_cast", "1-3")
        assert r["skill"] == pytest.approx(-2.0)
        assert r["ci_high"] == pytest.approx(-2.0)
        assert r["status"] == "ok"            # clearly worse: the interval does not span 0

    def test_r15_skill_uses_the_mamba_offset_for_persistence(self, fv):
        # Same cells as an NWRFC frame -> same persistence -> same skill (R15 "identical
        # for every model"). Model error 5 at lead 1 -> 1 - 5/20 = 0.75.
        pairs = _ramp_pairs("ecmwf_mamba", {1: 5.0})
        r = _skill_row(fv.skill_scores({"ecmwf_mamba": pairs}, _ramp_obs(), "persistence",
                                       n_boot=100, seed=0), "ecmwf_mamba", "1-3")
        assert r["skill"] == pytest.approx(0.75)

    def test_r15_buckets_are_scored_separately(self, fv):
        # lead 1: error 5 vs persistence 20 -> 0.75 ; lead 4: error 25 vs persistence 50 -> 0.5
        pairs = _ramp_pairs("nwrfc", {1: 5.0, 4: 25.0})
        out = fv.skill_scores({"nwrfc": pairs}, _ramp_obs(), "persistence", n_boot=100, seed=0)
        assert _skill_row(out, "nwrfc", "1-3")["skill"] == pytest.approx(0.75)
        assert _skill_row(out, "nwrfc", "4-8")["skill"] == pytest.approx(0.5)

    def test_r15_nine_valid_dates_is_insufficient_ten_is_not(self, fv):
        nine = fv.skill_scores({"nwrfc": _ramp_pairs("nwrfc", {1: 5.0}, n_dates=9)},
                               _ramp_obs(), "persistence", n_boot=100, seed=0)
        ten = fv.skill_scores({"nwrfc": _ramp_pairs("nwrfc", {1: 5.0}, n_dates=10)},
                              _ramp_obs(), "persistence", n_boot=100, seed=0)
        r9, r10 = _skill_row(nine, "nwrfc", "1-3"), _skill_row(ten, "nwrfc", "1-3")
        assert r9["status"] == "insufficient"
        assert int(r9["n_dates"]) == 9
        assert r10["status"] == "ok"
        assert int(r10["n_dates"]) == 10
        assert r10["skill"] == pytest.approx(0.75)

    def test_r15_distinct_valid_dates_are_counted_not_pairs(self, fv):
        # 9 dates x 3 leads = 27 pairs but only 9 distinct valid dates -> insufficient
        pairs = _ramp_pairs("nwrfc", {1: 5.0, 2: 5.0, 3: 5.0}, n_dates=9)
        r = _skill_row(fv.skill_scores({"nwrfc": pairs}, _ramp_obs(), "persistence",
                                       n_boot=100, seed=0), "nwrfc", "1-3")
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (27, 9)
        assert r["status"] == "insufficient"

    def test_r15_reference_mae_zero_is_insufficient_persistence(self, fv):
        # Constant river: persistence is perfect (MAE 0) -> skill undefined.
        flat_obs = _obs(BASE, 41, fn=lambda i: 500.0)
        cells = [(day(k), 1, 510.0, 500.0) for k in range(12, 0, -1)]
        out = fv.skill_scores({"nwrfc": _pairs("nwrfc", cells)}, flat_obs, "persistence",
                              n_boot=100, seed=0)
        r = _skill_row(out, "nwrfc", "1-3")
        assert r["status"] == "insufficient"
        assert not np.isfinite(r["skill"]) or _nan(r["skill"])
        assert not (isinstance(r["skill"], float) and math.isinf(r["skill"]))

    def test_r15_reference_mae_zero_is_insufficient_nwrfc(self, fv):
        nwrfc = _ramp_pairs("nwrfc", {1: 0.0})           # NWRFC exactly right
        rc = _ramp_pairs("resid_cast", {1: 5.0})
        out = fv.skill_scores({"nwrfc": nwrfc, "resid_cast": rc}, _ramp_obs(), "nwrfc",
                              n_boot=100, seed=0)
        assert _skill_row(out, "resid_cast", "1-3")["status"] == "insufficient"

    def _mixed(self):
        # lead 1, 12 dates. Model error 5 on ten dates and 80 on two (i = 3 and 8).
        #   MAE = (10*5 + 2*80)/12 = 17.5 ; persistence MAE 20 -> skill = 0.125
        # Resampling dates: with k bad dates drawn, skill = 0.75 - 0.3125 k. k = 0 has
        # probability (10/12)^12 = 0.11 and k >= 4 has 0.13, so the 5th and 95th
        # percentiles sit near -0.5 and +0.75: the interval spans 0.
        return _ramp_pairs("nwrfc", {1: lambda i: 80.0 if i in (3, 8) else 5.0})

    def test_r15_not_distinguishable_when_the_interval_spans_zero(self, fv):
        out = fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence",
                              n_boot=1000, seed=0)
        r = _skill_row(out, "nwrfc", "1-3")
        assert r["skill"] == pytest.approx(0.125)
        assert r["ci_low"] < 0.0 < r["ci_high"]
        assert r["status"] == "not_distinguishable"

    def test_r15_interval_is_ordered_and_within_the_reachable_range(self, fv):
        r = _skill_row(fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence",
                                       n_boot=500, seed=3), "nwrfc", "1-3")
        # reachable skills: all-bad resample 1 - 80/20 = -3 ; all-good 1 - 5/20 = 0.75
        assert -3.0 - 1e-9 <= r["ci_low"] <= r["ci_high"] <= 0.75 + 1e-9

    def test_r15_bootstrap_is_deterministic_for_a_fixed_seed(self, fv):
        kw = dict(n_boot=300, seed=0)
        a = fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence", **kw)
        b = fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence", **kw)
        pd.testing.assert_frame_equal(a, b)

    def test_r15_default_seed_is_fixed_so_repeat_calls_agree(self, fv):
        a = fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence")
        b = fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence")
        pd.testing.assert_frame_equal(a, b)

    def test_r15_point_skill_does_not_depend_on_the_seed(self, fv):
        # skill is 1 - MAE_model/MAE_reference from the R14 means, not a bootstrap mean
        rows = [_skill_row(fv.skill_scores({"nwrfc": self._mixed()}, _ramp_obs(), "persistence",
                                           n_boot=100, seed=s), "nwrfc", "1-3") for s in (0, 1, 2)]
        assert [r["skill"] for r in rows] == [pytest.approx(0.125)] * 3

    def test_r15_bootstrap_keeps_all_leads_of_a_date_together(self, fv):
        # Each date's two leads cancel exactly against persistence:
        #   even dates: lead 1 error 0  (ref 20), lead 2 error 60 (ref 30)
        #   odd  dates: lead 1 error 40 (ref 20), lead 2 error 0  (ref 30)
        # Resampling whole dates with k even dates out of 12 gives
        #   MAE_model = (40(12-k)/12 + 60k/12)/2, between 20 and 30, vs reference 25
        #   -> skill between -0.2 and +0.2.
        # Resampling pairs (or leads) independently could reach skill 1.0 (all-zero
        # errors) or -1.0, so the bound below only holds for a date-block bootstrap.
        pairs = _ramp_pairs("nwrfc", {1: lambda i: 0.0 if i % 2 == 0 else 40.0,
                                      2: lambda i: 60.0 if i % 2 == 0 else 0.0})
        r = _skill_row(fv.skill_scores({"nwrfc": pairs}, _ramp_obs(), "persistence",
                                       n_boot=1000, seed=0), "nwrfc", "1-3")
        # point value: lead MAEs 20 and 30 -> 25 vs 25 -> skill 0
        assert r["skill"] == pytest.approx(0.0)
        assert -0.2 - 1e-9 <= r["ci_low"] <= r["ci_high"] <= 0.2 + 1e-9

    def test_r15_missing_persistence_observation_drops_the_cell_for_all_models(self, fv):
        # Lead 1, valid dates day(12)..day(1); reference day for valid v is v - 2.
        # Observations on day(14) and day(13) are missing -> cells day(12), day(11)
        # are dropped for BOTH models, leaving 10 dates.
        #   nwrfc errors: 1000 on the two dropped dates, 5 elsewhere  -> 1 - 5/20  = 0.75
        #   mamba errors: 1000 on the two dropped dates, 10 elsewhere -> 1 - 10/20 = 0.5
        # Any substitution of another day for the missing reference would keep the
        # 1000-cfs cells and give a hugely negative skill.
        obs = _ramp_obs(drop=[day(14), day(13)])
        nw = _ramp_pairs("nwrfc", {1: lambda i: 1000.0 if i < 2 else 5.0})
        mb = _ramp_pairs("ecmwf_mamba", {1: lambda i: 1000.0 if i < 2 else 10.0})
        out = fv.skill_scores({"nwrfc": nw, "ecmwf_mamba": mb}, obs, "persistence",
                              n_boot=100, seed=0)
        rn, rm = _skill_row(out, "nwrfc", "1-3"), _skill_row(out, "ecmwf_mamba", "1-3")
        assert (int(rn["n_pairs"]), int(rn["n_dates"])) == (10, 10)
        assert (int(rm["n_pairs"]), int(rm["n_dates"])) == (10, 10)
        assert rn["skill"] == pytest.approx(0.75)
        assert rm["skill"] == pytest.approx(0.5)
        assert rn["status"] == "ok" and rm["status"] == "ok"

    def test_r15_dropped_persistence_cells_count_towards_the_ten_date_minimum(self, fv):
        # three reference days missing -> 9 usable dates -> insufficient for both models
        obs = _ramp_obs(drop=[day(14), day(13), day(12)])
        nw = _ramp_pairs("nwrfc", {1: 5.0})
        mb = _ramp_pairs("ecmwf_mamba", {1: 10.0})
        out = fv.skill_scores({"nwrfc": nw, "ecmwf_mamba": mb}, obs, "persistence",
                              n_boot=100, seed=0)
        for m in ("nwrfc", "ecmwf_mamba"):
            r = _skill_row(out, m, "1-3")
            assert r["status"] == "insufficient", m
            assert int(r["n_dates"]) == 9, m

    def test_r15_skill_against_nwrfc_and_nwrfc_has_no_row(self, fv):
        # lead 1: NWRFC error 20, ResidCast error -5 -> 1 - 5/20 = 0.75 ;
        #         Mamba error 60 -> 1 - 60/20 = -2
        models = {"nwrfc": _ramp_pairs("nwrfc", {1: 20.0}),
                  "resid_cast": _ramp_pairs("resid_cast", {1: -5.0}),
                  "ecmwf_mamba": _ramp_pairs("ecmwf_mamba", {1: 60.0})}
        out = fv.skill_scores(models, _ramp_obs(), "nwrfc", n_boot=100, seed=0)
        rc, mb = _skill_row(out, "resid_cast", "1-3"), _skill_row(out, "ecmwf_mamba", "1-3")
        assert rc["skill"] == pytest.approx(0.75)
        assert mb["skill"] == pytest.approx(-2.0)
        assert rc["status"] == "ok" and mb["status"] == "ok"
        assert (int(rc["n_pairs"]), int(rc["n_dates"])) == (12, 12)
        assert _skill_row(out, "nwrfc", "1-3") is None
        assert _skill_row(out, "nwrfc", "4-8") is None

    def test_r10_r15_skill_is_computed_on_the_matched_sample(self, fv):
        # ResidCast also has lead-2 cells (error 1000) that NWRFC lacks. They are not
        # in the matched sample, so skill stays 1 - 5/20 = 0.75 on 12 pairs.
        models = {"nwrfc": _ramp_pairs("nwrfc", {1: 20.0}),
                  "resid_cast": _ramp_pairs("resid_cast", {1: -5.0, 2: 1000.0})}
        r = _skill_row(fv.skill_scores(models, _ramp_obs(), "nwrfc", n_boot=100, seed=0),
                       "resid_cast", "1-3")
        assert r["skill"] == pytest.approx(0.75)
        assert int(r["n_pairs"]) == 12

    def test_r10_r15_persistence_skill_is_matched_across_models(self, fv):
        # NWRFC has 12 dates, ResidCast only the last 10. NWRFC's two extra dates carry
        # a 1000-cfs error; matched -> both scored on 10 dates: 1 - 5/20 = 0.75.
        nw = _ramp_pairs("nwrfc", {1: lambda i: 1000.0 if i < 2 else 5.0})
        rc = _ramp_pairs("resid_cast", {1: 10.0}, n_dates=10)
        out = fv.skill_scores({"nwrfc": nw, "resid_cast": rc}, _ramp_obs(), "persistence",
                              n_boot=100, seed=0)
        rn, rr = _skill_row(out, "nwrfc", "1-3"), _skill_row(out, "resid_cast", "1-3")
        assert rn["skill"] == pytest.approx(0.75) and int(rn["n_dates"]) == 10
        assert rr["skill"] == pytest.approx(0.5) and int(rr["n_dates"]) == 10

    def test_r14_r15_skill_uses_equal_weight_lead_means(self, fv):
        # lead 1 on 12 dates, lead 2 on the last 6 only.
        #   ResidCast errors: lead 1 10, lead 2 40 -> equal-weight MAE 25 (pooled 20)
        #   NWRFC errors:     20 at both leads     -> 20
        #   skill = 1 - 25/20 = -0.25   (pooled would give 0)
        lead2 = lambda e: (lambda i: e if i >= 6 else None)
        models = {"nwrfc": _ramp_pairs("nwrfc", {1: 20.0, 2: lead2(20.0)}),
                  "resid_cast": _ramp_pairs("resid_cast", {1: 10.0, 2: lead2(40.0)})}
        r = _skill_row(fv.skill_scores(models, _ramp_obs(), "nwrfc", n_boot=100, seed=0),
                       "resid_cast", "1-3")
        assert r["skill"] == pytest.approx(-0.25)
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (18, 12)

    def test_r15_skill_is_zero_when_forecasts_equal_the_nwrfc_reference(self, fv):
        err = lambda i: 7.0 * (i + 1) * (-1) ** i          # varied, non-zero errors
        models = {"nwrfc": _ramp_pairs("nwrfc", {1: err, 2: err}),
                  "resid_cast": _ramp_pairs("resid_cast", {1: err, 2: err})}
        r = _skill_row(fv.skill_scores(models, _ramp_obs(), "nwrfc", n_boot=100, seed=0),
                       "resid_cast", "1-3")
        assert r["skill"] == pytest.approx(0.0, abs=1e-12)
        assert r["status"] != "insufficient"

    def test_r15_skill_is_zero_when_forecasts_equal_persistence(self, fv):
        # forecast = ramp - 10 (L + 1) is exactly the persistence value at lead L
        pairs = _ramp_pairs("nwrfc", {1: -20.0, 2: -30.0, 3: -40.0})
        r = _skill_row(fv.skill_scores({"nwrfc": pairs}, _ramp_obs(), "persistence",
                                       n_boot=100, seed=0), "nwrfc", "1-3")
        assert r["skill"] == pytest.approx(0.0, abs=1e-12)

    def test_r15_r24_nwrfc_reference_without_nwrfc_pairs_gives_no_usable_skill(self, fv):
        # SPEC QUESTION: 4a does not say what skill_scores(reference="nwrfc") returns
        # when NWRFC has no pairs. Reading used: it does not raise (R24: a gauge
        # without NWRFC still renders) and no row claims a usable skill.
        rc = _ramp_pairs("resid_cast", {1: 5.0})
        for models in ({"resid_cast": rc}, {"resid_cast": rc, "nwrfc": _pairs("nwrfc", [])}):
            out = fv.skill_scores(models, _ramp_obs(), "nwrfc", n_boot=50, seed=0)
            r = _skill_row(out, "resid_cast", "1-3") if len(out) else None
            assert r is None or r["status"] == "insufficient"

    def test_r15_empty_model_does_not_empty_the_others(self, fv):
        models = {"nwrfc": _ramp_pairs("nwrfc", {1: 5.0}), "ecmwf_mamba": _pairs("ecmwf_mamba", [])}
        out = fv.skill_scores(models, _ramp_obs(), "persistence", n_boot=50, seed=0)
        assert _skill_row(out, "nwrfc", "1-3")["skill"] == pytest.approx(0.75)


# ---------------------------------------------------------------------------
# Mamba coverage: R16
# ---------------------------------------------------------------------------

def _q(q05, q25, q50, q75, q95):
    return {"q05_cfs": float(q05), "q25_cfs": float(q25), "q50_cfs": float(q50),
            "q75_cfs": float(q75), "q95_cfs": float(q95)}


class TestCoverage:
    # lead 1, ten dates, fixed quantiles 80/90/100/110/120. Observed:
    #   95, 100, 105, 108  -> inside q25-q75 (and q05-q95)       4
    #   85, 115, 118       -> inside q05-q95 only                 3
    #   70                 -> below q05                           1
    #   130, 140           -> above q95                           2
    OBS = [95, 100, 105, 108, 85, 115, 118, 70, 130, 140]

    def _lead1(self):
        return [(day(10 - i), 1, 105.0, o, _q(80, 90, 100, 110, 120)) for i, o in enumerate(self.OBS)]

    def test_r16_counts_and_tail_shares_hand_computed(self, fv):
        c = fv.coverage(_pairs("ecmwf_mamba", self._lead1()))
        r = c.loc["1-3"]
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (10, 10)
        assert int(r["k_50"]) == 4
        assert int(r["k_90"]) == 7
        # SPEC QUESTION: "shares" are read as fractions of n_pairs (0..1), not percent.
        assert r["share_below_q05"] == pytest.approx(0.1)
        assert r["share_above_q95"] == pytest.approx(0.2)
        assert bool(r["enough_dates"]) is False

    def test_r16_k_of_n_pairs_over_d_dates_when_a_bucket_has_several_leads(self, fv):
        # add lead 2 on the same ten dates with quantiles centred on the observation
        # (o-20, o-10, o, o+10, o+20): all ten inside both intervals.
        #   bucket 1-3: n = 20 pairs over d = 10 dates ; k_50 = 4+10 = 14 ; k_90 = 7+10 = 17
        #   below q05 = 1/20 = 0.05 ; above q95 = 2/20 = 0.10
        cells = self._lead1() + [(day(10 - i), 2, o + 1.0, o, _q(o - 20, o - 10, o, o + 10, o + 20))
                                 for i, o in enumerate(self.OBS)]
        r = fv.coverage(_pairs("ecmwf_mamba", cells)).loc["1-3"]
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (20, 10)
        assert (int(r["k_50"]), int(r["k_90"])) == (14, 17)
        assert r["share_below_q05"] == pytest.approx(0.05)
        assert r["share_above_q95"] == pytest.approx(0.10)

    def test_r16_buckets_are_counted_separately(self, fv):
        # lead 5 (bucket 4-8): six dates, all observed 200 with quantiles 80..120 -> all above q95
        cells = self._lead1() + [(day(6 - i), 5, 105.0, 200.0, _q(80, 90, 100, 110, 120))
                                 for i in range(6)]
        c = fv.coverage(_pairs("ecmwf_mamba", cells))
        assert (int(c.loc["1-3", "k_50"]), int(c.loc["1-3", "k_90"])) == (4, 7)
        r = c.loc["4-8"]
        assert (int(r["n_pairs"]), int(r["k_50"]), int(r["k_90"])) == (6, 0, 0)
        assert r["share_above_q95"] == pytest.approx(1.0)
        assert r["share_below_q05"] == pytest.approx(0.0)

    def test_r5_r16_coverage_uses_quantiles_not_the_mean_forecast(self, fv):
        # forecast_cfs (the mean) is far outside the band on every row; the observation
        # is inside the quantiles -> full coverage regardless of the mean.
        cells = [(day(6 - i), 1, 9999.0, 100.0, _q(80, 90, 100, 110, 120)) for i in range(6)]
        r = fv.coverage(_pairs("ecmwf_mamba", cells)).loc["1-3"]
        assert (int(r["k_50"]), int(r["k_90"]), int(r["n_pairs"])) == (6, 6, 6)

    @pytest.mark.parametrize("n_dates, expected", [(29, False), (30, True), (31, True)])
    def test_r16_enough_dates_needs_thirty_distinct_valid_dates(self, fv, n_dates, expected):
        start = date(2026, 10, 1)
        cells = [(start + timedelta(days=i), 5, 105.0, 100.0, _q(80, 90, 100, 110, 120))
                 for i in range(n_dates)]
        r = fv.coverage(_pairs("ecmwf_mamba", cells)).loc["4-8"]
        assert int(r["n_dates"]) == n_dates
        assert bool(r["enough_dates"]) is expected

    def test_r16_enough_dates_counts_dates_not_pairs(self, fv):
        # 10 dates x 3 leads = 30 pairs but only 10 distinct valid dates -> not enough
        cells = [(day(10 - i), l, 105.0, 100.0, _q(80, 90, 100, 110, 120))
                 for i in range(10) for l in (1, 2, 3)]
        r = fv.coverage(_pairs("ecmwf_mamba", cells)).loc["1-3"]
        assert (int(r["n_pairs"]), int(r["n_dates"])) == (30, 10)
        assert bool(r["enough_dates"]) is False


# ---------------------------------------------------------------------------
# error grid: R17
# ---------------------------------------------------------------------------

def _grid_cell(grid, issue, lead):
    sel = grid[[(_as_date(i) == issue and int(l) == lead)
                for i, l in zip(grid["issue_date"], grid["lead"])]]
    return sel


class TestErrorGrid:
    def _pairs(self):
        return _pairs("nwrfc", [
            (day(5), 1, 150.0, 100.0),    # +50 %  , +50 cfs     issue day(6)
            (day(4), 2, 50.0, 200.0),     # -75 %  , -150 cfs    issue day(6)
            (day(4), 1, 700.0, 200.0),    # +250 % , +500 cfs    issue day(5)  (not clamped here)
            (day(3), 1, 10.0, 0.0),       # observed 0  -> pct NaN, +10 cfs     issue day(4)
            (day(2), 1, 5.0, -5.0),       # observed <0 -> pct NaN, +10 cfs     issue day(3)
        ])

    def test_r17_signed_percent_error_and_cfs_error(self, fv):
        g = fv.error_grid(self._pairs())
        assert {"issue_date", "lead", "pct_error", "error_cfs"} <= set(g.columns)
        a = _grid_cell(g, day(6), 1).iloc[0]
        b = _grid_cell(g, day(6), 2).iloc[0]
        assert a["pct_error"] == pytest.approx(50.0) and a["error_cfs"] == pytest.approx(50.0)
        assert b["pct_error"] == pytest.approx(-75.0) and b["error_cfs"] == pytest.approx(-150.0)

    def test_r17_percent_error_is_not_clamped_in_the_data(self, fv):
        c = _grid_cell(fv.error_grid(self._pairs()), day(5), 1).iloc[0]
        assert c["pct_error"] == pytest.approx(250.0)       # clamping to +/-100 is display only
        assert c["error_cfs"] == pytest.approx(500.0)

    @pytest.mark.parametrize("issue", [day(4), day(3)])
    def test_r17_observed_zero_or_negative_gives_nan_percent_never_zero_or_inf(self, fv, issue):
        sel = _grid_cell(fv.error_grid(self._pairs()), issue, 1)
        assert len(sel) <= 1
        if len(sel):
            assert _nan(sel.iloc[0]["pct_error"])
            # SPEC QUESTION: 4a makes only pct_error NaN for observed <= 0; the cfs error
            # (f - o = +10) is read as still reported for the hover.
            assert sel.iloc[0]["error_cfs"] == pytest.approx(10.0)

    def test_r17_cell_without_a_pair_is_empty_not_zero(self, fv):
        g = fv.error_grid(self._pairs())
        sel = _grid_cell(g, day(6), 3)            # no pair for issue day(6), lead 3
        assert len(sel) == 0 or (_nan(sel.iloc[0]["pct_error"]) and _nan(sel.iloc[0]["error_cfs"]))
        assert np.isfinite(g["pct_error"].dropna()).all()

    def test_r17_one_row_per_pair_cell(self, fv):
        g = fv.error_grid(self._pairs())
        keys = [(_as_date(i), int(l)) for i, l in zip(g["issue_date"], g["lead"])]
        assert len(keys) == len(set(keys))
        assert {(day(6), 1), (day(6), 2), (day(5), 1)} <= set(keys)


# ---------------------------------------------------------------------------
# overlay data: R18, R19, R20 (and R2 end to end)
# ---------------------------------------------------------------------------

def _line(df):
    return {_as_date(r.valid_date): (float(r.mean_cfs), int(r.n_leads)) for r in df.itertuples()}


class TestFlattenedLines:
    def test_r18_r20_mean_uses_only_leads_common_to_all_models_per_valid_date(self, fv):
        # date D1: A has leads 1,2,3 (10, 20, 60) ; B has leads 2,3,4 (100, 200, 400)
        #          common leads 2,3 -> A mean (20+60)/2 = 40 ; B mean (100+200)/2 = 150 ; n_leads 2
        # date D2: A has leads 1,2 (5, 7) ; B has leads 1,2 (50, 70) -> means 6 and 60 ; n_leads 2
        a = _pairs("nwrfc", [(D1, 1, 10, 0), (D1, 2, 20, 0), (D1, 3, 60, 0), (D2, 1, 5, 0), (D2, 2, 7, 0)])
        b = _pairs("resid_cast", [(D1, 2, 100, 0), (D1, 3, 200, 0), (D1, 4, 400, 0),
                                  (D2, 1, 50, 0), (D2, 2, 70, 0)])
        out = fv.flattened_lines({"nwrfc": a, "resid_cast": b})
        assert {"valid_date", "mean_cfs", "n_leads"} <= set(out["nwrfc"].columns)
        assert _line(out["nwrfc"]) == {D1: (40.0, 2), D2: (6.0, 2)}
        assert _line(out["resid_cast"]) == {D1: (150.0, 2), D2: (60.0, 2)}

    def test_r18_common_leads_are_decided_per_valid_date(self, fv):
        # D1: common lead is 1 only ; D2: common lead is 2 only
        a = _pairs("nwrfc", [(D1, 1, 10, 0), (D1, 2, 30, 0), (D2, 2, 8, 0), (D2, 3, 100, 0)])
        b = _pairs("ecmwf_mamba", [(D1, 1, 11, 0), (D2, 1, 500, 0), (D2, 2, 9, 0)])
        out = fv.flattened_lines({"nwrfc": a, "ecmwf_mamba": b})
        assert _line(out["nwrfc"]) == {D1: (10.0, 1), D2: (8.0, 1)}
        assert _line(out["ecmwf_mamba"]) == {D1: (11.0, 1), D2: (9.0, 1)}

    def test_r18_three_models_use_the_three_way_common_leads(self, fv):
        a = _pairs("nwrfc", [(D1, 1, 1, 0), (D1, 2, 3, 0), (D1, 3, 5, 0)])
        b = _pairs("resid_cast", [(D1, 2, 30, 0), (D1, 3, 50, 0)])
        c = _pairs("ecmwf_mamba", [(D1, 1, 100, 0), (D1, 3, 500, 0)])
        out = fv.flattened_lines({"nwrfc": a, "resid_cast": b, "ecmwf_mamba": c})
        assert _line(out["nwrfc"]) == {D1: (5.0, 1)}
        assert _line(out["resid_cast"]) == {D1: (50.0, 1)}
        assert _line(out["ecmwf_mamba"]) == {D1: (500.0, 1)}

    def test_r18_valid_date_with_no_common_lead_has_no_point(self, fv):
        # SPEC QUESTION: a valid date where the models share no lead is read as having
        # no point on the line (row absent, or NaN mean with n_leads 0), never a mean
        # over each model's own leads.
        a = _pairs("nwrfc", [(D1, 1, 10, 0), (D2, 1, 20, 0)])
        b = _pairs("resid_cast", [(D1, 1, 11, 0), (D2, 2, 21, 0)])
        out = fv.flattened_lines({"nwrfc": a, "resid_cast": b})
        for m, expect in (("nwrfc", 10.0), ("resid_cast", 11.0)):
            pts = {_as_date(r.valid_date): r for r in out[m].itertuples()}
            assert pts[D1].mean_cfs == pytest.approx(expect)
            assert D2 not in pts or (_nan(pts[D2].mean_cfs) and int(pts[D2].n_leads) == 0)

    def test_r18_r20_single_model_uses_all_of_its_leads(self, fv):
        a = _pairs("ecmwf_mamba", [(D1, 1, 10, 0), (D1, 2, 20, 0), (D1, 5, 60, 0), (D2, 8, 4, 0)])
        out = fv.flattened_lines({"ecmwf_mamba": a})
        assert _line(out["ecmwf_mamba"]) == {D1: (30.0, 3), D2: (4.0, 1)}

    def test_r18_model_with_no_pairs_does_not_blank_the_other_lines(self, fv):
        # SPEC QUESTION: R18 says "every drawn model"; a model with no pairs draws no
        # line, so it is read as not constraining the common leads (same rule 4a states
        # for matched_sample).
        a = _pairs("nwrfc", [(D1, 1, 10, 0), (D1, 2, 20, 0)])
        out = fv.flattened_lines({"nwrfc": a, "resid_cast": _pairs("resid_cast", [])})
        assert _line(out["nwrfc"]) == {D1: (15.0, 2)}
        assert "resid_cast" not in out or len(out["resid_cast"]) == 0

    def test_r18_one_point_per_valid_date(self, fv):
        a = _pairs("nwrfc", [(day(k), l, 1.0, 0) for k in range(1, 6) for l in (1, 2, 3)])
        line = fv.flattened_lines({"nwrfc": a})["nwrfc"]
        dates = [_as_date(d) for d in line["valid_date"]]
        assert sorted(dates) == [day(k) for k in range(5, 0, -1)]


class TestEnvelope:
    def test_r19_min_max_and_lead_count_per_valid_date(self, fv):
        # D1: leads 1,2,3 -> 10, 60, 20 -> min 10, max 60, n_leads 3
        # D2: lead 4 only -> 7 -> min = max = 7, n_leads 1
        p = _pairs("ecmwf_mamba", [(D1, 1, 10, 0), (D1, 2, 60, 0), (D1, 3, 20, 0), (D2, 4, 7, 0)])
        env = fv.envelope(p)
        assert {"valid_date", "min_cfs", "max_cfs", "n_leads"} <= set(env.columns)
        got = {_as_date(r.valid_date): (float(r.min_cfs), float(r.max_cfs), int(r.n_leads))
               for r in env.itertuples()}
        assert got == {D1: (10.0, 60.0, 3), D2: (7.0, 7.0, 1)}

    def test_r19_envelope_is_of_forecasts_not_observations(self, fv):
        p = _pairs("nwrfc", [(D1, 1, 10, 9999), (D1, 2, 20, 9999)])
        r = fv.envelope(p).iloc[0]
        assert (float(r["min_cfs"]), float(r["max_cfs"])) == (10.0, 20.0)

    def test_r19_empty_pairs_gives_an_empty_envelope(self, fv):
        assert len(fv.envelope(_pairs("nwrfc", []))) == 0


class TestLeadsOutsideOneToEightEndToEnd:
    """R2: lead 0 and leads above 8 never enter any line, band or score."""

    def _pairs(self, fv):
        # Valid date day(3) is forecast at leads 0..10 by eleven NWRFC runs.
        # Leads 1..8 forecast 101..108; lead 0 is 99999, lead 9 is 0.001, lead 10 is -5.
        vals = {0: 99999.0, 9: 0.001, 10: -5.0}
        runs = [_run("nwrfc", day(3 + l), {l: vals.get(l, 100.0 + l)}) for l in range(0, 11)]
        return fv.build_pairs("nwrfc", runs, _full_obs(), today=TODAY)

    def test_r2_r19_envelope_ignores_lead_zero_and_leads_above_eight(self, fv):
        env = fv.envelope(self._pairs(fv))
        assert len(env) == 1
        r = env.iloc[0]
        assert (float(r["min_cfs"]), float(r["max_cfs"]), int(r["n_leads"])) == (101.0, 108.0, 8)

    def test_r2_r18_flattened_line_ignores_lead_zero_and_leads_above_eight(self, fv):
        line = fv.flattened_lines({"nwrfc": self._pairs(fv)})["nwrfc"]
        # mean of 101..108 = 104.5 over 8 leads
        assert _line(line) == {day(3): (104.5, 8)}

    def test_r2_r17_error_grid_and_scores_only_see_leads_one_to_eight(self, fv):
        pairs = self._pairs(fv)
        assert set(int(l) for l in fv.error_grid(pairs)["lead"]) == set(range(1, 9))
        assert set(int(l) for l in fv.lead_scores(pairs).index) <= set(range(1, 9))


# ---------------------------------------------------------------------------
# seeded invariants (run whether or not hypothesis is installed; the hypothesis
# versions are in tests/test_forecast_verification_properties.py)
# ---------------------------------------------------------------------------

def _random_cells(rng, n_days=14, leads=range(1, 9), p=0.7, scale=500.0):
    """Random subset of the (valid date, lead) grid with random observed/forecast cfs."""
    cells = []
    obs = {day(k): float(rng.uniform(50.0, 5000.0)) for k in range(1, n_days + 1)}
    for k in range(1, n_days + 1):
        for lead in leads:
            if rng.random() < p:
                cells.append((day(k), lead, obs[day(k)] + float(rng.normal(0.0, scale)), obs[day(k)]))
    return cells


@pytest.mark.parametrize("seed", SEEDS)
class TestSeededInvariants:
    def test_r10_matched_scores_ignore_a_cell_only_one_model_has(self, fv, seed):
        rng = np.random.default_rng(seed)
        cells = _random_cells(rng, n_days=10, leads=range(1, 8))    # lead 8 is never used
        a = _pairs("nwrfc", cells)
        b = _pairs("resid_cast", [(v, l, f + 13.0, o) for v, l, f, o in cells])
        extra = _pairs("nwrfc", cells + [(day(5), 8, 1.0e6, 100.0)])
        base = fv.matched_sample({"nwrfc": a, "resid_cast": b})
        with_extra = fv.matched_sample({"nwrfc": extra, "resid_cast": b})
        for m in ("nwrfc", "resid_cast"):
            assert _cells(with_extra[m]) == _cells(base[m])
            pd.testing.assert_frame_equal(fv.lead_scores(with_extra[m]), fv.lead_scores(base[m]))
            pd.testing.assert_frame_equal(fv.bucket_scores(with_extra[m]), fv.bucket_scores(base[m]))

    def test_r13_forecast_equal_to_observed_has_zero_bias_mae_rmse(self, fv, seed):
        rng = np.random.default_rng(seed)
        cells = [(v, l, o, o) for v, l, f, o in _random_cells(rng, p=1.0)]
        s = fv.lead_scores(_pairs("nwrfc", cells))
        for col in ("bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs"):
            assert np.allclose(s[col].astype(float), 0.0, atol=1e-9), col

    def test_r13_scaling_both_series_scales_mae_and_keeps_percent_bias(self, fv, seed):
        rng = np.random.default_rng(seed)
        c = float(rng.uniform(0.01, 100.0))
        cells = _random_cells(rng, p=1.0)
        s1 = fv.lead_scores(_pairs("nwrfc", cells))
        s2 = fv.lead_scores(_pairs("nwrfc", [(v, l, c * f, c * o) for v, l, f, o in cells]))
        for col in ("mae_cfs", "rmse_cfs", "bias_cfs"):
            assert np.allclose(s2[col].astype(float), c * s1[col].astype(float), rtol=1e-9, atol=1e-9), col
        assert np.allclose(s2["pbias_pct"].astype(float), s1["pbias_pct"].astype(float),
                           rtol=1e-9, atol=1e-9)

    def test_r1_r2_n_never_exceeds_leads_times_days(self, fv, seed):
        rng = np.random.default_rng(seed)
        model = ["nwrfc", "resid_cast", "ecmwf_mamba"][seed % 3]
        obs = _full_obs()
        runs = []
        for k in range(0, 30):                         # one run per issue date
            if rng.random() < 0.8:
                leads = [l for l in range(0, 15) if rng.random() < 0.8]
                runs.append(_run(model, day(k), {l: float(rng.uniform(1, 1000)) for l in leads}))
        pairs = fv.build_pairs(model, runs, obs, today=TODAY)
        assert len(pairs) <= 8 * 14
        assert len(_cells(pairs)) == len(pairs)        # one pair per cell
        s = fv.lead_scores(pairs)
        assert (s["n_pairs"] <= 14).all() and (s["n_dates"] <= 14).all()
        b = fv.bucket_scores(pairs)
        if "1-3" in b.index:
            assert int(b.loc["1-3", "n_pairs"]) <= 3 * 14 and int(b.loc["1-3", "n_dates"]) <= 14
        if "4-8" in b.index:
            assert int(b.loc["4-8", "n_pairs"]) <= 5 * 14 and int(b.loc["4-8", "n_dates"]) <= 14

    def test_r15_skill_is_zero_when_forecasts_equal_the_reference(self, fv, seed):
        rng = np.random.default_rng(seed)
        cells = _random_cells(rng, n_days=14, leads=range(1, 4), p=1.0)
        models = {"nwrfc": _pairs("nwrfc", cells), "ecmwf_mamba": _pairs("ecmwf_mamba", cells)}
        obs = _obs(day(40), 41, fn=lambda i: 100.0 + 7.0 * i)
        r = _skill_row(fv.skill_scores(models, obs, "nwrfc", n_boot=50, seed=seed),
                       "ecmwf_mamba", "1-3")
        assert r["skill"] == pytest.approx(0.0, abs=1e-9)


# ---------------------------------------------------------------------------
# normalisers against the recorded live payloads (tests/fixtures/recent_verif_*)
# ---------------------------------------------------------------------------

def _load(name):
    with open(os.path.join(FIXTURES, name)) as fh:
        return json.load(fh)


def _iso(s):
    return date.fromisoformat(s[:10])


def _const_obs(first, last, value=1000.0):
    n = (last - first).days + 1
    return _obs(first, n, fn=lambda i: value)


FIXTURE_TODAY = date(2026, 12, 24)        # the day the payloads were recorded


class TestRecordedResidCastPayload:
    @pytest.fixture(scope="class")
    def payload(self):
        return _load("recent_verif_resid_cast_CGMW1.json")

    def test_fixture_is_the_shape_this_class_assumes(self, payload):
        assert len(payload) == 20
        assert all(e["correction"] == "corrected" and len(e["forecasts"]) == 1 for e in payload)
        issued = {_iso(e["forecasts"][0]["issued_at"]) for e in payload}
        # 20 payload runs cover 15 distinct issue dates, 2026-12-09 .. 2026-12-23
        assert issued == {date(2026, 12, d) for d in range(9, 24)}

    def test_issue_dates_are_the_dates_of_issued_at(self, fv, payload):
        runs = fv.normalize_resid_cast(payload)
        assert set(_issue_dates(runs)) == {date(2026, 12, d) for d in range(9, 24)}

    def test_runs_are_newest_first(self, fv, payload):
        dates = _issue_dates(fv.normalize_resid_cast(payload))
        assert dates == sorted(dates, reverse=True)
        assert dates[0] == date(2026, 12, 23)

    def test_values_equal_corrected_value_cfs_of_the_payload(self, fv, payload):
        runs = fv.normalize_resid_cast(payload)
        expected = {}
        for e in payload:
            f = e["forecasts"][0]
            for p in f["predictions"]:
                expected[(_iso(f["issued_at"]), p["lead_day"])] = (
                    _iso(p["lead_date"]), p["corrected_value_cfs"], p["nwrfc_value_cfs"])
        checked = 0
        for run in runs:
            for row in run["rows"]:
                valid, corrected, nwrfc = expected[(_as_date(run["issue_date"]), int(row["lead"]))]
                assert _as_date(row["valid_date"]) == valid
                assert float(row["forecast_cfs"]) == pytest.approx(corrected)
                assert float(row["forecast_cfs"]) != nwrfc
                checked += 1
        assert checked >= 15 * 7        # at least leads 1..7 of each of the 15 issue dates

    def test_lead_equals_valid_minus_issue_for_every_row(self, fv, payload):
        for run in fv.normalize_resid_cast(payload):
            for row in run["rows"]:
                assert (_as_date(row["valid_date"]) - _as_date(run["issue_date"])).days == int(row["lead"])

    def test_r7_marking_a_recorded_run_uncorrected_removes_its_issue_date(self, fv, payload):
        mutated = json.loads(json.dumps(payload))
        assert _iso(mutated[0]["forecasts"][0]["issued_at"]) == date(2026, 12, 23)
        mutated[0]["correction"] = "uncorrected"
        dates = set(_issue_dates(fv.normalize_resid_cast(mutated)))
        assert dates == {date(2026, 12, d) for d in range(9, 23)}

    def test_r2_r3_pairs_from_the_recorded_payload(self, fv, payload, caplog):
        obs = _const_obs(date(2026, 12, 1), date(2026, 12, 23))
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs("resid_cast", fv.normalize_resid_cast(payload), obs,
                                   today=FIXTURE_TODAY)
        # every recorded run is internally consistent (offset 0): none is rejected,
        # so every issue date that has a lead >= 1 valid inside 12-10..12-23 appears
        assert {_as_date(d) for d in pairs["issue_date"]} == {date(2026, 12, d) for d in range(9, 23)}
        # the payload carries lead_day 0..7: lead 0 never becomes a pair
        assert set(int(l) for l in pairs["lead"]) == set(range(1, 8))
        assert max(_as_date(d) for d in pairs["valid_date"]) == date(2026, 12, 23)
        assert min(_as_date(d) for d in pairs["valid_date"]) == date(2026, 12, 10)
        for r in pairs.itertuples():
            assert (_as_date(r.valid_date) - _as_date(r.issue_date)).days == int(r.lead)

    def test_duplicate_recorded_runs_do_not_double_count_a_cell(self, fv, payload):
        # SPEC QUESTION: the payload holds two runs for each of 2026-12-10..12-14 (same
        # issued_at date, identical values). The plan does not say which is kept. A cell
        # is one (valid date, lead), so the reading used is: at most one ResidCast pair
        # per cell, whichever duplicate is chosen.
        obs = _const_obs(date(2026, 12, 1), date(2026, 12, 23))
        pairs = fv.build_pairs("resid_cast", fv.normalize_resid_cast(payload), obs,
                               today=FIXTURE_TODAY)
        assert len(pairs) > 0
        assert len(_cells(pairs)) == len(pairs)


class TestRecordedMambaPayload:
    @pytest.fixture(scope="class")
    def recorded(self):
        return _load("recent_verif_mamba_12027500.json")

    def test_fixture_is_the_shape_this_class_assumes(self, recorded):
        bodies = recorded["bodies"]
        assert len(bodies) == 11 and len(recorded["issues"]["issues"]) == 11
        assert {_iso(b["run"]["issue_date"]) for b in bodies} == {date(2026, 12, d) for d in range(14, 25)}
        assert all(b["run"]["is_current"] and b["run"]["window_start_utc_hour"] == 7
                   and b["units"] == "cfs" and len(b["leads"]) == 14 for b in bodies)
        late = [b for b in bodies if b["run"]["issue_date"] == "2026-12-14"][0]
        assert late["run"]["issued_at"] == "2026-12-15T14:04:57Z"

    def test_r6_recorded_late_reissue_of_dec_14_yields_no_run(self, fv, recorded):
        # 2026-12-14 was issued at 2026-12-15T14:04:57Z = 12-15 07:04 local (UTC-7):
        # a late re-issue. The other ten were issued ~11-12Z on their issue date.
        runs = fv.normalize_mamba(recorded["bodies"])
        assert len(runs) == 10
        assert set(_issue_dates(runs)) == {date(2026, 12, d) for d in range(15, 25)}

    def test_runs_are_newest_first(self, fv, recorded):
        dates = _issue_dates(fv.normalize_mamba(recorded["bodies"]))
        assert dates == sorted(dates, reverse=True)
        assert dates[0] == date(2026, 12, 24)

    def test_r5_values_equal_mean_cfs_and_quantiles_equal_the_payload(self, fv, recorded):
        expected = {}
        for b in recorded["bodies"]:
            for l in b["leads"]:
                expected[(_iso(b["run"]["issue_date"]), l["lead"])] = l
        checked = 0
        for run in fv.normalize_mamba(recorded["bodies"]):
            rows = _rows_by_lead(run)
            assert set(range(1, 9)) <= set(rows)
            for lead, row in rows.items():
                src = expected[(_as_date(run["issue_date"]), lead)]
                assert _as_date(row["valid_date"]) == _iso(src["valid_date"])
                assert float(row["forecast_cfs"]) == pytest.approx(src["mean_cfs"])
                assert float(row["forecast_cfs"]) != src["q50_cfs"]        # R5
                for q in QCOLS:
                    assert float(row[q]) == pytest.approx(src[q])
                checked += 1
        assert checked >= 10 * 8

    def test_lead_one_is_valid_on_the_issue_date(self, fv, recorded):
        for run in fv.normalize_mamba(recorded["bodies"]):
            for row in run["rows"]:
                assert (_as_date(row["valid_date"]) - _as_date(run["issue_date"])).days == int(row["lead"]) - 1

    def test_r2_r3_r4_pairs_from_the_recorded_payload(self, fv, recorded):
        obs = _const_obs(date(2026, 12, 1), date(2026, 12, 24))      # includes "today"
        pairs = fv.build_pairs("ecmwf_mamba", fv.normalize_mamba(recorded["bodies"]), obs,
                               today=FIXTURE_TODAY)
        # Issue dates 12-15 .. 12-23 contribute (12-24's lead 1 is valid today; 12-14
        # is the late re-issue). Issue 12-15+j has valid dates up to 12-23 at leads
        # 1..min(8, 9-j): 8+8+7+6+5+4+3+2+1 = 44 pairs.
        assert len(pairs) == 44
        assert {_as_date(d) for d in pairs["issue_date"]} == {date(2026, 12, d) for d in range(15, 24)}
        assert set(int(l) for l in pairs["lead"]) == set(range(1, 9))
        assert max(_as_date(d) for d in pairs["valid_date"]) == date(2026, 12, 23)
        assert set(QCOLS) <= set(pairs.columns)
        for r in pairs.itertuples():
            assert (_as_date(r.valid_date) - _as_date(r.issue_date)).days == int(r.lead) - 1

    def test_r3_recorded_mamba_runs_are_rejected_under_the_nwrfc_offset(self, fv, recorded, caplog):
        # The first draft's "lead = valid - issue" would misalign Mamba by a day; with
        # offset 0 every recorded Mamba run is inconsistent and must be rejected.
        obs = _const_obs(date(2026, 12, 1), date(2026, 12, 23))
        with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
            pairs = fv.build_pairs("nwrfc", fv.normalize_mamba(recorded["bodies"]), obs,
                                   today=FIXTURE_TODAY)
        assert len(pairs) == 0
        assert _warnings(caplog)


class TestRecordedNwrfcPayload:
    @pytest.fixture(scope="class")
    def recorded(self):
        return _load("recent_verif_nwrfc_CGMW1.json")

    @staticmethod
    def _bodies(recorded):
        return list(recorded["timeseries"].values())

    @staticmethod
    def _non_empty(runs):
        # SPEC QUESTION: the bodies for 2026-12-24 and 2026-12-23 have the five arrays
        # but all are empty. 4a only says bodies WITHOUT the arrays are skipped, so
        # these may come back as runs with no rows or be dropped; both are accepted.
        return [r for r in runs if len(r["rows"])]

    def test_fixture_is_the_shape_this_class_assumes(self, recorded):
        ts = recorded["timeseries"]
        assert len(recorded["runs"]) == 14 and len(ts) == 14
        assert sum(1 for b in ts.values() if len(b["lead_day"]) == 0) == 2
        assert sum(len(b["lead_day"]) for b in ts.values()) == 63

    def test_twelve_recorded_bodies_carry_rows(self, fv, recorded):
        runs = self._non_empty(fv.normalize_nwrfc(self._bodies(recorded)))
        assert len(runs) == 12
        assert set(_issue_dates(runs)) == {date(2026, 12, d) for d in range(11, 23)}
        assert len(fv.normalize_nwrfc(self._bodies(recorded))) <= 14

    def test_runs_are_newest_first(self, fv, recorded):
        bodies = list(reversed(self._bodies(recorded)))          # hand them over oldest first
        dates = _issue_dates(self._non_empty(fv.normalize_nwrfc(bodies)))
        assert dates == sorted(dates, reverse=True)
        assert dates[0] == date(2026, 12, 22)

    def test_rows_equal_the_payload_arrays(self, fv, recorded):
        expected = {}
        for body in self._bodies(recorded):
            for rd, ld, lead, fc in zip(body["run_date"], body["lead_date"], body["lead_day"],
                                        body["forecast_cfs"]):
                expected[(_iso(rd), lead)] = (_iso(ld), fc)
        got = {}
        for run in fv.normalize_nwrfc(self._bodies(recorded)):
            for row in run["rows"]:
                got[(_as_date(run["issue_date"]), int(row["lead"]))] = (
                    _as_date(row["valid_date"]), float(row["forecast_cfs"]))
        assert got == expected
        assert len(got) == 63

    def test_lead_equals_valid_minus_issue_for_every_row(self, fv, recorded):
        for run in fv.normalize_nwrfc(self._bodies(recorded)):
            for row in run["rows"]:
                assert (_as_date(row["valid_date"]) - _as_date(run["issue_date"])).days == int(row["lead"])
                assert 1 <= int(row["lead"]) <= 7

    def test_an_error_body_among_the_recorded_ones_is_skipped(self, fv, recorded):
        bodies = self._bodies(recorded)
        with_error = bodies[:3] + [{"detail": "Not found."}] + bodies[3:]
        a = self._non_empty(fv.normalize_nwrfc(bodies))
        b = self._non_empty(fv.normalize_nwrfc(with_error))
        assert _issue_dates(a) == _issue_dates(b)
        assert sum(len(r["rows"]) for r in b) == 63

    def test_r1_r3_pairs_from_the_recorded_payload(self, fv, recorded, caplog):
        # Observations for the test are the payload's own observed_cfs by lead_date
        # (12 dates, 2026-12-12 .. 12-23; consistent across bodies).
        obs_map = {}
        for body in self._bodies(recorded):
            for ld, o in zip(body["lead_date"], body["observed_cfs"]):
                assert obs_map.setdefault(_iso(ld), o) == o
        obs = pd.Series(obs_map, dtype=float).sort_index()
        pairs = fv.build_pairs("nwrfc", fv.normalize_nwrfc(self._bodies(recorded)), obs,
                               today=FIXTURE_TODAY)
        # all 63 recorded rows have leads 1..7 and valid dates inside 12-10..12-23
        assert len(pairs) == 63
        assert set(int(l) for l in pairs["lead"]) == set(range(1, 8))
        for r in pairs.itertuples():
            assert float(r.observed_cfs) == obs_map[_as_date(r.valid_date)]
            assert (_as_date(r.valid_date) - _as_date(r.issue_date)).days == int(r.lead)

    def test_r8_recorded_pairs_with_the_stage_as_discharge_cutoff(self, fv, recorded):
        obs = _const_obs(date(2026, 12, 1), date(2026, 12, 23))
        pairs = fv.build_pairs("nwrfc", fv.normalize_nwrfc(self._bodies(recorded)), obs,
                               today=FIXTURE_TODAY, exclude_issue_before=date(2026, 12, 18))
        # run dates 12-18 .. 12-22 carry 5+4+3+2+1 = 15 rows
        assert len(pairs) == 15
        assert {_as_date(d) for d in pairs["issue_date"]} == {date(2026, 12, d) for d in range(18, 23)}
