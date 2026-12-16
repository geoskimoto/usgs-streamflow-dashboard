"""Staleness badge and empty state for the ECMWF-Mamba Ensemble (task B4).

This is the task that makes ARCHITECTURE.md 6.4/6.6 unrepeatable on screen: a
sibling endpoint served a three-month-old forecast as current with no age
field, and the dashboard rendered it without question.

Two rules are enforced here:

* **Every forecast view shows its age.** "issued YYYY-MM-DD" always, plus
  "N days old" once past the 2-day threshold.
* **Silence is not an acceptable empty state.** No forecast must read as an
  explicit "no forecast", never as a plot that simply has no fan on it.

The badge is derived from ``fig.layout.meta['product_a']`` rather than from a
fresh adapter call, so it describes *what was drawn*. The fast path serves
figures from ``plot_cache_manager``, where a separately-fetched freshness block
could easily be newer than the traces on screen -- which is the same class of
mistake as 6.6, one layer down.
"""
from __future__ import annotations

import re

import pandas as pd
import plotly.graph_objects as go
import pytest

import app as app_module
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.utils.config import ENSEMBLE_MODEL_NAME

FORBIDDEN = re.compile(r"member|spread|uncertainty", re.IGNORECASE)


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


def _run(issue_date="2026-12-15", age_days=0, stale=False, stale_reason=None,
         missing=None):
    return [{
        "run_date": issue_date,
        "model_label": "ECMWF-Mamba Ensemble",
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": _frame(),
        "units": "cfs",
        "run": {"issue_date": issue_date},
        "freshness": {
            "as_of": "2026-12-15T14:18:59Z",
            "age_days": age_days,
            "stale": stale,
            "stale_reason": stale_reason,
            "stale_threshold_days": 2,
            "expected_issue_date": "2026-12-15",
            "missing_issue_dates": missing or [],
        },
        "quantile_basis": "vincent_average_over_8_checkpoints",
        "n_members_means": "weather ensemble member count, not a quantile member count",
        "prediction_kind": "quantile_vincent",
        "status": "ok",
    }]


def _figure(entries):
    return VisualizationManager()._add_ensemble_overlay(go.Figure(), entries)


def _text(component) -> str:
    """Flatten a Dash component tree to its visible text, plus title tooltips."""
    out = []

    def walk(node):
        if node is None or isinstance(node, (int, float, bool)):
            return
        if isinstance(node, str):
            out.append(node)
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
            return
        title = getattr(node, "title", None)
        if isinstance(title, str):
            out.append(title)
        walk(getattr(node, "children", None))

    walk(component)
    return " ".join(out)


# ---------------------------------------------------------------------------
# The three states the brief names
# ---------------------------------------------------------------------------

def test_fresh_badge_shows_the_issue_date_and_no_age():
    badge = app_module.product_a_badge(_figure(_run(age_days=0)))
    text = _text(badge)
    assert "issued 2026-12-15" in text
    assert "days old" not in text


def test_stale_badge_shows_the_issue_date_and_how_old():
    badge = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-10", age_days=5, stale=True,
                     stale_reason="5 days behind expected"))
    )
    text = _text(badge)
    assert "issued 2026-12-10" in text
    assert "5 days old" in text


def test_absent_forecast_says_so_explicitly():
    """Not an empty plot with no explanation -- a sentence."""
    text = _text(app_module.product_a_badge(_figure([])))
    assert f"No {ENSEMBLE_MODEL_NAME} forecast available for this basin" in text


def test_absent_forecast_claims_no_issue_date():
    text = _text(app_module.product_a_badge(_figure([])))
    assert "issued" not in text


def test_a_figure_that_predates_the_layer_does_not_claim_a_forecast():
    """A plot_cache entry written before this feature carries no product_a key.

    It must read as "no forecast" -- understating is safe, claiming currency
    for traces that are not on the figure is exactly 6.6.
    """
    text = _text(app_module.product_a_badge(go.Figure()))
    assert f"No {ENSEMBLE_MODEL_NAME} forecast available for this basin" in text
    assert "issued" not in text


def test_a_one_day_stale_run_is_singular():
    badge = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-14", age_days=1, stale=True,
                     stale_reason="behind"))
    )
    assert "1 day old" in _text(badge)
    assert "1 days old" not in _text(badge)


# ---------------------------------------------------------------------------
# Stale is visually marked, not just worded
# ---------------------------------------------------------------------------

def test_a_stale_badge_is_coloured_as_a_warning():
    fresh = app_module.product_a_badge(_figure(_run()))
    stale = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-10", age_days=5, stale=True,
                     stale_reason="behind"))
    )

    def _colours(node, acc):
        if node is None or isinstance(node, (str, int, float, bool)):
            return acc
        if isinstance(node, (list, tuple)):
            for item in node:
                _colours(item, acc)
            return acc
        colour = getattr(node, "color", None)
        if isinstance(colour, str):
            acc.append(colour)
        _colours(getattr(node, "children", None), acc)
        return acc

    assert _colours(fresh, []) != _colours(stale, [])


def test_the_stale_reason_is_surfaced_not_swallowed():
    badge = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-10", age_days=5, stale=True,
                     stale_reason="latest issue_date is 5 days behind expected",
                     missing=["2026-12-11", "2026-12-12"]))
    )
    assert "5 days behind expected" in _text(badge)


def test_missing_issue_dates_are_reported_when_present():
    badge = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-10", age_days=5, stale=True,
                     stale_reason="behind", missing=["2026-12-11", "2026-12-12"]))
    )
    assert "2 missing issue dates" in _text(badge)


def test_no_missing_issue_dates_are_not_mentioned():
    assert "missing" not in _text(app_module.product_a_badge(_figure(_run()))).lower()


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------

def test_the_badge_never_says_member_spread_or_uncertainty():
    for entries in (_run(), _run(issue_date="2026-12-10", age_days=5, stale=True,
                                 stale_reason="behind"), []):
        text = _text(app_module.product_a_badge(_figure(entries)))
        # "weather ensemble member count, not a quantile member count" is the
        # service's own wording and is allowed verbatim; nothing else may use
        # these words.
        stripped = text.replace(
            "weather ensemble member count, not a quantile member count", "")
        assert not FORBIDDEN.search(stripped), stripped


def test_the_badge_surfaces_quantile_basis_verbatim():
    text = _text(app_module.product_a_badge(_figure(_run())))
    assert "vincent_average_over_8_checkpoints" in text
    assert "weather ensemble member count, not a quantile member count" in text


# ---------------------------------------------------------------------------
# Badge and figure can never disagree
# ---------------------------------------------------------------------------

def test_the_badge_survives_a_plot_cache_round_trip():
    """plot_cache_manager stores fig.to_dict() as JSON and rebuilds with
    go.Figure(). A cached plot must still state its real age.
    """
    original = _figure(_run(issue_date="2026-12-10", age_days=5, stale=True,
                            stale_reason="behind"))
    restored = go.Figure(original.to_dict())
    assert _text(app_module.product_a_badge(restored)) == \
        _text(app_module.product_a_badge(original))


@pytest.mark.parametrize("entries", [
    [],
    _run(),
    _run(issue_date="2026-12-10", age_days=5, stale=True, stale_reason="behind"),
])
def test_a_drawn_fan_always_has_a_dated_badge_and_vice_versa(entries):
    """The structural guard: no ensemble trace without an issue date on screen,
    and no claimed issue date without traces behind it.
    """
    fig = _figure(entries)
    drawn = [t for t in fig.data if (t.name or "").startswith("ECMWF-Mamba Ensemble")]
    text = _text(app_module.product_a_badge(fig))
    if drawn:
        issue_date = entries[0]["run"]["issue_date"]
        assert f"issued {issue_date}" in text
    else:
        assert "issued" not in text


def test_an_undated_run_draws_nothing_and_badges_nothing():
    fig = _figure(_run(issue_date=""))
    assert len(fig.data) == 0
    assert "issued" not in _text(app_module.product_a_badge(fig))


def test_a_negative_run_draws_nothing_and_badges_no_forecast():
    """A -50 cfs fan must not be drawable, and the UI must say there is none."""
    entries = _run()
    entries[0]["data"].loc[2, "q05"] = -50.0
    fig = _figure(entries)
    assert len(fig.data) == 0
    assert f"No {ENSEMBLE_MODEL_NAME} forecast available for this basin" in \
        _text(app_module.product_a_badge(fig))


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_the_plot_callback_fetches_the_product_a_forecast():
    import inspect
    src = inspect.getsource(app_module.update_multi_plots)
    assert "get_ensemble_forecasts" in src
    assert "ensemble_data=" in src


def test_the_card_header_carries_the_badge():
    import inspect
    src = inspect.getsource(app_module.update_multi_plots)
    assert "product_a_badge" in src


def test_the_ui_does_not_decide_staleness_for_itself():
    """The service owns the threshold (stale_threshold_days: 2).

    A second copy of "2 days" in the UI would drift from it silently. So a run
    the service reports as fresh must not be badged old, however large age_days
    happens to be -- and the reverse.
    """
    not_stale_but_old = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-10", age_days=5, stale=False))
    )
    assert "days old" not in _text(not_stale_but_old)

    stale_but_young = app_module.product_a_badge(
        _figure(_run(issue_date="2026-12-14", age_days=1, stale=True,
                     stale_reason="an issue was skipped"))
    )
    assert "1 day old" in _text(stale_but_young)
