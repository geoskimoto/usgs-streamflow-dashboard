"""ResidCast stations pair with their own NWRFC point, and a finished run is not drawn.

Spec: docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md,
requirements S5, S5b, S5c and S6. Written before the implementation, by an agent that does
not implement it.

S5 reads the real JSON files, read-only. No database, no network, no rendering.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import manage_cache as mc
from dataops_adapter.db_adapter import DirectDBAdapter
from resid_cast.recent_verification_client import RecentVerificationClient
from tests.test_png_all_forecasts import (
    SITE, _base, _day, _dm, _environment, _publish, _run, _snapshot, _stamps, _texts)
from usgs_dashboard.components.viz_manager import VisualizationManager

# `_environment` is an autouse fixture: importing it freezes manage_cache's clock
# at 2026-12-15 and points the plot and PNG caches at tmp_path in this module too.
__all__ = ["_environment"]

ROOT = Path(__file__).resolve().parent.parent

CORRECTED = {"HAHW1": "12105900", "BELM8": "12353000", "DGGI1": "13052200",
             "HALI1": "13139510", "MFPI1": "13237920", "MCZO3": "14163900"}
NEIGHBOURS = {"12340500": "ABOM8", "13055000": "TEAI1", "13246000": "BNKI1",
              "14162500": "VIDO3", "12106700": "GPUW1", "12488500": "AMRW1"}
REMOVED = ("ARLW1", "CTAW1", "CSDI1", "CENW1", "MYKO3", "HLKW1", "RSBO3", "CLFW1")


def _load(relative: str) -> dict:
    return json.loads((ROOT / relative).read_text())


def _db_lookup(usgs_id: str):
    # __init__ connects to PostgreSQL; the lookup itself only reads the JSON file.
    return DirectDBAdapter.__new__(DirectDBAdapter)._get_nwrfc_code(usgs_id)


def _client_lookup(usgs_id: str):
    return RecentVerificationClient().nwrfc_id_for_site(usgs_id)


both_resolvers = pytest.mark.parametrize(
    "resolve", [_db_lookup, _client_lookup], ids=["db_adapter", "verification_client"])


# ---------------------------------------------------------------------------
# S5 -- the crosswalk agrees with the ResidCast station config
# ---------------------------------------------------------------------------

def test_s5_crosswalk_maps_every_modelled_station_to_its_own_gauge():
    crosswalk = _load("data/nwrfc_usgs_crosswalk.json")
    modelled = {usgs: entry["nwrfc_id"]
                for usgs, entry in _load("config/resid_cast_stations.json").items()
                if entry["models"]}
    assert len(modelled) > 200                          # guards against a vacuous loop

    wrong = {code: {"config": usgs, "crosswalk": crosswalk.get(code)}
             for usgs, code in modelled.items() if crosswalk.get(code) != usgs}
    assert wrong == {}


@pytest.mark.parametrize("code, usgs_id", CORRECTED.items())
def test_s5_corrected_code_maps_to_its_gauge(code, usgs_id):
    assert _load("data/nwrfc_usgs_crosswalk.json")[code] == usgs_id


@both_resolvers
@pytest.mark.parametrize("code, usgs_id", CORRECTED.items())
def test_s5_corrected_gauge_resolves_to_its_code(resolve, code, usgs_id):
    assert resolve(usgs_id) == code


@both_resolvers
@pytest.mark.parametrize("usgs_id, code", NEIGHBOURS.items())
def test_s5_neighbouring_gauge_resolves_to_its_own_code(resolve, usgs_id, code):
    assert resolve(usgs_id) == code


# ---------------------------------------------------------------------------
# S5b -- both resolvers return the config's code, whatever the file order
# ---------------------------------------------------------------------------

@both_resolvers
def test_s5b_every_modelled_station_resolves_to_its_config_code(resolve):
    modelled = {usgs: entry["nwrfc_id"]
                for usgs, entry in _load("config/resid_cast_stations.json").items()
                if entry["models"]}
    assert len(modelled) > 200                          # guards against a vacuous loop

    resolved = {usgs: resolve(usgs) for usgs in modelled}
    wrong = {usgs: {"config": code, "resolved": resolved[usgs]}
             for usgs, code in modelled.items() if resolved[usgs] != code}
    assert wrong == {}


@pytest.mark.parametrize("code", REMOVED)
def test_s5b_code_without_an_established_gauge_is_not_in_the_crosswalk(code):
    assert code not in _load("data/nwrfc_usgs_crosswalk.json")


# ---------------------------------------------------------------------------
# S6 -- a ResidCast run that has already ended
# ---------------------------------------------------------------------------

def _run_ending(offset: int) -> dict:
    """A 12-day ResidCast run whose last forecast day is `offset` days from today."""
    run = _run("resid_cast", issue=_day(offset - 11).date().isoformat())
    assert run["data"]["datetime"].max() == _day(offset)
    return run


@pytest.mark.parametrize("last_day", [-84, -1], ids=["months_ago", "yesterday"])
def test_s6_a_run_that_ended_before_today_is_not_drawn(last_day):
    dm = _dm()
    dm.get_resid_cast_forecasts.return_value = [_run_ending(last_day)]
    fig = _base()
    before = _snapshot(fig)

    assert mc._add_dated_resid_cast_forecast(fig, VisualizationManager(), dm, SITE) is False
    assert _snapshot(fig) == before                     # no trace and no key entry


@pytest.mark.parametrize("last_day", [0, 1], ids=["today", "tomorrow"])
def test_s6_a_run_that_reaches_today_is_drawn(last_day):
    """The clock is at noon and the last forecast day is a midnight stamp: compare days."""
    run = _run_ending(last_day)
    dm = _dm()
    dm.get_resid_cast_forecasts.return_value = [run]
    fig = _base()
    n = len(fig.data)

    assert mc._add_dated_resid_cast_forecast(fig, VisualizationManager(), dm, SITE) is True
    assert len(fig.data) == n + 1
    assert _texts(fig) == [f"ResidCast · {run['run_date']}"]


def test_s6_the_published_image_keeps_the_other_forecasts(monkeypatch):
    dm = _dm(("nwrfc", "ecmwf_mamba"))
    dm.get_resid_cast_forecasts.return_value = [_run_ending(-1)]

    fig, _ = _publish(monkeypatch, dm)

    assert set(_stamps(fig)) == {"NWRFC", "ECMWF-Mamba"}
    assert not any("ResidCast" in text for text in _texts(fig))
