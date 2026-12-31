"""
`--all-forecasts` station selection for rebuild_plots / rebuild_pngs.

Spec: section S (S1-S3) of
docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md.
S4 is covered in tests/test_png_all_forecasts.py.

Everything is mocked; cache directories point at tmp_path.
"""

import argparse
import logging
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT))

import manage_cache as mc  # noqa: E402

BOTH = "14187500"            # NWRFC/ResidCast and Mamba
NWRFC_ONLY = "14185000"      # NWRFC/ResidCast forecast only
MAMBA_ONLY = "14182500"
CANADIAN = "08NA002"         # Mamba only
CROSSWALK_ONLY = "13335050"  # in the raw crosswalk, no forecast anywhere
NO_FORECAST = "14160000"
OFF_DASHBOARD_NWRFC = "99999991"
OFF_DASHBOARD_MAMBA = "99999992"

ALL_FORECASTS = sorted([BOTH, NWRFC_ONLY, MAMBA_ONLY, CANADIAN])
CROSSWALK_UNION = sorted([BOTH, NWRFC_ONLY, CROSSWALK_ONLY])
COMMANDS = ["rebuild_plots", "rebuild_pngs"]


@pytest.fixture
def dm(monkeypatch):
    dm = MagicMock()
    dm.load_regional_gauges.return_value = pd.DataFrame({
        "station_number": [BOTH, NWRFC_ONLY, MAMBA_ONLY, CANADIAN,
                           CROSSWALK_ONLY, NO_FORECAST],
        "is_active": [True] * 6,
    })
    dm.get_forecast_station_ids.return_value = {BOTH, NWRFC_ONLY, OFF_DASHBOARD_NWRFC}
    dm.get_product_a_station_ids.return_value = {
        BOTH, MAMBA_ONLY, CANADIAN, OFF_DASHBOARD_MAMBA}
    dm.get_resid_cast_station_ids.return_value = {BOTH, NWRFC_ONLY}
    monkeypatch.setattr(mc, "_load_nwrfc_usgs_ids", lambda: {BOTH, CROSSWALK_ONLY})
    return dm


def _select(dm, **flags):
    args = dict(site=None, all_stations=False, active=False, nwrfc=False,
                forecast=False, all_forecasts=False)
    args.update(flags)
    return sorted(mc._build_station_list(argparse.Namespace(**args), dm))


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


# ── S1: arguments ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("command", COMMANDS)
def test_all_forecasts_flag_parses_and_defaults_to_false(command):
    parser = mc._build_parser()
    assert parser.parse_args([command]).all_forecasts is False
    assert parser.parse_args([command, "--all-forecasts"]).all_forecasts is True


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("other", [["--nwrfc"], ["--site", BOTH]])
def test_all_forecasts_is_mutually_exclusive_with_nwrfc_and_site(command, other, capsys):
    with pytest.raises(SystemExit):
        mc._build_parser().parse_args([command, "--all-forecasts", *other])
    # Any unknown flag also exits, so require argparse's conflict message.
    assert "not allowed with" in capsys.readouterr().err


# ── S1/S2: selection ──────────────────────────────────────────────────────────

def test_all_forecasts_selects_dashboard_stations_with_any_forecast(dm, caplog):
    """Union of both sources: Mamba-only and Canadian ids in; off-dashboard,
    crosswalk-only and forecast-less ids out; no duplicates; no warning."""
    with caplog.at_level(logging.WARNING):
        assert _select(dm, all_forecasts=True) == ALL_FORECASTS
    assert _warnings(caplog) == []


# The spec does not fix the wording that "names" a source, so any of the names
# the project uses for it is accepted.
@pytest.mark.parametrize("empty_getter, expected, name", [
    ("get_product_a_station_ids", [BOTH, NWRFC_ONLY],
     r"mamba|product.?a|ensemble"),
    ("get_forecast_station_ids", [BOTH, MAMBA_ONLY, CANADIAN],
     r"nwrfc|resid.?cast|get_forecast_station_ids"),
])
def test_one_empty_source_keeps_the_other_and_warns_naming_it(
        dm, caplog, empty_getter, expected, name):
    getattr(dm, empty_getter).return_value = set()
    with caplog.at_level(logging.WARNING):
        assert _select(dm, all_forecasts=True) == sorted(expected)
    assert any(re.search(name, m, re.I) for m in _warnings(caplog)), _warnings(caplog)


# ── S3: existing flags (regression guards, pass before implementation) ────────

@pytest.mark.parametrize("flag, expected", [
    ("nwrfc", sorted([BOTH, NWRFC_ONLY])),
    ("forecast", CROSSWALK_UNION),
])
def test_existing_flags_keep_their_meaning_and_never_ask_for_mamba(dm, flag, expected):
    assert _select(dm, **{flag: True}) == expected
    dm.get_product_a_station_ids.assert_not_called()


# ── S2/S3: commands ───────────────────────────────────────────────────────────

@pytest.fixture
def run_command(dm, tmp_path, monkeypatch):
    """Run a rebuild command with stubbed workers; return the sites processed."""
    from usgs_dashboard.components import viz_manager
    from usgs_dashboard.data import plot_cache_manager, png_cache_manager

    monkeypatch.setattr(mc, "_get_data_manager", lambda: dm)
    monkeypatch.setattr(viz_manager, "get_visualization_manager", MagicMock())
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    monkeypatch.setattr(plot_cache_manager, "list_cached", lambda: [NO_FORECAST])

    processed = []

    def plot_one(site_id, *_args, **_kwargs):
        processed.append(site_id)
        return site_id, "rebuilt", 0.0

    def png_one(site_id, *_args, **_kwargs):
        processed.append(site_id)
        return site_id, "rebuilt", 0.0, True

    monkeypatch.setattr(mc, "_rebuild_plot_one", plot_one)
    monkeypatch.setattr(mc, "_rebuild_png_one", png_one)

    def run(command, all_forecasts):
        args = mc._build_parser().parse_args([command, "--workers", "1"])
        # Set directly so these tests exercise the command, not the parser.
        args.all_forecasts = all_forecasts
        getattr(mc, f"cmd_{command}")(args)
        return sorted(processed)

    return run


@pytest.mark.parametrize("command", COMMANDS)
def test_command_processes_every_forecast_station_with_all_forecasts(run_command, command):
    assert run_command(command, all_forecasts=True) == ALL_FORECASTS


@pytest.mark.parametrize("command, expected", [
    ("rebuild_plots", CROSSWALK_UNION),
    ("rebuild_pngs", [NO_FORECAST]),  # every JSON-cached station
])
def test_command_without_a_flag_keeps_its_default_selection(
        run_command, dm, command, expected):
    assert run_command(command, all_forecasts=False) == expected
    dm.get_product_a_station_ids.assert_not_called()
