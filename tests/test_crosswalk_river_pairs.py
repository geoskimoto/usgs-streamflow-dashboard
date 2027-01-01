"""Crosswalk rows that pointed at another river, W1-W5 of the follow-up in
docs/superpowers/plans/2027-01-01-flood-map-mode.md. Written before the change, by an
agent that does not make it.

Reads the real JSON files, read-only. No database, no network.
"""
import hashlib
import json

import pytest

from tests.test_resid_cast_pairs_with_nwrfc import _load, both_resolvers

CROSSWALK = "data/nwrfc_usgs_crosswalk.json"

NOAA_IDS = {"CRHO3": "14113290", "FRMO3": "14206500", "LGNO3": "13318960",
            "LSTO3": "13330000", "MADO3": "13214000", "NACW1": "12494000"}
SAME_PLACE = {"DCSO3": "14200100", "EASW1": "12477000", "IMNO3": "13292000",
              "KCPO3": "14211499", "PDTO3": "14021000", "TNAW1": "12480000",
              "WLAO3": "14192500"}
REPOINTED = {**NOAA_IDS, **SAME_PLACE}
REMOVED = ("ALFW1", "CWMO3", "PHLO3", "SSFW1")

# The gauge each of the 17 codes pointed at before, recorded from commit 1b48573.
WRONG_GAUGE = {
    "CRHO3": "14102000", "FRMO3": "14206900", "LGNO3": "13332500", "LSTO3": "13330500",
    "MADO3": "13215000", "NACW1": "12499000", "DCSO3": "14302900", "EASW1": "12476000",
    "IMNO3": "13331500", "KCPO3": "14142800", "PDTO3": "14033500", "TNAW1": "12479500",
    "WLAO3": "14193000", "ALFW1": "12395500", "CWMO3": "14309500", "PHLO3": "13275500",
    "SSFW1": "12161000"}
OWN_CODE = {"12161000": "GFLW1", "12395500": "ATGW1", "14309500": "GLNO3",
            "13215000": "WARO3", "14033500": "UMAO3", "13331500": "MNMO3"}
NO_CODE = sorted(set(WRONG_GAUGE.values()) - set(OWN_CODE))

# The other rows at commit 1b48573: count, and SHA-256 of them as compact JSON, keys sorted.
UNTOUCHED_COUNT = 1542
UNTOUCHED_SHA256 = "c7f74b97391f881c3736b95ea16d3cc255ee4ee204bee59eca2b685022f382bd"


@pytest.mark.parametrize("code, usgs_id", NOAA_IDS.items())
def test_w1_code_points_at_noaas_own_gauge(code, usgs_id):
    assert _load(CROSSWALK).get(code) == usgs_id


@pytest.mark.parametrize("code, usgs_id", SAME_PLACE.items())
def test_w2_code_points_at_the_gauge_in_the_same_place(code, usgs_id):
    assert _load(CROSSWALK).get(code) == usgs_id


@both_resolvers
@pytest.mark.parametrize("code, usgs_id", REPOINTED.items())
def test_w1_w2_right_gauge_resolves_to_the_code(resolve, code, usgs_id):
    assert resolve(usgs_id) == code


@pytest.mark.parametrize("code", REMOVED)
def test_w3_code_without_a_certain_gauge_is_removed(code):
    assert code not in _load(CROSSWALK)


@both_resolvers
@pytest.mark.parametrize("code, usgs_id", WRONG_GAUGE.items())
def test_w4_wrong_gauge_no_longer_resolves_to_the_code(resolve, code, usgs_id):
    assert resolve(usgs_id) != code


@both_resolvers
@pytest.mark.parametrize("usgs_id, code", OWN_CODE.items())
def test_w4_gauge_with_its_own_code_resolves_to_it(resolve, usgs_id, code):
    assert resolve(usgs_id) == code


@both_resolvers
@pytest.mark.parametrize("usgs_id", NO_CODE)
def test_w4_gauge_without_a_code_of_its_own_resolves_to_none(resolve, usgs_id):
    # No untouched row and no ResidCast station names these gauges.
    assert resolve(usgs_id) is None


def test_w5_every_other_row_is_unchanged():
    """Passes before the change too: it guards the rows the change must not touch."""
    rest = {k: v for k, v in _load(CROSSWALK).items() if k not in WRONG_GAUGE}
    text = json.dumps(rest, sort_keys=True, separators=(",", ":"))
    assert len(rest) == UNTOUCHED_COUNT
    assert hashlib.sha256(text.encode()).hexdigest() == UNTOUCHED_SHA256


def test_w5_no_row_is_added():
    assert len(_load(CROSSWALK)) == UNTOUCHED_COUNT + len(REPOINTED)
