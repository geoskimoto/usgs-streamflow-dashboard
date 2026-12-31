"""ResidCastAdapter.get_forecasts() with two ResidCast runs a day.

Spec: docs/superpowers/plans/2026-12-31-twice-daily-forecast-schedule.md, D1 and
D2. Written BEFORE the implementation. Everything is mocked; no network.
"""
from unittest.mock import patch

import pytest
from hypothesis import given, settings, strategies as st

SITE = "13334300"
XGB = "xgboost/raw"
MUTHRE = "muthre/standalone"
CONFIG = {SITE: {"nwrfc_id": "ANAW1", "models": [XGB, MUTHRE]}}


def _entry(run_date, value_cfs, model_key=XGB, empty=False):
    """One client entry; `value_cfs` identifies which run it came from."""
    data = [] if empty else [{"datetime": run_date, "discharge_cfs": float(value_cfs)}]
    return {"run_date": run_date, "model_label": model_key, "model_key": model_key,
            "source": "resid_cast", "data": data}


class FakeClient:
    """Like the real clients: `num_runs` limits runs (newest first), not entries."""

    def __init__(self, runs):
        self.runs = runs            # list of runs, each a list of entries
        self.requested = []

    def get_forecasts(self, nwrfc_id, allowed_variants, num_runs=5):
        self.requested.append(num_runs)
        return [entry for run in self.runs[:num_runs] for entry in run]


def _fetch(runs, **kwargs):
    """Return ([(model_key, run_date, value_cfs)], client)."""
    from resid_cast.resid_cast_adapter import ResidCastAdapter
    client = FakeClient(runs)
    with patch("resid_cast.resid_cast_adapter._load_config", return_value=CONFIG), \
         patch.object(ResidCastAdapter, "_build_client", return_value=client):
        out = ResidCastAdapter().get_forecasts(SITE, **kwargs)
    return [(e["model_key"], e["run_date"], e["data"]["discharge_cfs"].iloc[0])
            for e in out], client


# --- D1: one entry per (model_key, run_date) -------------------------------

def test_same_date_runs_keep_only_the_newest():
    out, _ = _fetch([[_entry("2026-12-31", 200)], [_entry("2026-12-31", 100)]])
    assert out == [(XGB, "2026-12-31", 200.0)]


def test_two_models_on_one_date_are_both_kept():
    out, _ = _fetch([
        [_entry("2026-12-31", 200, XGB), _entry("2026-12-31", 210, MUTHRE)],
        [_entry("2026-12-31", 100, XGB), _entry("2026-12-31", 110, MUTHRE)],
    ])
    assert out == [(XGB, "2026-12-31", 200.0), (MUTHRE, "2026-12-31", 210.0)]


def test_empty_newest_run_does_not_shadow_older_run_of_same_date():
    out, _ = _fetch([
        [_entry("2026-12-31", 0, empty=True)],
        [_entry("2026-12-31", 100)],
        [_entry("2026-12-31", 50)],
    ])
    assert out == [(XGB, "2026-12-31", 100.0)]


def test_client_order_is_preserved():
    out, _ = _fetch([
        [_entry("2026-12-31", 4, MUTHRE), _entry("2026-12-31", 5, XGB)],
        [_entry("2026-12-31", 2, MUTHRE), _entry("2026-12-31", 3, XGB)],
        [_entry("2026-12-30", 1, XGB), _entry("2026-12-30", 0, MUTHRE)],
    ])
    assert out == [
        (MUTHRE, "2026-12-31", 4.0), (XGB, "2026-12-31", 5.0),
        (XGB, "2026-12-30", 1.0), (MUTHRE, "2026-12-30", 0.0),
    ]


# --- D2: num_runs counts issue dates per model -----------------------------

@pytest.mark.parametrize("num_runs, requested",
                         [(1, 2), (5, 10), (15, 30), (20, 40), (21, 40), (25, 40)])
def test_client_is_asked_for_twice_num_runs_capped_at_40(num_runs, requested):
    # resid-cast's API rejects limit > 40.
    _, client = _fetch([[_entry("2026-12-31", 1)]], num_runs=num_runs)
    assert client.requested == [requested]


def test_num_runs_counts_issue_dates_per_model_with_two_runs_a_day():
    dates = ["2026-12-31", "2026-12-30", "2026-12-29", "2026-12-28"]
    runs = [[_entry(d, v, XGB), _entry(d, v, MUTHRE)] for d in dates for v in (2, 1)]
    out, _ = _fetch(runs, num_runs=3)
    assert out == [(m, d, 2.0) for d in dates[:3] for m in (XGB, MUTHRE)]


def test_empty_run_does_not_use_up_num_runs():
    # Follows from D1: an entry with empty data "is not a run".
    out, _ = _fetch([
        [_entry("2026-12-31", 0, empty=True)],
        [_entry("2026-12-30", 3)], [_entry("2026-12-29", 2)], [_entry("2026-12-28", 1)],
    ], num_runs=2)
    assert out == [(XGB, "2026-12-30", 3.0), (XGB, "2026-12-29", 2.0)]


def test_one_run_a_day_returns_the_newest_num_runs():
    # Regression guard: passes before the change too, and must keep passing.
    dates = [f"2026-12-{d}" for d in range(31, 21, -1)]
    out, _ = _fetch([[_entry(d, 1)] for d in dates], num_runs=5)
    assert out == [(XGB, d, 1.0) for d in dates[:5]]


# --- D1 + D2 invariant -----------------------------------------------------

@settings(max_examples=60, deadline=None, derandomize=True)
@given(
    entries=st.lists(st.tuples(st.integers(20, 31), st.sampled_from([XGB, MUTHRE]),
                               st.booleans()), max_size=12),
    num_runs=st.integers(1, 4),
)
def test_result_is_unique_capped_and_an_ordered_subset(entries, num_runs):
    entries = sorted(entries, key=lambda e: -e[0])      # newest date first
    runs = [[_entry(f"2026-12-{day}", i, model, empty)]
            for i, (day, model, empty) in enumerate(entries)]
    out, _ = _fetch(runs, num_runs=num_runs)
    keys = [(m, d) for m, d, _ in out]
    assert len(keys) == len(set(keys))
    assert all(sum(m == model for m, _ in keys) <= num_runs for model in (XGB, MUTHRE))
    values = [v for _, _, v in out]
    assert values == sorted(values)                     # client order kept
