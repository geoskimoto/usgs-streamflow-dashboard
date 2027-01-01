"""A forecast station with no flow data this water year still gets a hover PNG.

Spec: section N (N1-N5) of
docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md.
Written before the implementation, by an agent that does not implement it.

Builders and the frozen clock come from test_png_all_forecasts. No image is
rendered and both cache directories point at tmp_path. Discharge is in cfs.
"""
from __future__ import annotations

import base64
import logging
import re
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

import manage_cache as mc
from test_png_all_forecasts import (  # noqa: F401  (_environment is an autouse fixture)
    ALL, ISSUED, LABEL, SITE, SOURCE, _base, _dm, _environment, _observed, _stamps, _texts,
)
from usgs_dashboard.components import viz_manager
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager

FORECAST_ACCESSORS = ("get_nwrfc_forecasts", "get_resid_cast_forecasts",
                      "get_ensemble_forecasts")


def _statistics(scale: float = 1.0) -> pd.DataFrame:
    levels = {"q03": 50, "q10": 100, "q25": 200, "q50": 300, "q75": 400, "q90": 500,
              "q97": 700, "mean": 320, "median": 300}
    return pd.DataFrame({"day_of_wy": range(1, 367),
                         **{k: [v * scale] * 366 for k, v in levels.items()}})


def _station(models=ALL, current=None, statistics=None) -> MagicMock:
    """A data manager for a station; by default no current-year flow, with history."""
    dm = _dm(models)
    dm.get_current_year_data.return_value = pd.DataFrame() if current is None else current
    dm.get_flow_statistics.return_value = _statistics() if statistics is None else statistics
    return dm


def _y(trace) -> set:
    """y values; a figure that went through JSON may hold them base64-encoded."""
    y = trace.y
    if isinstance(y, dict):
        y = np.frombuffer(base64.b64decode(y["bdata"]), dtype=y["dtype"])
    return set() if y is None else {float(v) for v in y}


@pytest.fixture
def rebuild(monkeypatch):
    """Run the real `_rebuild_png_one`; return (status, figures handed to save)."""
    def run(dm):
        saved = []
        monkeypatch.setattr(png_cache_manager, "save",
                            lambda site_id, figure: saved.append(figure) or True)
        status = mc._rebuild_png_one(SITE, dm, VisualizationManager(), force=True)[1]
        return status, saved
    return run


# --- N1, N2 ----------------------------------------------------------------

@pytest.mark.parametrize("history", [True, False], ids=["with_history", "without_history"])
def test_n1_n2_forecasts_are_published_on_an_uncached_in_memory_base(rebuild, history):
    dm = _station(statistics=None if history else pd.DataFrame())

    status, saved = rebuild(dm)

    assert status == "rebuilt"
    (fig,) = saved
    assert _stamps(fig) == {SOURCE[m]: ISSUED[m] for m in ALL}
    # Exactly the dated key entries: no special note about the missing flow.
    assert sorted(_texts(fig)) == sorted(LABEL.values())
    assert png_cache_manager.undated_forecast_traces(fig) == []
    # q50 = 300 cfs is history; every forecast is at 1000 cfs.
    has_history = any(300.0 in _y(t) for t in fig.data)
    assert has_history is history
    assert not plot_cache_manager.exists(SITE), "N2: the base must not be cached"


def test_n1_y_limit_follows_the_forecast_not_the_bands(rebuild):
    status, saved = rebuild(_station(("resid_cast",), statistics=_statistics(100.0)))

    assert status == "rebuilt"
    low, high = saved[0].layout.yaxis.range
    assert low == 0
    assert high == pytest.approx(1100.0)            # 1.10 x 1000; q97 is 70,000


# --- N3 --------------------------------------------------------------------

def test_n3_without_a_forecast_nothing_is_published_or_cached(rebuild):
    dm = _station(())

    assert rebuild(dm) == ("no_json", [])
    assert not plot_cache_manager.exists(SITE)
    # Tells "tried and found no forecast" from "gave up because there is no JSON".
    dm.get_nwrfc_forecasts.assert_called()


# --- N4 --------------------------------------------------------------------

@pytest.mark.parametrize("current", [_observed(), MagicMock()],
                         ids=["current_data", "not_a_dataframe"])
def test_n4_missing_json_is_still_no_json_without_a_forecast_fetch(rebuild, current):
    dm = _station(current=current)

    assert rebuild(dm) == ("no_json", [])
    for accessor in FORECAST_ACCESSORS:
        getattr(dm, accessor).assert_not_called()


def test_n4_a_json_entry_is_used_even_when_current_data_is_empty(rebuild):
    plot_cache_manager.save(SITE, _base(_observed(637.0)))

    status, saved = rebuild(_station())

    assert status == "rebuilt"
    (current,) = [t for t in saved[0].data if "(Current)" in (t.name or "")]
    assert _y(current) == {637.0}


# --- N5 --------------------------------------------------------------------

def test_n5_plot_worker_returns_no_data_and_logs_below_warning(caplog):
    with caplog.at_level(logging.DEBUG):
        status = mc._rebuild_plot_one(SITE, _station(), VisualizationManager(), force=True)[1]

    assert status == "no_data"
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert not plot_cache_manager.exists(SITE)


def test_n5_plot_worker_still_reports_a_real_failure_as_error():
    dm = _station()
    dm.get_current_year_data.side_effect = RuntimeError("down")
    assert mc._rebuild_plot_one(SITE, dm, VisualizationManager(), force=True)[1] == "error"


@pytest.mark.parametrize("statuses, no_data, errors, exit_code", [
    (["no_data", "no_data"], 2, 0, 0),
    (["no_data", "no_data", "no_data", "error"], 3, 1, 1),
], ids=["only_no_data", "with_a_real_error"])
def test_n5_command_counts_no_data_separately_and_only_errors_exit_1(
        monkeypatch, capsys, statuses, no_data, errors, exit_code):
    outcome = {f"1418750{i}": status for i, status in enumerate(statuses)}
    monkeypatch.setattr(mc, "_get_data_manager", MagicMock())
    monkeypatch.setattr(viz_manager, "get_visualization_manager", MagicMock())
    monkeypatch.setattr(mc, "_build_station_list", lambda *_: list(outcome))
    monkeypatch.setattr(mc, "_rebuild_plot_one", lambda sid, *_a, **_k: (sid, outcome[sid], 0.0))

    code = 0
    try:
        mc.cmd_rebuild_plots(mc._build_parser().parse_args(["rebuild_plots", "--workers", "1"]))
    except SystemExit as exc:
        code = exc.code or 0

    out = capsys.readouterr().out
    assert code == exit_code
    # The label's exact wording is not in the spec: "no_data=2", "no data: 2", ...
    assert re.search(rf"no[_ -]?data\s*[=:]\s*{no_data}\b", out, re.I), out
    assert re.search(rf"errors?\s*[=:]\s*{errors}\b", out, re.I), out
