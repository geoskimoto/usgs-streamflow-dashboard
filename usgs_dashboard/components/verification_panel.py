"""Forecast verification tab: tables, figures and wording. No data fetching.

Input is the dict from ``USGSDataManager.get_recent_verification`` (its
``summary`` comes from ``utils.forecast_verification.summarize``). Scores arrive
in cfs and are converted here for display only. Specification:
docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4c.

The wording is part of the feature. Two weeks at one gauge is a small, serially
correlated sample, so every number carries its n and nothing is labelled a winner.
NSE and KGE are offered per lead with a caveat (section 4e); R-squared is absent.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Optional

import dash_bootstrap_components as dbc
import pandas as pd
import plotly.graph_objects as go
from dash import dcc, html
from plotly.subplots import make_subplots

from ..utils import plot_theme
from ..utils.config import VERIFICATION_MODEL_NAMES
from ..utils.forecast_verification import MIN_PAIRS
from ..utils.units import convert_flow, unit_label

logger = logging.getLogger(__name__)

VERIFY_URL = "https://verify.streamflows.org"
NO_OBSERVATIONS_MESSAGE = (
    "Observed flows could not be loaded, so forecasts cannot be scored right now. "
    "Please try again shortly."
)
NO_FORECASTS_MESSAGE = "No forecasts are verified for this gauge."
INTERVAL_CAVEAT = (
    "Intervals are indicative; with about two weeks of data they tend to be too narrow."
)
NSE_KGE_CAVEAT = (
    "NSE and KGE: 1 is perfect. NSE compares against the observed mean of these two weeks, "
    "which no forecaster knew in advance. With so few pairs, one event or a run of steady flow "
    "can dominate both, so read them alongside MAE. On KGE, forecasting the observed mean scores "
    "about −0.41 by convention, not 0. Both are undefined, and no bar is drawn, when the "
    "observed flow was constant. Bars reaching the bottom edge go below −2."
)
_METRIC_OPTIONS = (("mae_bias", "MAE and bias"), ("rmse", "RMSE"), ("nse", "NSE"), ("kge", "KGE"))
_LEAD_METRICS = {"rmse": ("rmse_cfs", "RMSE"), "nse": ("nse", "NSE"), "kge": ("kge", "KGE")}
_EFFICIENCY_FLOOR = -2.0   # NSE/KGE axis never goes lower, so one bad lead can't flatten the rest
_DASH = "—"


def _name(model: str) -> str:
    return VERIFICATION_MODEL_NAMES.get(model, model)


def _models(summary: dict) -> list:
    return list((summary or {}).get("models") or [])


def _num(value: Any) -> Optional[float]:
    """Float, or None for missing/NaN."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) else value


def _leads_text(leads, bucket_label: str) -> str:
    """Bucket label when every lead is there, otherwise the leads actually used."""
    leads = sorted(int(l) for l in (leads or ()))
    if not leads:
        return bucket_label
    try:
        lo, hi = (int(x) for x in str(bucket_label).split("-"))
        if leads == list(range(lo, hi + 1)):
            return bucket_label
    except ValueError:
        pass
    if leads == list(range(leads[0], leads[-1] + 1)):
        return f"{leads[0]}-{leads[-1]}" if len(leads) > 1 else str(leads[0])
    return ", ".join(str(l) for l in leads)


def _skill_lookup(frame: Any) -> dict:
    """{(model, bucket): row} from a skill frame with columns or index levels."""
    if frame is None or not len(frame):
        return {}
    flat = frame.reset_index() if "model" not in frame.columns else frame
    return {(r["model"], r["bucket"]): r for _, r in flat.iterrows()}


def _skill_text(row: Any) -> str:
    if row is None:
        return "insufficient data"
    status = row.get("status")
    skill, lo, hi = _num(row.get("skill")), _num(row.get("ci_low")), _num(row.get("ci_high"))
    interval = f"({lo:.2f} to {hi:.2f})" if lo is not None and hi is not None else ""
    if status == "not_distinguishable":
        return f"not distinguishable {interval}".strip()
    if status == "ok" and skill is not None:
        return f"{skill:.2f} {interval}".strip()
    return "insufficient data"


# ── rows ─────────────────────────────────────────────────────────────────────

def scorecard_rows(summary: dict) -> list:
    """One row per (model with pairs, lead bucket). Metric values are cfs."""
    rows = []
    vs_persistence = _skill_lookup((summary or {}).get("skill_persistence"))
    vs_nwrfc = _skill_lookup((summary or {}).get("skill_nwrfc"))
    for model in _models(summary):
        buckets = summary.get("bucket_scores", {}).get(model)
        if buckets is None or not len(buckets):
            continue
        for label, b in buckets.iterrows():
            ok = bool(b.get("sufficient"))
            rows.append({
                "model": _name(model),
                "leads": _leads_text(b.get("leads"), str(label)),
                "n": f"{int(b.get('n_pairs') or 0)} pairs / {int(b.get('n_dates') or 0)} dates",
                "bias_cfs": _num(b.get("bias_cfs")) if ok else None,
                "mae_cfs": _num(b.get("mae_cfs")) if ok else None,
                "rmse_cfs": _num(b.get("rmse_cfs")) if ok else None,
                "skill_persistence": _skill_text(vs_persistence.get((model, str(label)))),
                "skill_nwrfc": _DASH if model == "nwrfc"
                else _skill_text(vs_nwrfc.get((model, str(label)))),
            })
    return rows


def coverage_rows(summary: dict) -> list:
    """Quantile coverage per lead bucket for ECMWF-Mamba; [] when there is none."""
    cov = (summary or {}).get("coverage")
    if cov is None or not len(cov):
        return []
    rows = []
    for label, c in cov.iterrows():
        n, d = int(c.get("n_pairs") or 0), int(c.get("n_dates") or 0)
        below, above = _num(c.get("share_below_q05")), _num(c.get("share_above_q95"))
        rows.append({
            "leads": str(label),
            "inside_50": f"{int(c.get('k_50') or 0)} of {n} pairs over {d} dates",
            "inside_90": f"{int(c.get('k_90') or 0)} of {n} pairs over {d} dates",
            "below_q05": f"{100 * below:.0f}%" if below is not None else _DASH,
            "above_q95": f"{100 * above:.0f}%" if above is not None else _DASH,
            "nominal": "50% / 90%",
        })
    return rows


# ── figures ──────────────────────────────────────────────────────────────────

def _label_leads(fig: go.Figure, summary: dict) -> None:
    """Write each lead's matched sample size under its tick (B3).

    n is the same for every model because the sample is matched. Leads with too
    few pairs to draw keep their tick, which is what explains the missing bar.
    """
    n_by_lead: dict = {}
    for model in _models(summary):
        scores = summary.get("lead_scores", {}).get(model)
        if scores is not None and len(scores):
            for lead, n in scores["n_pairs"].items():
                n_by_lead[int(lead)] = max(int(n), n_by_lead.get(int(lead), 0))
    leads = sorted(lead for lead, n in n_by_lead.items() if n > 0)
    if leads:
        fig.update_xaxes(tickmode="array", tickvals=leads,
                         ticktext=[f"{lead}<br>n={n_by_lead[lead]}" for lead in leads],
                         range=[leads[0] - 0.5, leads[-1] + 0.5])


def lead_bars_figure(summary: dict, unit: str = "cfs", dark_mode: bool = False) -> go.Figure:
    """MAE (top) and bias (bottom) by lead day, one bar group per model."""
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.08)
    colors = plot_theme.verification_colors(bool(dark_mode))
    label = unit_label(unit)
    for model in _models(summary):
        scores = summary.get("lead_scores", {}).get(model)
        if scores is None or not len(scores):
            continue
        scores = scores[scores["sufficient"].astype(bool)
                        & scores[["mae_cfs", "bias_cfs"]].notna().all(axis=1)]
        leads = [int(l) for l in scores.index]
        pbias = [_num(v) for v in scores["pbias_pct"]]
        n_text = [f"{int(n)} pairs" for n in scores["n_pairs"]]
        for row, column, metric in ((1, "mae_cfs", "MAE"), (2, "bias_cfs", "Bias")):
            values = convert_flow(scores[column].astype(float).values, "cfs", unit)
            hover = f"{_name(model)}<br>Lead %{{x}} d<br>{metric}: %{{y:,.1f}} {label}<br>%{{customdata[0]}}"
            custom = [[n] for n in n_text]
            if metric == "Bias":
                custom = [[n, "n/a" if p is None else f"{p:+.1f}%"] for n, p in zip(n_text, pbias)]
                hover += "<br>Percent bias: %{customdata[1]}"
            fig.add_trace(go.Bar(
                x=leads, y=list(values), name=_name(model), legendgroup=model,
                showlegend=(row == 1), marker_color=colors.get(model),
                customdata=custom, hovertemplate=hover + "<extra></extra>",
                meta={"model": model, "metric": metric},
            ), row=row, col=1)
    fig.update_yaxes(title_text=f"MAE ({label})", row=1, col=1)
    fig.update_yaxes(title_text=f"Bias ({label})", zeroline=True, row=2, col=1)
    fig.update_xaxes(title_text="Lead (days)", row=2, col=1)
    _label_leads(fig, summary)
    fig.update_layout(barmode="group", height=420, margin=dict(l=56, r=16, t=30, b=64),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
    return plot_theme.apply_theme(fig, bool(dark_mode))


def lead_metric_figure(summary: dict, metric: str, unit: str = "cfs",
                       dark_mode: bool = False) -> go.Figure:
    """RMSE, NSE or KGE by lead day, one bar per model (B4)."""
    if metric not in _LEAD_METRICS:
        raise ValueError(f"metric must be one of {sorted(_LEAD_METRICS)}, got {metric!r}")
    column, title = _LEAD_METRICS[metric]
    in_flow_units = metric == "rmse"
    label = unit_label(unit)
    colors = plot_theme.verification_colors(bool(dark_mode))
    fig = go.Figure()
    drawn: list = []
    for model in _models(summary):
        scores = summary.get("lead_scores", {}).get(model)
        if scores is None or not len(scores):
            continue
        scores = scores[scores["sufficient"].astype(bool) & scores[column].notna()]
        values = scores[column].astype(float).values
        if in_flow_units:
            values = convert_flow(values, "cfs", unit)
        values = [float(v) for v in values]
        drawn += values
        value_text = f"%{{y:,.1f}} {label}" if in_flow_units else "%{y:.2f}"
        fig.add_trace(go.Bar(
            x=[int(l) for l in scores.index], y=values, name=_name(model),
            marker_color=colors.get(model),
            customdata=[[f"{int(n)} pairs"] for n in scores["n_pairs"]],
            hovertemplate=(f"{_name(model)}<br>Lead %{{x}} d<br>{title}: {value_text}"
                           "<br>%{customdata[0]}<extra></extra>"),
            meta={"model": model, "metric": title},
        ))
    fig.update_yaxes(title_text=f"{title} ({label})" if in_flow_units else title, zeroline=True)
    if not in_flow_units:
        lowest = min(drawn, default=0.0) - 0.1
        fig.update_yaxes(range=[min(-0.1, max(_EFFICIENCY_FLOOR, lowest)), 1])
    fig.update_xaxes(title_text="Lead (days)")
    _label_leads(fig, summary)
    fig.update_layout(barmode="group", height=420, margin=dict(l=56, r=16, t=30, b=64),
                      showlegend=True,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
    return plot_theme.apply_theme(fig, bool(dark_mode))


def scatter_figures(summary: dict, unit: str = "cfs", dark_mode: bool = False,
                    log: bool = False) -> dict:
    """Observed vs forecast on the matched sample, one square-ranged figure per model (B5).

    Every figure has the same range on both axes, so the panels can be compared
    by eye and the 1:1 line is the diagonal. On log axes, pairs with a
    non-positive value cannot be drawn and are left out.
    """
    matched = (summary or {}).get("matched") or {}
    label = unit_label(unit)
    points = {}
    for model in _models(summary):
        pairs = matched.get(model)
        if pairs is None or not len(pairs):
            continue
        points[model] = pd.DataFrame({
            "lead": pairs["lead"].astype(int).values,
            "issued": [pd.Timestamp(d).strftime("%Y-%m-%d") for d in pairs["issue_date"]],
            "valid": [pd.Timestamp(d).strftime("%Y-%m-%d") for d in pairs["valid_date"]],
            "x": convert_flow(pairs["observed_cfs"].astype(float).values, "cfs", unit),
            "y": convert_flow(pairs["forecast_cfs"].astype(float).values, "cfs", unit),
        })
        if log:
            p = points[model]
            points[model] = p[(p["x"] > 0) & (p["y"] > 0)]
    if not points:
        return {}

    values = [v for p in points.values() for v in (*p["x"], *p["y"])] or [1.0, 10.0]
    lo, hi = min(values), max(values)
    if log:
        lo, hi = lo / 1.15, hi * 1.15
        axis_range = [math.log10(lo), math.log10(hi)]
    else:
        pad = 0.05 * (hi - lo) or 0.05 * abs(hi) or 1.0
        lo, hi = lo - pad, hi + pad
        axis_range = [lo, hi]

    figures = {}
    for model, p in points.items():
        fig = go.Figure(go.Scatter(
            x=[lo, hi], y=[lo, hi], mode="lines", name="1:1", hoverinfo="skip",
            line=dict(color="#8A97A6", dash="dash", width=1),
        ))
        for lead, g in p.groupby("lead"):
            fig.add_trace(go.Scatter(
                x=[float(v) for v in g["x"]], y=[float(v) for v in g["y"]],
                mode="markers", name=f"Lead {lead}",
                marker=dict(color=plot_theme.verification_lead_color(lead, bool(dark_mode)),
                            size=8, opacity=0.8),
                customdata=g[["issued", "valid"]].values.tolist(),
                hovertemplate=(
                    f"{_name(model)}, lead {lead} d<br>Issued %{{customdata[0]}}, "
                    "valid %{customdata[1]}"
                    f"<br>Observed: %{{x:,.1f}} {label}<br>Forecast: %{{y:,.1f}} {label}"
                    "<extra></extra>"),
                meta={"model": model, "lead": int(lead)},
            ))
        axis_type = "log" if log else "linear"
        fig.update_xaxes(title_text=f"Observed ({label})", type=axis_type, range=axis_range)
        fig.update_yaxes(title_text=f"Forecast ({label})", type=axis_type, range=axis_range)
        fig.update_layout(
            title=dict(text=_name(model), font=dict(size=14)), height=430, showlegend=True,
            margin=dict(l=64, r=16, t=40, b=48),
            legend=dict(orientation="h", yanchor="top", y=-0.2, xanchor="center", x=0.5))
        figures[model] = plot_theme.apply_theme(fig, bool(dark_mode))
    return figures


def error_grid_figure(summary: dict, dark_mode: bool = False) -> go.Figure:
    """Signed percent error by issue date (y) and lead (x), one grid per model.

    Colour is clamped at +/-100% so one blown forecast does not wash out the
    rest; hover shows the true percent and the cfs error. A cell with no pair,
    or with observed <= 0, is left empty rather than drawn as zero.
    """
    grids = {
        m: g for m in _models(summary)
        if (g := summary.get("error_grid", {}).get(m)) is not None and len(g)
    }
    fig = go.Figure()
    if not grids:
        return plot_theme.apply_theme(fig, bool(dark_mode))
    models = list(grids)
    fig = make_subplots(rows=1, cols=len(models), shared_yaxes=True, horizontal_spacing=0.03,
                        subplot_titles=[_name(m) for m in models])
    all_dates = sorted({d for g in grids.values() for d in g["issue_date"]})
    for col, model in enumerate(models, start=1):
        g = grids[model]
        issue_dates = sorted(set(g["issue_date"]))
        y = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in issue_dates]
        leads = list(range(1, max(8, int(g["lead"].max())) + 1))
        cells = {(r.issue_date, int(r.lead)): (r.pct_error, r.error_cfs) for r in g.itertuples()}
        z, custom = [], []
        for d in issue_dates:
            z_row, c_row = [], []
            for lead in leads:
                pct, err = (_num(v) for v in cells.get((d, lead), (None, None)))
                z_row.append(None if pct is None else max(-100.0, min(100.0, pct)))
                c_row.append([pct, err])
            z.append(z_row)
            custom.append(c_row)
        fig.add_trace(go.Heatmap(
            x=leads, y=y, z=z, customdata=custom, name=_name(model),
            zmin=-100, zmax=100, zmid=0,
            colorscale=plot_theme.VERIFICATION_DIVERGING_SCALE,
            showscale=(col == len(models)),
            colorbar=dict(title="% error", ticksuffix="%", thickness=10),
            xgap=1, ygap=1, hoverongaps=False,
            hovertemplate=(
                f"{_name(model)}<br>Issued %{{y}}, lead %{{x}} d"
                "<br>Error: %{customdata[0]:+.1f}% (%{customdata[1]:+,.0f} cfs)<extra></extra>"
            ),
            meta={"model": model},
        ), row=1, col=col)
        fig.update_xaxes(title_text="Lead (days)", dtick=1, row=1, col=col)
    # One shared date axis, newest at the top, though each grid holds only its
    # own dates. A real date axis, not an ordered category axis: plotly.js
    # fails to draw these heatmaps with categoryorder set (found in the browser;
    # the Python figure is valid either way).
    fig.update_yaxes(type="date", autorange="reversed", tickformat="%b %-d",
                     dtick=86400000.0, showgrid=False)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(title_text="Issue date", row=1, col=1)
    fig.update_layout(height=max(260, 26 * len(all_dates) + 130),
                      margin=dict(l=84, r=16, t=40, b=48))
    return plot_theme.apply_theme(fig, bool(dark_mode))


# ── panel ────────────────────────────────────────────────────────────────────

def _fmt_flow(value_cfs: Optional[float], unit: str) -> str:
    if value_cfs is None:
        return _DASH
    return f"{float(convert_flow(value_cfs, 'cfs', unit)):,.1f}"


def _table(table_id: str, headers: list, body_rows: list) -> dbc.Table:
    return dbc.Table(
        [html.Thead(html.Tr([html.Th(h) for h in headers])),
         html.Tbody([html.Tr([html.Td(c) for c in row]) for row in body_rows])],
        id=table_id, bordered=False, hover=True, responsive=True, size="sm",
        className="verification-table",
    )


def _outage_alerts(models_info: dict) -> list:
    return [
        dbc.Alert(
            f"{_name(model)} scores are unavailable right now — the forecast service "
            "did not respond. Other models are shown below.",
            color="warning", className="mb-2",
        )
        for model, info in (models_info or {}).items()
        if (info or {}).get("status") == "unavailable"
    ]


def _lead_metric_controls(summary: dict, unit: str, dark_mode: bool, graph_config: dict) -> list:
    """Metric dropdown plus the lead bars; app.py swaps the stored figure in the browser (B6)."""
    figures = {"mae_bias": lead_bars_figure(summary, unit, dark_mode)}
    figures.update({m: lead_metric_figure(summary, m, unit, dark_mode) for m in _LEAD_METRICS})
    return [
        dcc.Dropdown(
            id={"type": "verification-metric", "index": "lead"},
            options=[{"label": text, "value": value} for value, text in _METRIC_OPTIONS],
            value="mae_bias", clearable=False, searchable=False,
            persistence=True, persistence_type="session",
            style={"maxWidth": "260px"}, className="mb-2",
        ),
        dcc.Store(id={"type": "verification-metric-figures", "index": "lead"}, data=figures),
        dcc.Graph(id={"type": "verification-lead-bars", "index": "lead"},
                  config=graph_config, figure=figures["mae_bias"]),
        html.P(f"n = matched pairs; a lead with fewer than {MIN_PAIRS} is not drawn.",
               className="rail-hint mb-1"),
        html.P(NSE_KGE_CAVEAT, className="rail-hint mb-0"),
    ]


def _scatter_controls(summary: dict, unit: str, dark_mode: bool, graph_config: dict) -> list:
    """Linear/log switch plus one scatter per model; stacked on phones (B7)."""
    linear = scatter_figures(summary, unit, dark_mode)
    if not linear:
        return [html.P("No matched forecast pairs yet.", className="mb-0")]
    log = scatter_figures(summary, unit, dark_mode, log=True)
    return [
        dbc.RadioItems(
            id={"type": "verification-scatter-scale", "index": "all"},
            options=[{"label": "Linear", "value": "linear"}, {"label": "Log", "value": "log"}],
            value="linear", inline=True, className="mb-2",
        ),
        dcc.Store(id={"type": "verification-scatter-figures", "index": "all"},
                  data={"linear": list(linear.values()), "log": list(log.values())}),
        dbc.Row([
            dbc.Col(dcc.Graph(id={"type": "verification-scatter", "index": model},
                              config=graph_config, figure=fig), xs=12, lg=True)
            for model, fig in linear.items()
        ]),
        html.P("Points above the dashed 1:1 line are over-forecasts. Log axes leave out zero "
               "and negative flows.", className="rail-hint mb-0"),
    ]


def build_verification_panel(result: dict, unit: str = "cfs", dark_mode: bool = False) -> list:
    """Dash components for the Forecast verification tab."""
    status = (result or {}).get("status")
    if status == "no_observations":
        return [dbc.Alert(NO_OBSERVATIONS_MESSAGE, color="warning", className="mb-3")]
    if status != "ok":
        return []

    summary = result.get("summary") or {}
    models_info = result.get("models") or {}
    models = _models(summary)
    label = unit_label(unit)
    graph_config = {"displaylogo": False, "displayModeBar": False}

    out = _outage_alerts(models_info)
    if result.get("stage_gauge"):
        out.append(dbc.Alert(
            "NWRFC and ResidCast forecasts issued before 2026-12-18 are left out here: "
            "until that date some NWRFC forecasts stored river stage in place of discharge.",
            color="warning", className="mb-2",
        ))
    if not models:
        out.append(dbc.Alert(NO_FORECASTS_MESSAGE, color="info", className="mb-3"))
        return out

    # What is being compared, and on how much data.
    issued = [
        html.Li(f"{_name(m)}: newest forecast scored was issued "
                f"{pd.Timestamp(models_info[m]['newest_issue']).strftime('%Y-%m-%d')}")
        for m in models if (models_info.get(m) or {}).get("newest_issue") is not None
    ]
    intro = [html.P(
        f"Last 14 days, leads 1–8. Models are compared on the matched sample: "
        f"{int(summary.get('n_matched_cells') or 0)} valid-date and lead combinations "
        "that every model has a forecast for.", className="mb-1")]
    if len(models) == 1:
        intro.append(html.P(
            f"Only {_name(models[0])} has scored forecasts at this gauge, so no comparison "
            "is available.", className="mb-1"))
    if issued:
        intro.append(html.Ul(issued, className="mb-1"))
    if "ecmwf_mamba" in models:
        intro.append(html.P(
            f"{_name('ecmwf_mamba')} lead 1 is issued during its valid day; NWRFC and "
            "ResidCast lead 1 is the day after their issue date.", className="mb-1"))
    intro.append(html.P("Observations are provisional and may be revised.",
                        className="rail-hint mb-0"))
    out.append(html.Div(intro, className="detail-prompt mb-3"))

    # Scorecard
    rows = scorecard_rows(summary)
    has_nwrfc = "nwrfc" in models and len(models) > 1   # no NWRFC column without a comparison
    out.append(dbc.Card([
        dbc.CardHeader(html.Div("Scorecard by lead bucket", style={"fontWeight": "bold"})),
        dbc.CardBody([
            _table(
                "verification-scorecard",
                ["Model", "Leads (days)", "Sample", f"Bias ({label})", f"MAE ({label})",
                 f"RMSE ({label})", "MAE skill vs persistence"]
                + (["MAE skill vs NWRFC"] if has_nwrfc else []),
                [[r["model"], r["leads"], r["n"], _fmt_flow(r["bias_cfs"], unit),
                  _fmt_flow(r["mae_cfs"], unit), _fmt_flow(r["rmse_cfs"], unit),
                  r["skill_persistence"]] + ([r["skill_nwrfc"]] if has_nwrfc else [])
                 for r in rows],
            ),
            html.P(
                "Bias: positive = over-forecast. Skill = 1 − MAE ÷ reference MAE, with a 90% "
                "interval; above 0 beats the reference. Skill needs at least 10 valid dates. "
                + INTERVAL_CAVEAT, className="rail-hint mb-1"),
            html.P([
                "Long-window skill is in the ",
                html.A("forecast verification app", href=VERIFY_URL, target="_blank",
                       rel="noopener"),
                ".",
            ], className="rail-hint mb-0"),
        ]),
    ], className="mb-3"))

    # Per-lead bars
    out.append(dbc.Card([
        dbc.CardHeader(html.Div("Error by lead day (matched sample)", style={"fontWeight": "bold"})),
        dbc.CardBody(_lead_metric_controls(summary, unit, dark_mode, graph_config)),
    ], className="mb-3"))

    # Observed vs forecast
    out.append(dbc.Card([
        dbc.CardHeader(html.Div("Observed vs forecast (matched sample)", style={"fontWeight": "bold"})),
        dbc.CardBody(_scatter_controls(summary, unit, dark_mode, graph_config)),
    ], className="mb-3"))

    # Error grid
    out.append(dbc.Card([
        dbc.CardHeader(html.Div("Percent error by issue date and lead", style={"fontWeight": "bold"})),
        dbc.CardBody([
            dcc.Graph(id="verification-error-grid", config=graph_config,
                      figure=error_grid_figure(summary, dark_mode)),
            html.P("Each model's own forecasts. Brown = under-forecast, teal = over-forecast; "
                   "colour stops at ±100%. A diagonal stripe is one day every lead missed.",
                   className="rail-hint mb-0"),
        ]),
    ], className="mb-3"))

    # Coverage (ECMWF-Mamba only)
    cov_rows = coverage_rows(summary)
    if cov_rows:
        cov = summary.get("coverage")
        enough = bool(cov is not None and "enough_dates" in cov and cov["enough_dates"].any())
        body = [_table(
            "verification-coverage",
            ["Leads (days)", "Inside 25–75%", "Inside 5–95%", "Below 5%", "Above 95%", "Nominal"],
            [[r["leads"], r["inside_50"], r["inside_90"], r["below_q05"], r["above_q95"],
              r["nominal"]] for r in cov_rows],
        )]
        if not enough:
            body.append(html.P("Too few dates to judge calibration.", className="rail-hint mb-0"))
        out.append(dbc.Card([
            dbc.CardHeader(html.Div(f"{_name('ecmwf_mamba')} band coverage",
                                    style={"fontWeight": "bold"})),
            dbc.CardBody(body),
        ], className="mb-3"))
    return out
