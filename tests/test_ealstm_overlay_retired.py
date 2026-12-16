"""The EA-LSTM precip-runoff overlay is retired, and the others are not.

The EA-LSTM product was decommissioned 2026-12-09: 100,504 of its 106,218
stored predictions are negative (min -2280.59 cfs), because both of its live
code paths skipped the target denormalisation. precip-runoff-cast now answers
410 Gone on the route this overlay read.

Two things need pinning, and the second is the one that costs if it breaks:

  1. The wiring is gone -- adapter, overlay method, callback call and the
     ``precip_runoff_data`` parameter chain. A half-removal leaves a dead
     keyword that a later edit can quietly re-thread.
  2. **The three surviving overlays still render.** The removal cut lines out
     of ``add_forecast_layers`` and ``create_streamflow_plot``, which four
     recent tasks also changed (the quantile fan, render-time overlays, dated
     thumbnails, the ECMWF-Mamba rename). Deleting one overlay by slicing a
     shared call site is exactly how a neighbour goes missing.
"""
import pandas as pd
import plotly.graph_objects as go


def _run(label, key, source, start="2026-09-22"):
    dates = pd.date_range(start, periods=8, freq="D")
    return [{
        "run_date": start,
        "model_label": label,
        "model_key": key,
        "source": source,
        "data": pd.DataFrame({
            "datetime": dates,
            "discharge_cfs": [1000.0 + i * 25 for i in range(8)],
        }),
    }]


def _vm():
    from usgs_dashboard.components.viz_manager import VisualizationManager
    return VisualizationManager()


# --------------------------------------------------------------------------- #
# 1. The EA-LSTM wiring is gone                                                 #
# --------------------------------------------------------------------------- #

def test_the_precip_overlay_method_is_gone():
    assert not hasattr(_vm(), "_add_precip_overlay")


def test_the_precip_runoff_adapter_module_is_gone():
    import pytest
    with pytest.raises(ImportError):
        __import__("resid_cast.precip_runoff_adapter")


def test_the_app_holds_no_precip_adapter():
    """The module-level singleton and its callback call are both removed."""
    import app as app_module
    assert not hasattr(app_module, "_precip_adapter")
    assert not hasattr(app_module, "PrecipRunoffAdapter")


def test_no_overlay_entry_point_still_accepts_precip_runoff_data():
    """A dead keyword left on these signatures is an invitation to re-thread
    it. Checked on all three, because the parameter was passed down a chain."""
    import inspect

    vm = _vm()
    for name in ("create_streamflow_plot", "create_fast_water_year_plot",
                 "add_forecast_layers"):
        params = inspect.signature(getattr(vm, name)).parameters
        assert "precip_runoff_data" not in params, name


def test_no_station_is_still_flagged_for_ealstm():
    """config/resid_cast_stations.json is excluded from deploy.sh, which is why
    dev kept 37 stations flagged and went on asking for negative traces long
    after production stopped. Zero in both trees now."""
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "config" / "resid_cast_stations.json"
    with open(path) as f:
        cfg = json.load(f)

    assert cfg, "config failed to load -- the assertion below would pass vacuously"
    assert [k for k, v in cfg.items() if v.get("ealstm_available")] == []


# --------------------------------------------------------------------------- #
# 2. The surviving overlays still render                                        #
# --------------------------------------------------------------------------- #

def test_resid_cast_overlay_still_renders():
    fig = _vm()._add_resid_cast_overlay(go.Figure(), _run("ResidCast", "xgboost/raw", "resid_cast"))
    assert len(fig.data) == 1


def test_blended_overlay_still_renders():
    fig = _vm()._add_blended_overlay(go.Figure(), _run("Blended", "blended", "model_blender"))
    assert len(fig.data) == 1


def test_nwrfc_forecast_overlay_still_renders():
    fig = _vm()._add_forecast_overlay(go.Figure(), _run("NWRFC", "nwrfc", "nwrfc"))
    assert len(fig.data) >= 1


def test_add_forecast_layers_draws_nwrfc_resid_cast_and_blended_together():
    """The integration the removal actually touched: one call site, three
    overlays that have to survive it. Asserted by trace count, so a layer that
    silently stops drawing is caught even if no exception is raised."""
    fig = _vm().add_forecast_layers(
        go.Figure(),
        forecast_data=_run("NWRFC", "nwrfc", "nwrfc"),
        resid_cast_data=_run("ResidCast", "xgboost/raw", "resid_cast"),
        blended_data=_run("Blended", "blended", "model_blender"),
        ensemble_data=None,
    )
    names = " ".join(t.name or "" for t in fig.data)
    assert "NWRFC" in names
    assert "ResidCast" in names or "xgboost" in names.lower()
    assert "Blended" in names


def test_the_ensemble_overlay_is_still_called_unconditionally():
    """ECMWF-Mamba records "no forecast" as a fact rather than as silence, so
    it runs even with ensemble_data=None. Removing a sibling overlay must not
    have folded it into a truthiness check."""
    fig = _vm().add_forecast_layers(go.Figure(), ensemble_data=None)
    assert fig.layout.meta is not None
    assert "product_a" in fig.layout.meta
