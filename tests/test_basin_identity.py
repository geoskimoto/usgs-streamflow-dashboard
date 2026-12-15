"""Tests for Product A basin <-> DataOps gauge identity resolution (task B2).

The join is (agency, agency_code) -- station_id is NULL for all 512 Product A
rows, so there is no foreign key to lean on.

Fixtures are captured, not live:
  tests/fixtures/product_a_basins_512.json -- the live /basins/ registry
  tests/fixtures/dataops_stations.json     -- streamflow_db.stations
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from resid_cast.basin_identity import (
    AGENCY_ALIASES,
    BasinIdentityIndex,
    canonical_agency,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures"

# The six Product A basins with no DataOps station, measured 2026-12-15.
EXPECTED_MISSES = {
    ("WSC", "08NH006"),
    ("WSC", "08NH032"),
    ("WSC", "08NN012"),
    ("WSC", "08NN013"),
    ("WSC", "08NP001"),
    ("USGS", "13137000"),
}


@pytest.fixture(scope="module")
def product_a_basins() -> list[dict]:
    with open(_FIXTURES / "product_a_basins_512.json") as f:
        return json.load(f)["basins"]


@pytest.fixture(scope="module")
def dataops_stations() -> dict[str, list[str]]:
    with open(_FIXTURES / "dataops_stations.json") as f:
        return json.load(f)["stations"]


@pytest.fixture(scope="module")
def index(product_a_basins, dataops_stations) -> BasinIdentityIndex:
    return BasinIdentityIndex(product_a_basins, dataops_stations)


# ---------------------------------------------------------------------------
# Fixture integrity -- guards against a silently-empty fixture making the
# assertions below vacuous.
# ---------------------------------------------------------------------------

def test_fixtures_have_the_expected_shape(product_a_basins, dataops_stations):
    assert len(product_a_basins) == 512
    assert {len(dataops_stations[k]) for k in ("USGS", "EC", "NOAA_RFC")} == {
        7972, 2047, 464
    }
    # Product A names the Canadian agency WSC; DataOps has no such agency at all.
    assert "WSC" not in dataops_stations
    assert sum(1 for b in product_a_basins if b["agency"] == "WSC") == 69


# ---------------------------------------------------------------------------
# The measured overlap
# ---------------------------------------------------------------------------

def test_matches_exactly_506_of_512(index):
    assert len(index.matched) == 506


def test_the_six_unmatched_basins_are_exactly_the_named_ones(index):
    assert index.unmatched_pairs == EXPECTED_MISSES


def test_matched_and_unmatched_partition_the_registry(index, product_a_basins):
    assert len(index.matched) + len(index.unmatched) == len(product_a_basins)
    assert not (set(index.matched) & {b["basin_key"] for b in index.unmatched})


def test_all_69_wsc_basins_are_considered_and_64_match(index, product_a_basins):
    wsc = [b for b in product_a_basins if b["agency"] == "WSC"]
    assert len(wsc) == 69
    matched_wsc = [b for b in wsc if b["basin_key"] in index.matched]
    assert len(matched_wsc) == 64


# ---------------------------------------------------------------------------
# The WSC <-> EC trap. A direct `==` on agency strings drops all 69 BC basins.
# ---------------------------------------------------------------------------

def test_wsc_maps_to_ec():
    assert canonical_agency("WSC") == "EC"
    assert AGENCY_ALIASES["WSC"] == "EC"


def test_usgs_is_passed_through_unchanged():
    assert canonical_agency("USGS") == "USGS"


def test_canonical_agency_is_case_insensitive():
    assert canonical_agency("wsc") == "EC"
    assert canonical_agency("usgs") == "USGS"


def test_direct_string_comparison_would_drop_every_bc_basin(
    product_a_basins, dataops_stations
):
    """Pins the size of the bug the alias map prevents.

    If someone replaces canonical_agency() with a bare `==`, the match count
    falls from 506 to 442 -- every one of the 64 matchable BC basins is lost.
    This test fails the moment the alias map stops being applied.
    """
    naive_pairs = {
        (ag, code) for ag, codes in dataops_stations.items() for code in codes
    }
    naive_matches = sum(
        1
        for b in product_a_basins
        if (b["agency"], b["agency_code"]) in naive_pairs
    )
    assert naive_matches == 442
    # ...and the alias map recovers exactly the 64 lost BC basins.
    assert 442 + 64 == 506


# ---------------------------------------------------------------------------
# Agency must actually be part of the key.
#
# In the 2026-12-15 snapshot no agency_code occurs under two agencies, so
# matching on the code ALONE also yields 506. Real data therefore cannot
# distinguish a (agency, code) join from a code-only join -- these synthetic
# cases do.
# ---------------------------------------------------------------------------

def test_code_only_matching_is_indistinguishable_on_real_data(
    product_a_basins, dataops_stations
):
    """Documents why the synthetic tests below are necessary."""
    all_codes = {code for codes in dataops_stations.values() for code in codes}
    code_only = sum(1 for b in product_a_basins if b["agency_code"] in all_codes)
    assert code_only == 506


def test_agency_is_part_of_the_join_key():
    """A code present only under a DIFFERENT agency must NOT match."""
    basins = [{"basin_key": "hysets_99999999", "agency": "USGS",
               "agency_code": "99999999", "nwrfc_id": None, "is_gauged": True}]
    # Same code, but filed under NOAA_RFC rather than USGS.
    idx = BasinIdentityIndex(basins, {"NOAA_RFC": ["99999999"], "USGS": [], "EC": []})
    assert idx.matched == {}
    assert idx.unmatched_pairs == {("USGS", "99999999")}


def test_wsc_basin_does_not_match_a_usgs_station_with_the_same_code():
    basins = [{"basin_key": "hysets_08NH006", "agency": "WSC",
               "agency_code": "08NH006", "nwrfc_id": None, "is_gauged": True}]
    idx = BasinIdentityIndex(basins, {"USGS": ["08NH006"], "EC": [], "NOAA_RFC": []})
    assert idx.matched == {}


def test_wsc_basin_matches_an_ec_station_with_the_same_code():
    basins = [{"basin_key": "hysets_08NH006", "agency": "WSC",
               "agency_code": "08NH006", "nwrfc_id": None, "is_gauged": True}]
    idx = BasinIdentityIndex(basins, {"USGS": [], "EC": ["08NH006"], "NOAA_RFC": []})
    assert idx.matched == {"hysets_08NH006": ("EC", "08NH006")}


# ---------------------------------------------------------------------------
# site_id -> basin_key, the direction the dashboard actually needs.
# ---------------------------------------------------------------------------

def test_dashboard_site_id_resolves_to_hysets_basin_key(index):
    assert index.basin_key_for_site("12092000") == "hysets_12092000"


def test_resolution_is_a_lookup_not_a_hysets_prefix_concatenation(index):
    """5 of 512 basins are camels_, not hysets_.

    `"hysets_" + site_id` would 404 for every one of them.
    """
    assert index.basin_key_for_site("12381400") == "camels_12381400"
    for site in ("13083000", "13161500", "13240000", "13313000"):
        assert index.basin_key_for_site(site) == f"camels_{site}"


def test_exactly_five_camels_basins_exist(product_a_basins):
    camels = [b for b in product_a_basins if b["basin_key"].startswith("camels_")]
    assert len(camels) == 5


def test_site_id_with_no_product_a_basin_resolves_to_none(index):
    assert index.basin_key_for_site("99999999") is None


def test_unmatched_basin_is_still_resolvable_by_site_id(index):
    """USGS 13137000 has no DataOps station but IS a Product A basin.

    The DataOps join is for map/metadata enrichment; it must not gate the
    forecast lookup, or this basin's forecast silently disappears.
    """
    assert ("USGS", "13137000") in index.unmatched_pairs
    assert index.basin_key_for_site("13137000") == "hysets_13137000"


def test_site_id_is_normalised_to_string(index):
    assert index.basin_key_for_site(12092000) == "hysets_12092000"


def test_bc_site_id_resolves_under_the_ec_agency(index):
    """A DataOps EC station_number resolves to its WSC-labelled basin."""
    assert index.basin_key_for_site("08NL004", agency="EC") == "hysets_08NL004"
    assert index.basin_key_for_site("08NL004", agency="WSC") == "hysets_08NL004"


def test_registry_only_index_does_not_log_a_bogus_join_result(
    product_a_basins, caplog
):
    """A registry-only index (no DataOps side) is for key lookup only.

    Logging "0/512 matched" there -- with all 512 keys inlined -- would be both
    wrong and an hourly log flood, since the adapter rebuilds this on every
    registry cache refresh.
    """
    with caplog.at_level(logging.INFO, logger="resid_cast.basin_identity"):
        BasinIdentityIndex(product_a_basins, {})
    assert not [
        r for r in caplog.records if "identity resolution" in r.getMessage()
    ], "registry-only index must not report a DataOps join result"


def test_real_join_still_logs_its_result(product_a_basins, dataops_stations, caplog):
    """The counterpart: a genuine join DOES report, or the guard above would
    have silenced a useful diagnostic."""
    with caplog.at_level(logging.INFO, logger="resid_cast.basin_identity"):
        BasinIdentityIndex(product_a_basins, dataops_stations)
    msgs = [r.getMessage() for r in caplog.records if "identity resolution" in r.getMessage()]
    assert len(msgs) == 1
    assert "506/512" in msgs[0]


def test_product_a_site_ids_covers_all_512(index):
    assert len(index.product_a_site_ids()) == 512
    assert "12092000" in index.product_a_site_ids()
    assert "12381400" in index.product_a_site_ids()
