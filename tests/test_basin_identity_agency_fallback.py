"""`agency` is a hint, not a filter, when resolving a site id to a basin_key.

Spec: ARCHITECTURE.md section 6.20. Written BEFORE the implementation.

  R1  an exact (agency, code) match is tried first (raw and canonical labels)
  R2  otherwise the code is resolved across every agency in the registry
  R3  a code under 2+ different agencies with no exact match -> None + WARNING
  R4  an exact match still wins for an ambiguous code, without a warning
  R5  WSC and EC labels for one code and basin_key are not ambiguity
  R6  an unknown code -> None, no warning; id normalisation is unchanged
  R7  every id the map layer offers resolves under the default agency
  R8  adapter level: get_forecasts('08NA002') with no agency returns one run

A genuinely non-matching agency here is "NOAA". "EC" is an alias of "WSC", so
for a Canadian code it takes the exact path and never reaches the fallback.
"""
from __future__ import annotations

import logging

import pytest

from resid_cast.basin_identity import BasinIdentityIndex, canonical_agency
from test_ensemble_adapter import (  # noqa: F401  (fixtures used by name)
    _adapter,
    latest_body,
    registry_basins,
)

_LOGGER = "resid_cast.basin_identity"


def _basin(agency: str, code: str, basin_key: str | None = None) -> dict:
    return {
        "basin_key": basin_key or f"hysets_{code}",
        "agency": agency,
        "agency_code": code,
        "nwrfc_id": None,
        "is_gauged": True,
    }


def _index(*basins: dict) -> BasinIdentityIndex:
    """A registry-only index, as the adapter builds it."""
    return BasinIdentityIndex(basins, {})


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _LOGGER and r.levelno >= logging.WARNING
    ]


@pytest.fixture
def real_index(registry_basins) -> BasinIdentityIndex:  # noqa: F811
    return BasinIdentityIndex(registry_basins, {})


@pytest.fixture
def ambiguous_index() -> BasinIdentityIndex:
    """One code published by two unrelated agencies, as two different basins."""
    return _index(
        _basin("USGS", "55500001", "hysets_55500001"),
        _basin("WSC", "55500001", "camels_55500001"),
    )


# ---------------------------------------------------------------------------
# R1 -- exact match first
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("agency", ["WSC", "EC", "wsc", "ec", " WSC "])
def test_exact_match_accepts_raw_and_canonical_labels(real_index, agency):
    assert real_index.basin_key_for_site("08NA002", agency=agency) == "hysets_08NA002"


# ---------------------------------------------------------------------------
# R2 -- fall back across every agency
# ---------------------------------------------------------------------------

def test_canadian_code_resolves_under_the_default_agency(real_index, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert real_index.basin_key_for_site("08NA002") == "hysets_08NA002"
    assert _warnings(caplog) == [], "an unambiguous fallback is not a problem"


@pytest.mark.parametrize("agency", ["EC", "WSC", "NOAA", ""])
def test_usgs_code_resolves_under_a_non_matching_agency(real_index, agency):
    assert real_index.basin_key_for_site("12092000", agency=agency) == "hysets_12092000"


def test_canadian_code_resolves_under_an_unrelated_agency(real_index):
    assert real_index.basin_key_for_site("08NA002", agency="NOAA") == "hysets_08NA002"


def test_fallback_returns_the_registry_key_not_a_hysets_concatenation(real_index):
    assert real_index.basin_key_for_site("12381400", agency="NOAA") == "camels_12381400"


# ---------------------------------------------------------------------------
# R3 -- ambiguity is refused loudly
# ---------------------------------------------------------------------------

def test_ambiguous_code_without_exact_match_returns_none_and_warns(
    ambiguous_index, caplog
):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert ambiguous_index.basin_key_for_site("55500001", agency="NOAA") is None
    assert any("55500001" in m for m in _warnings(caplog)), (
        f"expected a WARNING naming the code, got {_warnings(caplog)}"
    )


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0)])
def test_ambiguity_under_the_default_agency_is_independent_of_registry_order(
    order, caplog
):
    """WSC and EC collapse to one agency; NOAA is a second, so it is ambiguous."""
    basins = [
        _basin("WSC", "55500002", "hysets_55500002"),
        _basin("EC", "55500002", "hysets_55500002"),
        _basin("NOAA", "55500002", "camels_55500002"),
    ]
    idx = _index(*(basins[i] for i in order))
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert idx.basin_key_for_site("55500002") is None
    assert any("55500002" in m for m in _warnings(caplog))


def test_one_ambiguous_code_does_not_block_other_codes():
    idx = _index(
        _basin("USGS", "55500001", "hysets_55500001"),
        _basin("WSC", "55500001", "camels_55500001"),
        _basin("WSC", "08NA002"),
    )
    assert idx.basin_key_for_site("08NA002") == "hysets_08NA002"


# ---------------------------------------------------------------------------
# R4 -- an exact match wins even when the code is ambiguous
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("agency, expected", [
    ("USGS", "hysets_55500001"),
    ("WSC", "camels_55500001"),
    ("EC", "camels_55500001"),
])
def test_exact_match_wins_for_an_ambiguous_code_without_warning(
    ambiguous_index, caplog, agency, expected
):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert ambiguous_index.basin_key_for_site("55500001", agency=agency) == expected
    assert _warnings(caplog) == []


# ---------------------------------------------------------------------------
# R5 -- two labels for one agency are not two agencies
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("labels", [("WSC", "EC"), ("EC", "WSC"), ("wsc", "WSC")])
def test_alias_labels_for_the_same_basin_are_not_ambiguous(labels, caplog):
    idx = _index(*(_basin(label, "08NA002") for label in labels))
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert idx.basin_key_for_site("08NA002") == "hysets_08NA002"
    assert _warnings(caplog) == []


# ---------------------------------------------------------------------------
# R6 -- unknown codes, and unchanged id normalisation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("agency", ["USGS", "WSC", "NOAA"])
@pytest.mark.parametrize("site_id", ["99999999", "", "   ", "08NA00", "hysets_08NA002"])
def test_code_not_in_the_registry_returns_none_without_warning(
    real_index, caplog, site_id, agency
):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert real_index.basin_key_for_site(site_id, agency=agency) is None
    assert _warnings(caplog) == []


def test_empty_registry_returns_none():
    assert _index().basin_key_for_site("08NA002") is None


def test_int_site_id_resolves_through_the_fallback(real_index):
    assert real_index.basin_key_for_site(12092000, agency="NOAA") == "hysets_12092000"


def test_surrounding_whitespace_is_stripped_in_the_fallback(real_index):
    assert real_index.basin_key_for_site(" 08NA002 ") == "hysets_08NA002"


@pytest.mark.parametrize("agency", ["USGS", "NOAA"])
@pytest.mark.parametrize("site_id", ["1646500", 1646500])
def test_unpadded_site_id_is_not_zero_padded(site_id, agency):
    """Today's behaviour, for the exact path and the fallback: no padding."""
    idx = _index(_basin("USGS", "01646500"))
    assert idx.basin_key_for_site("01646500", agency="USGS") == "hysets_01646500"
    assert idx.basin_key_for_site(site_id, agency=agency) is None


# ---------------------------------------------------------------------------
# R7 -- the filter set and the lookup agree
# ---------------------------------------------------------------------------

def test_every_real_product_a_site_id_resolves_under_the_default_agency(
    real_index, registry_basins  # noqa: F811
):
    ids = real_index.product_a_site_ids()
    assert len(ids) == 512
    expected = {b["agency_code"]: b["basin_key"] for b in registry_basins}
    wrong = sorted(i for i in ids if real_index.basin_key_for_site(i) != expected[i])
    assert wrong == []


def test_every_station_the_adapter_offers_resolves_under_the_default_agency(
    monkeypatch, registry_basins  # noqa: F811
):
    adapter, _ = _adapter(monkeypatch, registry_basins)
    ids = adapter.station_usgs_ids()
    assert len(ids) == 512
    assert sorted(i for i in ids if adapter.basin_key_for_site(i) is None) == []


# Property tests. Only these are skipped if hypothesis is missing.
# derandomize=True fixes the seed (derived from the test function).
try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    def test_property_tests_need_hypothesis():
        pytest.skip("hypothesis is not installed")
else:
    _PROPERTY = settings(max_examples=100, deadline=None, derandomize=True)
    _AGENCIES = st.sampled_from(["USGS", "WSC", "EC", "NOAA", "usgs", "wsc", "CWMS"])
    _CODES = st.text("0123456789ABN", min_size=1, max_size=8)
    _DATASETS = st.sampled_from(["hysets", "camels"])

    @_PROPERTY
    @given(
        registry=st.dictionaries(_CODES, st.tuples(_AGENCIES, _DATASETS), max_size=20),
        hint=_AGENCIES,
    )
    def test_property_every_offered_id_resolves_when_codes_are_unambiguous(
        registry, hint
    ):
        """Codes are dict keys, so each belongs to exactly one agency."""
        expected = {code: f"{ds}_{code}" for code, (_, ds) in registry.items()}
        idx = _index(*(
            _basin(agency, code, expected[code])
            for code, (agency, _) in registry.items()
        ))
        assert idx.product_a_site_ids() == set(expected)
        for code, key in expected.items():
            assert idx.basin_key_for_site(code) == key
            assert idx.basin_key_for_site(code, agency=hint) == key

    @_PROPERTY
    @given(
        code=_CODES,
        agencies=st.lists(_AGENCIES, min_size=2, max_size=5, unique_by=canonical_agency),
        hint=_AGENCIES,
    )
    def test_property_ambiguous_code_resolves_only_by_exact_agency(
        code, agencies, hint
    ):
        by_agency = {canonical_agency(a): f"ds{i}_{code}" for i, a in enumerate(agencies)}
        idx = _index(*(
            _basin(a, code, by_agency[canonical_agency(a)]) for a in agencies
        ))
        assert idx.basin_key_for_site(code, agency=hint) == by_agency.get(
            canonical_agency(hint)
        )


# ---------------------------------------------------------------------------
# R8 -- adapter level, HTTP mocked
# ---------------------------------------------------------------------------

def _latest_urls(session) -> list[str]:
    return [
        c.args[0] for c in session.get.call_args_list if "/latest/" in c.args[0]
    ]


def test_get_forecasts_for_a_canadian_basin_without_an_agency(
    monkeypatch, registry_basins, latest_body  # noqa: F811
):
    # The captured body is for 12092000; only the requested URL and the run
    # count matter here, not the basin block inside the body.
    adapter, session = _adapter(monkeypatch, registry_basins, latest_body)
    result = adapter.get_forecasts("08NA002")

    urls = _latest_urls(session)
    assert len(urls) == 1
    assert urls[0].endswith("/basins/hysets_08NA002/latest/")
    assert len(result) == 1
    assert len(result[0]["data"]) == 14


def test_get_forecasts_for_an_ambiguous_code_makes_no_forecast_request(
    monkeypatch, latest_body, caplog  # noqa: F811
):
    basins = [
        _basin("WSC", "55500003", "hysets_55500003"),
        _basin("NOAA", "55500003", "camels_55500003"),
    ]
    adapter, session = _adapter(monkeypatch, basins, latest_body)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert adapter.get_forecasts("55500003") == []
    assert _latest_urls(session) == []
    assert any("55500003" in m for m in _warnings(caplog))
