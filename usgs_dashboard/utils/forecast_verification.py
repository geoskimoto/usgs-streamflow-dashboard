"""Recent forecast verification: pure pairing and scoring.

No I/O, no Dash, no plotting. Specification:
docs/superpowers/plans/2026-12-24-recent-forecast-verification.md (section 3,
R1-R20, and section 4a for this interface).

Units: every flow is a daily mean in cfs. Dates are ``datetime.date`` and are
each source's own gage-local calendar dates; nothing here converts time zones
except the late re-issue test in :func:`normalize_mamba`.

Two rules shape everything below and are easy to break by "simplifying":

* **Lead is the source's own lead number**, checked against
  ``valid_date - issue_date + LEAD_OFFSET[model]``. ECMWF-Mamba's lead 1 is
  valid on its issue date, NWRFC's and ResidCast's the day after. Using one
  calendar-difference rule for all three pairs Mamba against an NWRFC run
  issued about a day later.
* **Scores come from pairs, never from the flattened line.** The error of an
  average over leads is smaller than the average of the errors.
"""
from __future__ import annotations

import logging
import warnings
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from .shared_metrics import kge, nse

logger = logging.getLogger(__name__)

COMMON_LEADS = tuple(range(1, 9))
LEAD_OFFSET = {"nwrfc": 0, "resid_cast": 0, "ecmwf_mamba": 1}
LEAD_BUCKETS = ((1, 3), (4, 8))
MIN_PAIRS = 5
MIN_SKILL_DATES = 10
BOOTSTRAP_BLOCK_DAYS = 3
MIN_CALIBRATION_DATES = 30
QUANTILE_COLUMNS = ("q05_cfs", "q25_cfs", "q50_cfs", "q75_cfs", "q95_cfs")

PAIR_COLUMNS = ["model", "issue_date", "valid_date", "lead",
                "forecast_cfs", "observed_cfs"]

_NWRFC_ARRAYS = ("run_date", "lead_date", "lead_day", "observed_cfs", "forecast_cfs")


# ── small helpers ────────────────────────────────────────────────────────────

def _to_date(value: Any) -> date:
    """Calendar date from a date, datetime, Timestamp or ISO string."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _bucket_label(bucket: Sequence[int]) -> str:
    return f"{bucket[0]}-{bucket[1]}"


def _observed_lookup(observed: Any) -> dict:
    """``{date: cfs}`` with missing/NaN observations left out (never filled)."""
    if observed is None:
        return {}
    items = observed.items() if hasattr(observed, "items") else []
    lookup = {}
    for key, value in items:
        if value is None or pd.isna(value):
            continue
        lookup[_to_date(key)] = float(value)
    return lookup


def _nonempty(pairs_by_model: Mapping[str, Optional[pd.DataFrame]]) -> dict:
    return {m: df for m, df in pairs_by_model.items() if df is not None and len(df)}


# ── normalisers: wire payload -> runs ────────────────────────────────────────

def normalize_nwrfc(timeseries_bodies: Iterable[Mapping]) -> list:
    """Runs from verification-API ``/daily/stations/{id}/timeseries/`` bodies.

    Error bodies (no parallel arrays) and bodies with empty arrays are skipped.
    """
    by_issue: dict = {}
    for body in timeseries_bodies or []:
        if not isinstance(body, Mapping) or any(k not in body for k in _NWRFC_ARRAYS):
            continue
        for run_date, lead_date, lead_day, forecast in zip(
            body["run_date"], body["lead_date"], body["lead_day"], body["forecast_cfs"]
        ):
            if forecast is None or pd.isna(forecast):
                continue
            by_issue.setdefault(_to_date(run_date), []).append({
                "lead": int(lead_day),
                "valid_date": _to_date(lead_date),
                "forecast_cfs": float(forecast),
            })
    return [{"issue_date": d, "rows": by_issue[d]} for d in sorted(by_issue, reverse=True)]


def normalize_resid_cast(payload: Iterable[Mapping]) -> list:
    """Runs from resid-cast ``/stations/{id}/forecasts/`` (R7).

    A run whose ``correction`` is not ``corrected`` is raw NWRFC, not a
    correction, and yields nothing. The value is the first variant's
    ``corrected_value_cfs``.
    """
    runs = []
    for entry in payload or []:
        if entry.get("correction") != "corrected":
            continue
        forecasts = entry.get("forecasts") or []
        if not forecasts:
            continue
        variant = forecasts[0]
        rows = [
            {
                "lead": int(p["lead_day"]),
                "valid_date": _to_date(p["lead_date"]),
                "forecast_cfs": float(p["corrected_value_cfs"]),
            }
            for p in variant.get("predictions") or []
            if p.get("corrected_value_cfs") is not None and not pd.isna(p["corrected_value_cfs"])
        ]
        runs.append({"issue_date": _to_date(variant["issued_at"]), "rows": rows})
    runs.sort(key=lambda r: r["issue_date"], reverse=True)
    return runs


def _mamba_entries(body: Mapping) -> list:
    """(run block, lead rows) pairs from either shape the issue route returns."""
    if "runs" in body and isinstance(body["runs"], list):
        return [(e.get("run", e), e.get("leads") or []) for e in body["runs"]]
    if "run" in body:
        return [(body["run"], body.get("leads") or [])]
    return []


def normalize_mamba(bodies: Iterable[Mapping]) -> list:
    """Runs from precip-runoff-cast ``/basins/{key}/issues/{date}/`` (R5, R6).

    The value is ``mean_cfs`` -- never q50, which is a different functional.
    Only a current run is used, and a current run whose ``issued_at`` falls on
    a different local day than its issue date (a late re-issue) is dropped:
    it had information the issue date's forecast did not.
    """
    runs = []
    for body in bodies or []:
        if not isinstance(body, Mapping):
            continue
        basin = body.get("basin") or {}
        for run, leads in _mamba_entries(body):
            if not run or not run.get("is_current"):
                continue
            issue_date = _to_date(run["issue_date"])
            # Window hour: the run's, else the basin's, else 0.
            window_hour = run.get("window_start_utc_hour")
            if window_hour is None:
                window_hour = basin.get("window_start_utc_hour")
            if window_hour is None:
                window_hour = 0
            issued_at = run.get("issued_at")
            if not issued_at:
                continue  # cannot be shown not to be a late re-issue
            issued = pd.Timestamp(issued_at)
            if issued.tzinfo is not None:  # an offset is converted; a bare time is UTC
                issued = issued.tz_convert(timezone.utc).tz_localize(None)
            if (issued - timedelta(hours=float(window_hour))).date() != issue_date:
                continue
            rows = []
            for lead in leads:
                if lead.get("mean_cfs") is None or pd.isna(lead["mean_cfs"]):
                    continue
                row = {
                    "lead": int(lead["lead"]),
                    "valid_date": _to_date(lead["valid_date"]),
                    "forecast_cfs": float(lead["mean_cfs"]),
                }
                for q in QUANTILE_COLUMNS:
                    if lead.get(q) is not None:
                        row[q] = float(lead[q])
                rows.append(row)
            runs.append({"issue_date": issue_date, "rows": rows})
    runs.sort(key=lambda r: r["issue_date"], reverse=True)
    return runs


# ── pairs and samples ────────────────────────────────────────────────────────

def build_pairs(
    model: str,
    runs: Iterable[Mapping],
    observed: Any,
    *,
    today: date,
    window_days: int = 14,
    exclude_issue_before: Optional[date] = None,
) -> pd.DataFrame:
    """Forecast/observed pairs for one model (R1-R4, R8).

    Valid dates are ``today - window_days`` through ``today - 1``. A run with
    any row whose lead disagrees with its dates is rejected whole and logged.
    """
    offset = LEAD_OFFSET[model]
    obs = _observed_lookup(observed)
    today = _to_date(today)
    first_day = today - timedelta(days=window_days)
    last_day = today - timedelta(days=1)

    records = []
    seen_issue_dates = set()
    seen_cells = set()  # one pair per (valid date, lead); the first encountered wins
    for run in runs or []:
        issue_date = _to_date(run["issue_date"])
        if exclude_issue_before is not None and issue_date < _to_date(exclude_issue_before):
            continue
        rows = run.get("rows") or []
        bad = [
            r for r in rows
            if int(r["lead"]) != (_to_date(r["valid_date"]) - issue_date).days + offset
        ]
        if bad:
            logger.warning(
                "Rejected %s run issued %s: %d of %d rows have a lead that does not "
                "equal valid_date - issue_date + %d",
                model, issue_date, len(bad), len(rows), offset,
            )
            continue
        if issue_date in seen_issue_dates:
            continue  # runs arrive newest first; keep the first per issue date
        seen_issue_dates.add(issue_date)
        for r in rows:
            lead = int(r["lead"])
            valid_date = _to_date(r["valid_date"])
            if lead not in COMMON_LEADS or not (first_day <= valid_date <= last_day):
                continue
            if valid_date not in obs:
                continue
            forecast = r.get("forecast_cfs")
            if forecast is None or pd.isna(forecast):
                continue
            if (valid_date, lead) in seen_cells:
                continue
            seen_cells.add((valid_date, lead))
            record = {
                "model": model,
                "issue_date": issue_date,
                "valid_date": valid_date,
                "lead": lead,
                "forecast_cfs": float(forecast),
                "observed_cfs": obs[valid_date],
            }
            for q in QUANTILE_COLUMNS:
                if q in r:
                    record[q] = r[q]
            records.append(record)

    if not records:
        return pd.DataFrame(columns=PAIR_COLUMNS)
    df = pd.DataFrame.from_records(records)
    extra = [c for c in df.columns if c not in PAIR_COLUMNS]
    return (
        df[PAIR_COLUMNS + extra]
        .sort_values(["valid_date", "lead"])
        .reset_index(drop=True)
    )


def _cells(pairs: pd.DataFrame) -> set:
    return set(zip(pairs["valid_date"], pairs["lead"]))


def matched_sample(pairs_by_model: Mapping[str, Optional[pd.DataFrame]]) -> dict:
    """Restrict every model to the (valid date, lead) cells all of them have (R10).

    A model with no pairs is passed through untouched and does not empty the
    others: "no forecast for this gauge" is not "no matched cells".
    """
    present = _nonempty(pairs_by_model)
    if not present:
        return dict(pairs_by_model)
    common = set.intersection(*(_cells(df) for df in present.values()))
    out = {}
    for model, df in pairs_by_model.items():
        if model not in present:
            out[model] = df
            continue
        keep = [cell in common for cell in zip(df["valid_date"], df["lead"])]
        out[model] = df[keep].reset_index(drop=True)
    return out


# ── scores ───────────────────────────────────────────────────────────────────

def _per_lead_raw(pairs: pd.DataFrame) -> pd.DataFrame:
    """Per-lead sums with no sufficiency gate (bucket means build on these)."""
    if pairs is None or not len(pairs):
        return pd.DataFrame(
            columns=["n_pairs", "n_dates", "bias_cfs", "pbias_pct", "mae_cfs", "mse"]
        )
    err = pairs["forecast_cfs"].astype(float) - pairs["observed_cfs"].astype(float)
    work = pd.DataFrame({
        "lead": pairs["lead"].astype(int),
        "valid_date": pairs["valid_date"],
        "err": err,
        "abs": err.abs(),
        "sq": err ** 2,
        "obs": pairs["observed_cfs"].astype(float),
    })
    g = work.groupby("lead")
    out = pd.DataFrame({
        "n_pairs": g.size(),
        "n_dates": g["valid_date"].nunique(),
        "bias_cfs": g["err"].mean(),
        "mae_cfs": g["abs"].mean(),
        "mse": g["sq"].mean(),
    })
    sum_obs = g["obs"].sum()
    # Percent bias = 100 * sum(f - o) / sum(o); positive means over-forecast.
    out["pbias_pct"] = np.where(sum_obs > 0, 100.0 * g["err"].sum() / sum_obs.where(sum_obs > 0), np.nan)
    return out


def _nse_kge(pairs: pd.DataFrame) -> tuple:
    """(NSE, KGE), NaN where undefined.

    The shared formulas test for a variance of exactly zero, but a constant
    series whose mean rounds leaves a tiny non-zero one and scores about -1e30.
    So constant series are caught here, by value rather than by a tolerance that
    would also blank steady but real flow.
    """
    obs, fc = pairs["observed_cfs"].astype(float), pairs["forecast_cfs"].astype(float)
    if obs.min() == obs.max():
        return np.nan, np.nan
    return nse(obs, fc), (np.nan if fc.min() == fc.max() else kge(obs, fc))


def lead_scores(pairs: pd.DataFrame) -> pd.DataFrame:
    """Bias, percent bias, MAE, RMSE, NSE and KGE per lead (R11, R13, B2)."""
    raw = _per_lead_raw(pairs)
    out = pd.DataFrame(index=raw.index.astype(int) if len(raw) else pd.Index([], dtype=int))
    out.index.name = "lead"
    out["n_pairs"] = raw["n_pairs"].astype(int) if len(raw) else pd.Series(dtype=int)
    out["n_dates"] = raw["n_dates"].astype(int) if len(raw) else pd.Series(dtype=int)
    out["bias_cfs"] = raw["bias_cfs"].astype(float)
    out["pbias_pct"] = raw["pbias_pct"].astype(float)
    out["mae_cfs"] = raw["mae_cfs"].astype(float)
    out["rmse_cfs"] = np.sqrt(raw["mse"].astype(float))
    out["sufficient"] = out["n_pairs"] >= MIN_PAIRS
    skill = {int(lead): _nse_kge(g) for lead, g in pairs.groupby("lead")} if len(raw) else {}
    for i, name in enumerate(("nse", "kge")):
        out[name] = pd.Series({lead: v[i] for lead, v in skill.items()},
                              dtype=float).reindex(out.index)
    metric_cols = ["bias_cfs", "pbias_pct", "mae_cfs", "rmse_cfs", "nse", "kge"]
    out.loc[~out["sufficient"], metric_cols] = np.nan
    return out


def bucket_scores(pairs: pd.DataFrame, buckets: Sequence[Sequence[int]] = LEAD_BUCKETS) -> pd.DataFrame:
    """Lead-bucket scores with every lead weighted equally (R14).

    MAE is the mean of per-lead MAE, RMSE the root of the mean of per-lead MSE,
    bias the mean of per-lead bias. Pooling pairs instead would let the leads
    with the most history dominate. A lead with no pairs is left out.
    """
    raw = _per_lead_raw(pairs)
    rows = []
    for bucket in buckets:
        # A lead enters the mean only with MIN_PAIRS pairs of its own: equal
        # weighting would otherwise hand one stray pair a full lead's share.
        leads = tuple(
            int(l) for l in raw.index
            if bucket[0] <= l <= bucket[1] and raw.loc[l, "n_pairs"] >= MIN_PAIRS
        )
        sub = raw.loc[list(leads)] if leads else raw.iloc[0:0]
        n_pairs = int(sub["n_pairs"].sum()) if leads else 0
        n_dates = int(pairs[pairs["lead"].isin(leads)]["valid_date"].nunique()) if leads else 0
        sufficient = bool(leads)
        rows.append({
            "bucket": _bucket_label(bucket),
            "leads": leads,
            "n_pairs": n_pairs,
            "n_dates": n_dates,
            "bias_cfs": float(sub["bias_cfs"].mean()) if sufficient else np.nan,
            "mae_cfs": float(sub["mae_cfs"].mean()) if sufficient else np.nan,
            "rmse_cfs": float(np.sqrt(sub["mse"].mean())) if sufficient else np.nan,
            "sufficient": sufficient,
        })
    return pd.DataFrame(rows).set_index("bucket")


def persistence_values(pairs: pd.DataFrame, observed: Any) -> pd.Series:
    """Persistence reference for each pair (R15), NaN where unavailable.

    The observation on (the run's lead-1 valid date - 2 days), held flat over
    the run. The same calendar day for every model, and two days back so that
    it was published before any of the three products was issued.
    """
    if pairs is None or not len(pairs):
        return pd.Series(dtype=float, index=getattr(pairs, "index", None))
    obs = _observed_lookup(observed)
    values = [
        obs.get(_to_date(issue) + timedelta(days=1 - LEAD_OFFSET[model] - 2), np.nan)
        for issue, model in zip(pairs["issue_date"], pairs["model"])
    ]
    return pd.Series(values, index=pairs.index, dtype=float)


_SKILL_COLUMNS = ["model", "bucket", "skill", "ci_low", "ci_high",
                  "n_pairs", "n_dates", "status"]


def _equal_weight_mae(abs_err: np.ndarray) -> np.ndarray:
    """Mean over leads of the per-lead MAE. ``abs_err`` is (..., dates, leads)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)  # all-NaN lead in a draw
        per_lead = np.nanmean(abs_err, axis=-2)
        return np.nanmean(per_lead, axis=-1)


def skill_scores(
    pairs_by_model: Mapping[str, Optional[pd.DataFrame]],
    observed: Any,
    reference: str,
    *,
    buckets: Sequence[Sequence[int]] = LEAD_BUCKETS,
    n_boot: int = 1000,
    seed: int = 0,
) -> pd.DataFrame:
    """MAE skill per (model, bucket) against persistence or NWRFC (R15).

    ``skill = 1 - MAE_model / MAE_reference`` from equal-weight lead means, on
    the matched sample. The 90% interval is a bootstrap over valid dates: a
    drawn date brings all its leads and all models with it, because errors on
    one day are not independent across leads or models.
    """
    if reference not in ("persistence", "nwrfc"):
        raise ValueError("reference must be 'persistence' or 'nwrfc'")
    present = _nonempty(matched_sample(pairs_by_model))
    if not present or (reference == "nwrfc" and "nwrfc" not in present):
        return pd.DataFrame(columns=_SKILL_COLUMNS)

    frames = {}
    for model, df in present.items():
        work = df[["valid_date", "lead"]].copy()
        work["abs"] = (df["forecast_cfs"].astype(float) - df["observed_cfs"].astype(float)).abs()
        if reference == "persistence":
            work["ref_abs"] = (persistence_values(df, observed) - df["observed_cfs"].astype(float)).abs()
        frames[model] = work.set_index(["valid_date", "lead"])

    first = next(iter(frames.values()))
    if reference == "persistence":
        ref_abs = first["ref_abs"]
    else:
        ref_abs = frames["nwrfc"]["abs"]
    # A cell with no reference value drops for every model; nothing is substituted.
    cells = ref_abs.dropna().index
    scored = [m for m in frames if not (reference == "nwrfc" and m == "nwrfc")]

    rows = []
    for bucket in buckets:
        label = _bucket_label(bucket)
        in_bucket = [c for c in cells if bucket[0] <= c[1] <= bucket[1]]
        per_lead_n = pd.Series([c[1] for c in in_bucket]).value_counts() if in_bucket else {}
        in_bucket = [c for c in in_bucket if per_lead_n[c[1]] >= MIN_PAIRS]
        dates = sorted({c[0] for c in in_bucket})
        leads = sorted({c[1] for c in in_bucket})
        n_pairs, n_dates = len(in_bucket), len(dates)

        def matrix(series: pd.Series) -> np.ndarray:
            m = np.full((n_dates, len(leads)), np.nan)
            d_ix = {d: i for i, d in enumerate(dates)}
            l_ix = {l: j for j, l in enumerate(leads)}
            for cell in in_bucket:
                m[d_ix[cell[0]], l_ix[cell[1]]] = series.loc[cell]
            return m

        ref_m = matrix(ref_abs) if n_pairs else None
        ref_mae = float(_equal_weight_mae(ref_m)) if n_pairs else np.nan
        draws = None
        if n_pairs and n_dates:
            # Circular moving-block bootstrap over the sorted valid dates: errors
            # on consecutive days are correlated, so single dates are not drawn.
            n_blocks = -(-n_dates // BOOTSTRAP_BLOCK_DAYS)
            starts = np.random.default_rng(seed).integers(0, n_dates, size=(n_boot, n_blocks))
            draws = (
                (starts[:, :, None] + np.arange(BOOTSTRAP_BLOCK_DAYS)[None, None, :]) % n_dates
            ).reshape(n_boot, -1)[:, :n_dates]

        for model in scored:
            row = {"model": model, "bucket": label, "skill": np.nan, "ci_low": np.nan,
                   "ci_high": np.nan, "n_pairs": n_pairs, "n_dates": n_dates,
                   "status": "insufficient"}
            usable = (
                n_pairs > 0 and n_dates >= MIN_SKILL_DATES
                and np.isfinite(ref_mae) and ref_mae > 0
            )
            if usable:
                mod_m = matrix(frames[model]["abs"])
                row["skill"] = 1.0 - float(_equal_weight_mae(mod_m)) / ref_mae
                boot_ref = _equal_weight_mae(ref_m[draws])
                boot_mod = _equal_weight_mae(mod_m[draws])
                with np.errstate(divide="ignore", invalid="ignore"):
                    boot = np.where(boot_ref > 0, 1.0 - boot_mod / boot_ref, np.nan)
                boot = boot[np.isfinite(boot)]
                if len(boot):
                    row["ci_low"], row["ci_high"] = (float(v) for v in np.percentile(boot, [5, 95]))
                    spans_zero = row["ci_low"] <= 0.0 <= row["ci_high"]
                    row["status"] = "not_distinguishable" if spans_zero else "ok"
                else:
                    row["status"] = "not_distinguishable"
            rows.append(row)
    return pd.DataFrame(rows, columns=_SKILL_COLUMNS)


def coverage(pairs: pd.DataFrame, buckets: Sequence[Sequence[int]] = LEAD_BUCKETS) -> pd.DataFrame:
    """Interval coverage of the published quantiles per lead bucket (R16).

    Counts, not a verdict: k of n pairs inside q25-q75 and q05-q95 (bounds
    inclusive), and the shares outside each tail as fractions of n.
    """
    rows = []
    has_q = pairs is not None and len(pairs) and all(q in pairs.columns for q in QUANTILE_COLUMNS)
    for bucket in buckets:
        row = {"bucket": _bucket_label(bucket), "n_pairs": 0, "n_dates": 0, "k_50": 0,
               "k_90": 0, "share_below_q05": np.nan, "share_above_q95": np.nan,
               "enough_dates": False}
        if has_q:
            sub = pairs[(pairs["lead"] >= bucket[0]) & (pairs["lead"] <= bucket[1])]
            sub = sub.dropna(subset=list(QUANTILE_COLUMNS))
            n = len(sub)
            if n:
                o = sub["observed_cfs"].astype(float)
                row.update({
                    "n_pairs": n,
                    "n_dates": int(sub["valid_date"].nunique()),
                    "k_50": int(((o >= sub["q25_cfs"]) & (o <= sub["q75_cfs"])).sum()),
                    "k_90": int(((o >= sub["q05_cfs"]) & (o <= sub["q95_cfs"])).sum()),
                    "share_below_q05": float((o < sub["q05_cfs"]).mean()),
                    "share_above_q95": float((o > sub["q95_cfs"]).mean()),
                })
                row["enough_dates"] = row["n_dates"] >= MIN_CALIBRATION_DATES
        rows.append(row)
    return pd.DataFrame(rows).set_index("bucket")


def error_grid(pairs: pd.DataFrame) -> pd.DataFrame:
    """Signed error per (issue date, lead) (R17). Not clamped: that is display.

    ``pct_error`` is NaN where observed <= 0, so the cell reads as empty
    rather than as a zero or an infinite error.
    """
    columns = ["issue_date", "lead", "pct_error", "error_cfs"]
    if pairs is None or not len(pairs):
        return pd.DataFrame(columns=columns)
    obs = pairs["observed_cfs"].astype(float)
    err = pairs["forecast_cfs"].astype(float) - obs
    out = pd.DataFrame({
        "issue_date": pairs["issue_date"].values,
        "lead": pairs["lead"].astype(int).values,
        "pct_error": np.where(obs > 0, 100.0 * err / obs.where(obs > 0), np.nan),
        "error_cfs": err.values,
    })
    return out.sort_values(["issue_date", "lead"]).reset_index(drop=True)


# ── overlay ──────────────────────────────────────────────────────────────────

def flattened_lines(pairs_by_model: Mapping[str, Optional[pd.DataFrame]]) -> dict:
    """Per model, the mean forecast over leads for each valid date (R18, R20).

    Only leads every supplied model has for that date are averaged, so the
    lines are comparable. Display only -- see the module docstring.
    """
    present = _nonempty(pairs_by_model)
    columns = ["valid_date", "mean_cfs", "n_leads"]
    out = {m: pd.DataFrame(columns=columns) for m in pairs_by_model}
    if not present:
        return out
    common = set.intersection(*(_cells(df) for df in present.values()))
    for model, df in present.items():
        keep = [cell in common for cell in zip(df["valid_date"], df["lead"])]
        sub = df[keep]
        if not len(sub):
            continue
        g = sub.groupby("valid_date")
        line = pd.DataFrame({
            "mean_cfs": g["forecast_cfs"].mean(),
            "n_leads": g["lead"].nunique(),
        }).reset_index()
        out[model] = line[columns].sort_values("valid_date").reset_index(drop=True)
    return out


def envelope(pairs: pd.DataFrame) -> pd.DataFrame:
    """Min and max forecast over leads for each valid date (R19)."""
    columns = ["valid_date", "min_cfs", "max_cfs", "n_leads"]
    if pairs is None or not len(pairs):
        return pd.DataFrame(columns=columns)
    g = pairs.groupby("valid_date")
    out = pd.DataFrame({
        "min_cfs": g["forecast_cfs"].min(),
        "max_cfs": g["forecast_cfs"].max(),
        "n_leads": g["lead"].nunique(),
    }).reset_index()
    return out[columns].sort_values("valid_date").reset_index(drop=True)


# ── one-call summary for the data layer ──────────────────────────────────────

MODEL_ORDER = ("nwrfc", "resid_cast", "ecmwf_mamba")


def summarize(
    pairs_by_model: Mapping[str, Optional[pd.DataFrame]],
    observed: Any,
    *,
    n_boot: int = 1000,
    seed: int = 0,
) -> dict:
    """Everything the verification tab and the plot overlay draw, in one dict.

    Comparative scores (``lead_scores``, ``bucket_scores``, both skill frames)
    are on the matched sample. ``error_grid``, ``envelopes`` and ``coverage``
    describe one model at a time, so they use that model's own pairs.
    """
    present = _nonempty(pairs_by_model)
    models = [m for m in MODEL_ORDER if m in present] + [m for m in present if m not in MODEL_ORDER]
    matched = matched_sample(pairs_by_model)
    matched_present = {m: matched[m] for m in models}
    mamba = present.get("ecmwf_mamba")
    return {
        "models": models,
        "matched": matched,
        "lead_scores": {m: lead_scores(matched_present[m]) for m in models},
        "bucket_scores": {m: bucket_scores(matched_present[m]) for m in models},
        "skill_persistence": skill_scores(present, observed, "persistence", n_boot=n_boot, seed=seed),
        "skill_nwrfc": skill_scores(present, observed, "nwrfc", n_boot=n_boot, seed=seed),
        "coverage": coverage(mamba) if mamba is not None else None,
        "error_grid": {m: error_grid(present[m]) for m in models},
        "lines": {m: line for m, line in flattened_lines(present).items() if m in present},
        "envelopes": {m: envelope(present[m]) for m in models},
        "n_matched_cells": len(_cells(matched_present[models[0]])) if models else 0,
    }
