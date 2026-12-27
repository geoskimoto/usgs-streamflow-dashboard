"""Shared test-side builders for the recent-forecast-verification UI tests
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4c).

Not a test module (no ``test_`` prefix): imported by
tests/test_verification_panel.py, tests/test_viz_recent_performance_overlay.py
and tests/test_verification_layout.py.

``fv.summarize`` (section 4b) did not exist when these tests were written, so
``summarize`` below assembles the documented ``summary`` dict from the section
4a functions, following 4b's key list literally. ``make_result`` assembles the
``get_recent_verification`` result dict the same way. Nothing here is copied
from an implementation of the UI layer.

Units: every flow is a daily-mean discharge in cfs unless a name says otherwise.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from usgs_dashboard.utils.config import ENSEMBLE_MODEL_NAME

TODAY = date(2026, 12, 24)

MODEL_ORDER = ("nwrfc", "resid_cast", "ecmwf_mamba")
# Lead offsets as the plan defines them (section 3, Definitions).
OFFSET = {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}
# Display names as section 4c defines them.
DISPLAY = {"nwrfc": "NWRFC", "resid_cast": "ResidCast", "ecmwf_mamba": ENSEMBLE_MODEL_NAME}

QCOLS = ("q05_cfs", "q25_cfs", "q50_cfs", "q75_cfs", "q95_cfs")
PAIR_COLUMNS = ["model", "issue_date", "valid_date", "lead", "forecast_cfs", "observed_cfs"]

CFS_PER_CMS = 35.3146667  # 1 m^3/s in ft^3/s; hard-coded so expectations are independent

# AMENDED 4e 2026-12-27: the lead-bars graph id is a dict (B6), was the string
# "verification-lead-bars".
LEAD_BARS_ID = {"type": "verification-lead-bars", "index": "lead"}


def id_key(cid) -> str:
    """Hashable form of a component id: dict ids as sorted JSON, strings unchanged."""
    return json.dumps(cid, sort_keys=True) if isinstance(cid, dict) else cid


def day(k: int) -> date:
    """Calendar date k days before TODAY (k=0 is the current local day)."""
    return TODAY - timedelta(days=k)


def observed_series(overrides: dict | None = None) -> pd.Series:
    """Daily-mean observed cfs for 40 days back through TODAY: day(k) -> 1400 - 10k."""
    values = {day(k): 1400.0 - 10.0 * k for k in range(40, -1, -1)}
    values.update(overrides or {})
    return pd.Series(values, dtype=float).sort_index()


def empty_pairs(model: str) -> pd.DataFrame:
    cols = PAIR_COLUMNS + (list(QCOLS) if model == "ecmwf_mamba" else [])
    return pd.DataFrame(columns=cols)


def make_pairs(model, leads, err, days=range(12, 0, -1), observed=None,
               quantiles=False, forecast=None) -> pd.DataFrame:
    """Hand-built pairs frame in the section-4a shape.

    One pair per (valid date day(k) for k in `days`, lead in `leads(k)`).
    forecast_cfs = observed + err(lead, k) unless `forecast(lead, k, obs)` is given.
    `leads` is an iterable, or a callable k -> iterable.
    Quantiles (mamba): q05 = f-32, q25 = f-12, q50 = f, q75 = f+12, q95 = f+32.
    """
    observed = observed_series() if observed is None else observed
    recs = []
    for k in days:
        valid = day(k)
        obs = float(observed[valid])
        for lead in (leads(k) if callable(leads) else leads):
            fc = forecast(lead, k, obs) if forecast else obs + err(lead, k)
            rec = {"model": model,
                   "issue_date": valid - timedelta(days=lead - OFFSET[model]),
                   "valid_date": valid, "lead": int(lead),
                   "forecast_cfs": float(fc), "observed_cfs": obs}
            if quantiles:
                rec.update(q05_cfs=fc - 32.0, q25_cfs=fc - 12.0, q50_cfs=float(fc),
                           q75_cfs=fc + 12.0, q95_cfs=fc + 32.0)
            recs.append(rec)
    cols = PAIR_COLUMNS + (list(QCOLS) if quantiles else [])
    return pd.DataFrame(recs, columns=cols)


def three_model_pairs() -> dict:
    """The main scenario: 12 valid dates day(12)..day(1), errors constant per lead.

      nwrfc        leads 1-7   forecast = observed + 20*lead
      resid_cast   leads 1-8   forecast = observed - 10*lead
      ecmwf_mamba  leads 1-8   forecast = observed +  5*lead, with quantiles

    Matched sample = leads 1-7 x 12 dates = 84 cells.
    """
    return {
        "nwrfc": make_pairs("nwrfc", range(1, 8), lambda l, k: 20.0 * l),
        "resid_cast": make_pairs("resid_cast", range(1, 9), lambda l, k: -10.0 * l),
        "ecmwf_mamba": make_pairs("ecmwf_mamba", range(1, 9), lambda l, k: 5.0 * l,
                                  quantiles=True),
    }


def all_empty_pairs() -> dict:
    return {m: empty_pairs(m) for m in MODEL_ORDER}


def with_all_models(pairs_by_model: dict) -> dict:
    """All three model keys, empty frames for the ones not supplied (4b: `pairs`)."""
    return {m: pairs_by_model.get(m, empty_pairs(m)) for m in MODEL_ORDER}


def _has(pairs_by_model, model) -> bool:
    frame = pairs_by_model.get(model)
    return frame is not None and len(frame) > 0


def summarize(fv, pairs_by_model: dict, observed=None, n_boot: int = 200, seed: int = 0) -> dict:
    """Section 4b's `fv.summarize` result, assembled key by key from section 4a."""
    observed = observed_series() if observed is None else observed
    models = [m for m in MODEL_ORDER if _has(pairs_by_model, m)]
    matched = fv.matched_sample(pairs_by_model)
    cells = set()
    for m in models:
        frame = matched.get(m)
        if frame is not None and len(frame):
            cells = set(zip(frame["valid_date"], frame["lead"]))
            break
    return {
        "models": models,
        "matched": matched,
        "lead_scores": {m: fv.lead_scores(matched[m]) for m in models},
        "bucket_scores": {m: fv.bucket_scores(matched[m]) for m in models},
        "skill_persistence": fv.skill_scores(pairs_by_model, observed, "persistence",
                                             n_boot=n_boot, seed=seed),
        "skill_nwrfc": fv.skill_scores(pairs_by_model, observed, "nwrfc",
                                       n_boot=n_boot, seed=seed),
        "coverage": (fv.coverage(pairs_by_model["ecmwf_mamba"])
                     if _has(pairs_by_model, "ecmwf_mamba") else None),
        "error_grid": {m: fv.error_grid(pairs_by_model[m]) for m in models},
        "lines": fv.flattened_lines(pairs_by_model),
        "envelopes": {m: fv.envelope(pairs_by_model[m]) for m in models},
        "n_matched_cells": len(cells),
    }


def make_result(fv, pairs_by_model: dict, observed=None, stage_gauge: bool = False,
                statuses: dict | None = None, summary: dict | None = None) -> dict:
    """Section 4b's `get_recent_verification` result with status "ok"."""
    observed = observed_series() if observed is None else observed
    pairs = with_all_models(pairs_by_model)
    statuses = statuses or {}
    models = {}
    for m in MODEL_ORDER:
        has = len(pairs[m]) > 0
        models[m] = {
            "status": statuses.get(m, "ok" if has else "no_data"),
            "newest_issue": max(pairs[m]["issue_date"]) if has else None,
            "n_pairs": int(len(pairs[m])),
        }
    return {
        "status": "ok",
        "site_id": "12027500",
        "today": TODAY,
        "fetched_at": datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc),
        "observed": observed,
        "pairs": pairs,
        "summary": summary if summary is not None else summarize(fv, pairs, observed),
        "stage_gauge": stage_gauge,
        "models": models,
    }


# ---------------------------------------------------------------------------
# Dash component tree walkers (independent of exact nesting)
# ---------------------------------------------------------------------------

def walk(node):
    """Yield every Dash component in a tree (children may be component/list/str/None)."""
    if node is None or isinstance(node, (str, int, float, bool)):
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from walk(item)
        return
    if isinstance(node, dict):
        return
    yield node
    yield from walk(getattr(node, "children", None))


def tree_ids(node) -> set:
    # AMENDED 4e 2026-12-27: dict ids are included, as id_key() strings.
    return {id_key(c.id) for c in walk(node) if isinstance(getattr(c, "id", None), (str, dict))}


def find_by_id(node, wanted):
    for comp in walk(node):
        if getattr(comp, "id", None) == wanted:
            return comp
    return None


def of_type(node, cls) -> list:
    return [c for c in walk(node) if isinstance(c, cls)]


def _strings(node):
    if node is None or isinstance(node, bool):
        return
    if isinstance(node, str):
        yield node
        return
    if isinstance(node, (int, float)):
        yield str(node)
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _strings(item)
        return
    if isinstance(node, dict):
        return
    # a component: text-bearing props, then children. `data`/`columns` cover a
    # dash_table.DataTable, whose text is not in `children`.
    for prop in ("label", "title", "header"):
        value = getattr(node, prop, None)
        if isinstance(value, str):
            yield value
    for col in getattr(node, "columns", None) or []:
        if isinstance(col, dict) and isinstance(col.get("name"), str):
            yield col["name"]
    for row in getattr(node, "data", None) or []:
        if isinstance(row, dict):
            for value in row.values():
                if value is not None:
                    yield str(value)
    yield from _strings(getattr(node, "children", None))


def norm(text: str) -> str:
    """Collapse whitespace and normalise the unicode minus so text can be compared."""
    return re.sub(r"\s+", " ", text.replace("−", "-")).strip()


def tree_text(node) -> str:
    """All visible text of a component tree, whitespace-collapsed."""
    return norm(" ".join(_strings(node)))


def hrefs(node) -> list:
    return [c.href for c in walk(node) if isinstance(getattr(c, "href", None), str)]
