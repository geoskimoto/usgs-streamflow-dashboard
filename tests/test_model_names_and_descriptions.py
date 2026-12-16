"""The model is named for its forcing, and the rail explains each source (task B9).

Three things are pinned here, and they are related: all three are about a user
being able to tell what they are looking at.

1. **The ensemble product is called "ECMWF-Mamba Ensemble" everywhere a user
   reads it.** "Product A" was an internal slot name. The *internals* keep
   theirs — ``variant_key`` is still ``caravan_mamba_ens``, the routes are still
   ``/api/v1/ensemble-forecasts/`` and the database vocabulary is untouched —
   so this is a display-layer rename only, and the tests here assert on
   *rendered output* rather than on source text.

2. **Each forecast source carries a collapsible description in the filter
   rail.** Two or three sentences: what it predicts, what drives it, and the one
   thing to be careful about. For the ensemble that caveat is not optional —
   the five quantiles are a Vincent average over eight trained checkpoints, so
   the fan is a quantile band and **not** a member spread. The service documents
   itself (``quantile_basis``, ``n_members_means``), and those strings are
   surfaced verbatim rather than paraphrased, so the rail cannot drift from what
   the service says.

3. **The thumbnail takes the newest NWRFC run available, dated on the image.**
   B8 implemented a strict "current Pacific day" rule as asked, and then
   measured that DataOps' only NWRFC pull runs at 02:30 PST — hours before
   NWRFC issues that Pacific day's forecasts — so every pull lands the previous
   Pacific day and the strict rule selected nothing, on every station, at every
   hour. The owner relaxed it to the newest available run; that half lives with
   the rest of the thumbnail tests, in ``test_png_thumbnail_nwrfc_forecast``.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

import app as app_module
from usgs_dashboard.components.filter_panel import SimplifiedFilterPanel
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.utils.config import ENSEMBLE_MODEL_NAME

OLD_NAME = "Product A"

# The two self-documenting strings the read API ships. Measured off the live
# service 2026-12-15, not copied from a plan.
SERVICE_QUANTILE_BASIS = "vincent_average_over_8_checkpoints"
SERVICE_N_MEMBERS_MEANS = "weather ensemble member count, not a quantile member count"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _frame(n: int = 14, start: str = "2026-12-15") -> pd.DataFrame:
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


def _run(issue_date: str = "2026-12-15") -> list[dict]:
    return [{
        "run_date": issue_date,
        "model_label": ENSEMBLE_MODEL_NAME,
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": _frame(),
        "units": "cfs",
        "run": {"issue_date": issue_date},
        "freshness": {"as_of": issue_date, "age_days": 0, "stale": False,
                      "stale_threshold_days": 2},
        "quantile_basis": SERVICE_QUANTILE_BASIS,
        "n_members_means": SERVICE_N_MEMBERS_MEANS,
        "prediction_kind": "quantile_vincent",
    }]


def _strings(node) -> list[str]:
    """Every string rendered anywhere inside a Dash component tree.

    Walks children, props and option dicts, so a label, a hint, a tooltip
    ``title`` and a ``Summary`` are all caught by one sweep. Ids and class names
    are skipped: they are internals and keep their old vocabulary on purpose.
    """
    skip = {"id", "className", "class_name", "inputClassName", "labelClassName",
            "labelCheckedClassName", "type", "key", "data-traces", "namespace"}
    out: list[str] = []
    if isinstance(node, str):
        return [node]
    if isinstance(node, (list, tuple)):
        for item in node:
            out.extend(_strings(item))
        return out
    if isinstance(node, dict):
        for key, value in node.items():
            if key not in skip:
                out.extend(_strings(value))
        return out
    props = getattr(node, "_prop_names", None)
    if props is None:
        return out
    for name in props:
        if name in skip:
            continue
        try:
            value = getattr(node, name)
        except (AttributeError, KeyError):
            continue
        out.extend(_strings(value))
    return out


def _details(node) -> list:
    """Every ``html.Details`` in a component tree, in document order."""
    from dash import html
    found = []
    if isinstance(node, (list, tuple)):
        for item in node:
            found.extend(_details(item))
        return found
    if isinstance(node, html.Details):
        found.append(node)
    children = getattr(node, "children", None)
    if children is not None:
        found.extend(_details(children))
    return found


def _summary_text(details) -> str:
    from dash import html
    for child in (details.children if isinstance(details.children, (list, tuple))
                  else [details.children]):
        if isinstance(child, html.Summary):
            return " ".join(_strings(child.children))
    return ""


def _body_text(details) -> str:
    from dash import html
    parts = []
    for child in (details.children if isinstance(details.children, (list, tuple))
                  else [details.children]):
        if isinstance(child, html.Summary):
            continue
        parts.extend(_strings(child))
    return " ".join(parts)


# ---------------------------------------------------------------------------
# 1. The rename — asserted on rendered output, not on source text
# ---------------------------------------------------------------------------

def test_the_display_name_leads_with_the_forcing():
    """One constant, so a half-rename is a compile-time problem not a UI one."""
    assert ENSEMBLE_MODEL_NAME == "ECMWF-Mamba Ensemble"


def test_the_quantile_fan_is_named_for_the_model():
    """Six traces carry the name: two band edges, two bands, q50 and the mean."""
    vm = VisualizationManager()
    fig = vm._add_ensemble_overlay(go.Figure(), _run(), unit="cfs")

    named = [t.name for t in fig.data if t.name]
    assert named, "the fan drew nothing"
    assert all(n.startswith(ENSEMBLE_MODEL_NAME) for n in named), named
    assert not any(OLD_NAME in n for n in named), named


def test_the_legend_entries_still_carry_their_issue_date():
    """The rename must not cost the structural guard it sits next to."""
    vm = VisualizationManager()
    fig = vm._add_ensemble_overlay(go.Figure(), _run("2026-12-15"), unit="cfs")
    shown = [t.name for t in fig.data if t.showlegend and t.name]
    assert shown
    assert all("issued 2026-12-15" in n for n in shown), shown


def test_the_freshness_badge_names_the_model():
    vm = VisualizationManager()
    fig = vm._add_ensemble_overlay(go.Figure(), _run("2026-12-15"), unit="cfs")
    text = " ".join(_strings(app_module.product_a_badge(fig)))
    assert f"{ENSEMBLE_MODEL_NAME} — issued 2026-12-15" in text, text
    assert OLD_NAME not in text, text


def test_the_empty_state_names_the_model():
    """Silence is not an acceptable empty state (B4) — and it names the model."""
    vm = VisualizationManager()
    fig = vm._add_ensemble_overlay(go.Figure(), [], unit="cfs")
    text = " ".join(_strings(app_module.product_a_badge(fig)))
    assert f"No {ENSEMBLE_MODEL_NAME} forecast available for this basin" in text, text
    assert OLD_NAME not in text, text


def test_the_adapter_labels_its_runs_with_the_display_name():
    """``model_label`` is legend vocabulary, so it moves with the display name."""
    import resid_cast.ensemble_forecast_adapter as efa
    assert efa.MODEL_LABEL == ENSEMBLE_MODEL_NAME


def test_the_adapter_keeps_its_internal_vocabulary():
    """The rename is display-only: the key, the route and the source are fixed."""
    from pathlib import Path
    import resid_cast.ensemble_forecast_adapter as efa
    assert efa._API_PREFIX == "/api/v1/ensemble-forecasts"
    assert "caravan_mamba_ens" in Path(efa.__file__).read_text()


def test_the_rail_toggle_names_the_model():
    panel = SimplifiedFilterPanel().create_filter_panel()
    text = " ".join(_strings(panel))
    assert f"{ENSEMBLE_MODEL_NAME} stations" in text, text
    assert OLD_NAME not in text


def test_nothing_in_the_rendered_layout_still_says_product_a():
    """The half-rename guard: a UI that names one thing two ways is worse than none.

    Asserted over the whole rendered layout, so a label, hint, tooltip or
    summary anywhere in the tree counts — not over source text, where the
    internals legitimately keep the old vocabulary.
    """
    offenders = [s for s in _strings(app_module.app.layout) if OLD_NAME in s]
    assert offenders == [], offenders


# ---------------------------------------------------------------------------
# 2. The collapsible descriptions
# ---------------------------------------------------------------------------

def test_every_forecast_source_has_a_collapsible_description():
    """One per source, using the rail's existing ``Details``/``Summary`` pattern."""
    panel = SimplifiedFilterPanel().create_filter_panel()
    summaries = [_summary_text(d) for d in _details(panel)]
    assert any(ENSEMBLE_MODEL_NAME in s for s in summaries), summaries
    assert any("NWRFC" in s and ENSEMBLE_MODEL_NAME not in s for s in summaries), summaries
    assert any("ResidCast" in s for s in summaries), summaries


def test_the_descriptions_are_collapsed_until_a_user_opens_them():
    """A rail is navigation; three paragraphs of prose expanded by default is not."""
    panel = SimplifiedFilterPanel().create_filter_panel()
    for details in _details(panel):
        assert not getattr(details, "open", False), _summary_text(details)


def _description_for(fragment: str) -> str:
    panel = SimplifiedFilterPanel().create_filter_panel()
    for details in _details(panel):
        if fragment in _summary_text(details):
            return _body_text(details)
    raise AssertionError(f"no description whose summary mentions {fragment!r}")


def test_the_ensemble_description_says_what_it_predicts_and_what_drives_it():
    body = _description_for(ENSEMBLE_MODEL_NAME)
    assert "14" in body, body            # 14-day horizon
    assert "ECMWF" in body, body         # the forcing it is named for
    assert "quantile" in body.lower(), body


def test_the_ensemble_description_refuses_the_member_spread_reading():
    """The caveat the owner made non-optional, in the rail and not only on a badge."""
    body = _description_for(ENSEMBLE_MODEL_NAME).lower()
    assert "not" in body
    assert "member" in body


def test_the_nwrfc_description_names_its_issuer_and_its_lag():
    """Written from what the code and the measured pipeline show, not from assumption.

    The lag is the honest part: DataOps pulls NOAA_RFC once a day at 02:30 PST,
    before NWRFC issues that Pacific day's runs, so the newest run on the
    dashboard is normally the previous Pacific day's.
    """
    body = _description_for("NWRFC")
    assert "River Forecast Center" in body, body
    assert "day" in body.lower(), body


def test_the_residcast_description_says_it_corrects_rather_than_replaces():
    body = _description_for("ResidCast")
    assert "NWRFC" in body, body
    assert "correct" in body.lower(), body


def test_the_ensemble_caveat_surfaces_the_services_own_wording():
    """Both self-documenting strings, verbatim, so the rail cannot drift."""
    rendered = " ".join(_strings(app_module.ensemble_model_caveat({
        "quantile_basis": SERVICE_QUANTILE_BASIS,
        "n_members_means": SERVICE_N_MEMBERS_MEANS,
    })))
    assert SERVICE_QUANTILE_BASIS in rendered, rendered
    assert SERVICE_N_MEMBERS_MEANS in rendered, rendered


def test_the_caveat_says_the_service_is_silent_rather_than_inventing_wording():
    """A confidently wrong caveat is worse than an absent one."""
    rendered = " ".join(_strings(app_module.ensemble_model_caveat({})))
    assert SERVICE_QUANTILE_BASIS not in rendered
    assert "vincent" not in rendered.lower()
    assert "not reporting" in rendered.lower(), rendered


def test_the_caveat_tolerates_a_service_that_returns_nothing_at_all():
    """An outage must leave a rail that still renders (CLAUDE.md: fail friendly)."""
    for meta in (None, [], "", {"quantile_basis": None}):
        rendered = " ".join(_strings(app_module.ensemble_model_caveat(meta)))
        assert "not reporting" in rendered.lower(), (meta, rendered)


def test_the_caveat_is_wired_into_the_rail():
    """The placeholder the callback fills is actually in the tree, exactly once."""
    ids = [s for s in _strings_with_ids(app_module.app.layout)
           if s == "ensemble-model-caveat"]
    assert ids == ["ensemble-model-caveat"], ids


def _strings_with_ids(node) -> list[str]:
    """Like ``_strings`` but ids only — used to prove the placeholder exists."""
    out: list[str] = []
    if isinstance(node, (list, tuple)):
        for item in node:
            out.extend(_strings_with_ids(item))
        return out
    node_id = getattr(node, "id", None)
    if isinstance(node_id, str):
        out.append(node_id)
    children = getattr(node, "children", None)
    if children is not None:
        out.extend(_strings_with_ids(children))
    return out
