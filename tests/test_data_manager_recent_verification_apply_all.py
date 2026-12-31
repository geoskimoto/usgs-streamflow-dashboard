"""USGSDataManager.get_recent_verification -- the `apply_to_all` amendment to R8
and three cache / config decisions
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, R8 in
section 3 and the "Stage gauges" bullet of section 4b).

Companion to tests/test_data_manager_recent_verification.py, which was written
before the amendment. Nothing in that file is changed; its helpers and its
stage-gauge seam (`usgs_dashboard.data.data_manager.STAGE_GAUGES_PATH`, read at
call time) are reused here.

Written BEFORE the implementation exists. Expected failure today:
AttributeError ('USGSDataManager' object has no attribute
'get_recent_verification'). The two TestShippedConfigFile tests that only parse
config/stage_as_discharge_gauges.json pass already, because that file is
shipped; they are not vacuous (they pin its documented values).

WHAT IS PINNED
- R8 amended: `"apply_to_all": true` -> every gauge that has an NWRFC id is
  treated as listed (`stage_gauge` true; nwrfc and resid_cast pairs built with
  `exclude_issue_before` = the cutoff; ecmwf_mamba unaffected). A gauge without
  an NWRFC id is not (`stage_gauge` false).
- Decision (a): an `ok` result in which any model's status is `unavailable` is
  NOT cached, so a recovered source shows on the next call.
- Decision (b): `today` is part of the cache key.
- Decision (c): `apply_to_all` false or absent behaves exactly as before the
  amendment (only listed ids).

No network and no production data. The only real file read is the shipped
config/stage_as_discharge_gauges.json, read-only. Site ids here start with
"129" so they never collide with the "120" ids of the companion file (the cache
may be shared between manager instances -- see the SPEC QUESTION there).

`# SPEC QUESTION:` marks are inline.
"""
import itertools
import json
from datetime import date
from pathlib import Path

import pytest

from tests.test_data_manager_recent_verification import (
    BASIN_KEY,
    MODELS,
    NWRFC_ID,
    TODAY,
    _as_date,
    _client,
    _expected_pairs,
    _fetch_count,
    _manager,
    _pair_set,
    _write_stage_file,
    _load,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_STAGE_FILE = REPO_ROOT / "config" / "stage_as_discharge_gauges.json"
CUTOFF = date(2026, 12, 18)
CUTOFF_TEXT = "2026-12-18"
STAGE_MODELS = ("nwrfc", "resid_cast")

# Hand counts from the recorded payloads with today = 2026-12-24 (derivation in
# the companion file): NWRFC has 63 pairs unfiltered (oldest issue 12-11) and
# 15 from issues on or after 12-18; Mamba has 44 (oldest issue 12-15).
NWRFC_PAIRS_ALL = 63
NWRFC_PAIRS_FROM_CUTOFF = 15
MAMBA_PAIRS_ALL = 44
NWRFC_OLDEST_ISSUE = date(2026, 12, 11)
MAMBA_OLDEST_ISSUE = date(2026, 12, 15)

_site_counter = itertools.count(1)


# ---------------------------------------------------------------------------
# fixtures (same construction as the companion file)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dm():
    from usgs_dashboard.data import data_manager as dm
    return dm


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture(scope="module")
def rvc():
    from resid_cast import recent_verification_client as rvc
    return rvc


@pytest.fixture(scope="module")
def payloads():
    return {"nwrfc": list(_load("recent_verif_nwrfc_CGMW1.json")["timeseries"].values()),
            "resid_cast": _load("recent_verif_resid_cast_CGMW1.json"),
            "ecmwf_mamba": _load("recent_verif_mamba_12027500.json")["bodies"]}


@pytest.fixture
def site_id():
    """A site id no other test (in this file or the companion) uses."""
    return f"129{next(_site_counter):05d}"


@pytest.fixture(autouse=True)
def _no_stage_file(dm, monkeypatch, tmp_path):
    """Default: the stage-gauge file is missing. Tests never read the real
    config unless they point the seam at it themselves."""
    monkeypatch.setattr(dm, "STAGE_GAUGES_PATH",
                        str(tmp_path / "absent" / "stage_as_discharge_gauges.json"),
                        raising=False)


def _stage(dm, monkeypatch, tmp_path, **content):
    return _write_stage_file(dm, monkeypatch, tmp_path, content)


def _issues(out, model):
    return {_as_date(d) for d in out["pairs"][model]["issue_date"]}


# ---------------------------------------------------------------------------
# R8 amended: apply_to_all true
# ---------------------------------------------------------------------------

class TestApplyToAllTrue:
    @pytest.fixture
    def out(self, dm, payloads, site_id, monkeypatch, tmp_path):
        """The shipped shape: apply_to_all true, empty id list."""
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=True, nwrfc_ids=[])
        return _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)

    def test_apply_to_all_makes_an_unlisted_gauge_with_an_nwrfc_id_a_stage_gauge_r8(self, out):
        assert out["status"] == "ok"
        assert out["stage_gauge"] is True

    def test_apply_to_all_drops_nwrfc_and_resid_cast_issues_before_the_cutoff_r8(
            self, out, fv, payloads):
        for model in STAGE_MODELS:
            issues = _issues(out, model)
            assert issues, model
            assert all(d >= CUTOFF for d in issues), model
            assert min(issues) == CUTOFF, model            # the cutoff date itself is kept
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, cutoff=CUTOFF)), model
            assert out["models"][model]["status"] == "ok"
            assert out["models"][model]["n_pairs"] == len(out["pairs"][model])
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF

    def test_apply_to_all_leaves_mamba_pairs_before_the_cutoff_in_place_r8(
            self, out, fv, payloads):
        mamba = out["pairs"]["ecmwf_mamba"]
        issues = _issues(out, "ecmwf_mamba")
        assert min(issues) == MAMBA_OLDEST_ISSUE
        assert any(d < CUTOFF for d in issues)
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == MAMBA_PAIRS_ALL
        assert _pair_set(mamba) == _pair_set(_expected_pairs(fv, payloads, "ecmwf_mamba"))

    def test_apply_to_all_summary_is_built_from_the_filtered_pairs_r8(self, out):
        grid = out["summary"]["error_grid"]["nwrfc"]
        assert len(grid) == NWRFC_PAIRS_FROM_CUTOFF
        assert min(_as_date(d) for d in grid["issue_date"]) == CUTOFF
        assert out["summary"]["models"] == MODELS

    def test_apply_to_all_gauge_without_an_nwrfc_id_is_not_a_stage_gauge_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=True, nwrfc_ids=[])
        client = _client(payloads, nwrfc_id=None)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        for model in STAGE_MODELS:
            assert out["models"][model]["status"] == "not_applicable"
            assert len(out["pairs"][model]) == 0
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == MAMBA_PAIRS_ALL
        assert min(_issues(out, "ecmwf_mamba")) == MAMBA_OLDEST_ISSUE

    def test_apply_to_all_gauge_with_an_nwrfc_id_but_no_mamba_basin_is_a_stage_gauge_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=True, nwrfc_ids=[])
        out = _manager(dm, _client(payloads), basin_key=None).get_recent_verification(
            site_id, today=TODAY)
        assert out["stage_gauge"] is True
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF
        assert out["models"]["ecmwf_mamba"]["status"] == "not_applicable"

    def test_apply_to_all_with_the_gauge_also_listed_is_still_a_stage_gauge_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=True, nwrfc_ids=[NWRFC_ID, "XXXW1"])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is True
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF

    def test_apply_to_all_without_an_nwrfc_ids_key_still_applies_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        # SPEC QUESTION: with apply_to_all true the id list carries no
        # information, so a file that omits `nwrfc_ids` altogether is read as
        # valid (not "unreadable") and the cutoff applies.
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT, apply_to_all=True)
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is True
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF

    @pytest.mark.parametrize("cutoff_text", ["2026-12-10", "2026-12-18", "2026-12-20",
                                             "2026-12-23"])
    def test_apply_to_all_uses_the_cutoff_from_the_file_r8(
            self, dm, fv, payloads, site_id, monkeypatch, tmp_path, cutoff_text):
        """Invariant over cutoffs: no nwrfc / resid_cast pair is issued before
        the cutoff, the pairs are exactly build_pairs(exclude_issue_before=
        cutoff), and Mamba does not move. 12-10 precedes every recorded run
        (nothing dropped); 12-23 follows every scoreable NWRFC run (all dropped)."""
        cutoff = date.fromisoformat(cutoff_text)
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=cutoff_text,
               apply_to_all=True, nwrfc_ids=[])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is True
        for model in STAGE_MODELS:
            assert all(d >= cutoff for d in _issues(out, model)), model
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, cutoff=cutoff)), model
        assert _pair_set(out["pairs"]["ecmwf_mamba"]) == _pair_set(
            _expected_pairs(fv, payloads, "ecmwf_mamba"))
        expected_nwrfc = {"2026-12-10": NWRFC_PAIRS_ALL, "2026-12-18": NWRFC_PAIRS_FROM_CUTOFF,
                          "2026-12-20": 6, "2026-12-23": 0}[cutoff_text]
        assert out["models"]["nwrfc"]["n_pairs"] == expected_nwrfc

    def test_apply_to_all_cutoff_after_every_run_gives_no_data_not_an_error_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date="2026-12-23",
               apply_to_all=True, nwrfc_ids=[])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        for model in STAGE_MODELS:
            assert out["models"][model] == {"status": "no_data", "newest_issue": None,
                                            "n_pairs": 0} or (
                out["models"][model]["status"] == "no_data"
                and out["models"][model]["n_pairs"] == 0
                and out["models"][model]["newest_issue"] is None)
        assert out["models"]["ecmwf_mamba"]["status"] == "ok"
        assert out["summary"]["models"] == ["ecmwf_mamba"]

    def test_apply_to_all_without_a_cutoff_excludes_nothing_and_does_not_raise(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        # SPEC QUESTION: apply_to_all true but no `cutoff_issue_date`. There is
        # no date to exclude before, so the file is read as not having the
        # documented shape (the companion file's reading of "unreadable"): no
        # gauge is listed, `stage_gauge` is false -- the tab must not announce a
        # cutoff that was not applied -- and nothing is raised.
        _stage(dm, monkeypatch, tmp_path, apply_to_all=True, nwrfc_ids=[])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_ALL


# ---------------------------------------------------------------------------
# Decision (c): apply_to_all false or absent -> exactly as before
# ---------------------------------------------------------------------------

def _file_content(apply_to_all, nwrfc_ids):
    content = {"cutoff_issue_date": CUTOFF_TEXT, "nwrfc_ids": nwrfc_ids}
    if apply_to_all != "absent":
        content["apply_to_all"] = apply_to_all
    return content


class TestApplyToAllFalseOrAbsent:
    @pytest.mark.parametrize("apply_to_all", [False, "absent"], ids=["false", "absent"])
    @pytest.mark.parametrize("nwrfc_ids", [[], ["XXXW1", "YYYO3"]], ids=["empty", "others"])
    def test_unlisted_gauge_is_unaffected_when_apply_to_all_is_false_or_absent(
            self, dm, fv, payloads, site_id, monkeypatch, tmp_path, apply_to_all, nwrfc_ids):
        _write_stage_file(dm, monkeypatch, tmp_path, _file_content(apply_to_all, nwrfc_ids))
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_ALL
        assert min(_issues(out, "nwrfc")) == NWRFC_OLDEST_ISSUE
        for model in MODELS:
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model)), model

    @pytest.mark.parametrize("apply_to_all", [False, "absent"], ids=["false", "absent"])
    def test_listed_gauge_is_still_filtered_when_apply_to_all_is_false_or_absent(
            self, dm, fv, payloads, site_id, monkeypatch, tmp_path, apply_to_all):
        _write_stage_file(dm, monkeypatch, tmp_path, _file_content(apply_to_all, [NWRFC_ID]))
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is True
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF
        for model in STAGE_MODELS:
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, cutoff=CUTOFF)), model
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == MAMBA_PAIRS_ALL

    def test_apply_to_all_false_matches_absent_exactly(self, dm, payloads, monkeypatch, tmp_path):
        results = []
        for apply_to_all in (False, "absent"):
            site = f"129{next(_site_counter):05d}"
            _write_stage_file(dm, monkeypatch, tmp_path, _file_content(apply_to_all, ["XXXW1"]))
            results.append(_manager(dm, _client(payloads)).get_recent_verification(
                site, today=TODAY))
        with_false, without = results
        assert with_false["stage_gauge"] == without["stage_gauge"] is False
        assert with_false["models"] == without["models"]
        for model in MODELS:
            assert _pair_set(with_false["pairs"][model]) == _pair_set(without["pairs"][model])


# ---------------------------------------------------------------------------
# apply_to_all that is not a JSON boolean
# ---------------------------------------------------------------------------

NON_BOOLEAN = ["yes", "true", "no", 1, None, ["CGMW1"]]
NON_BOOLEAN_IDS = ["str_yes", "str_true", "str_no", "int_1", "null", "list"]


class TestApplyToAllNotABoolean:
    # SPEC QUESTION: the plan says only `"apply_to_all": true`. A value that is
    # not the JSON boolean true (the string "yes", "true", the number 1, ...) is
    # read here as NOT enabling apply_to_all: the flag is a strict boolean and is
    # never coerced by truthiness (which would also turn the string "no" on).
    # The rest of the file is still honoured, so listed ids keep working, and
    # nothing is raised. The opposite reading -- treat any doubtful value as
    # true because excluding suspect forecasts is the safer hydrological
    # default -- is defensible; if the owner prefers it, only this class changes.

    @pytest.mark.parametrize("value", NON_BOOLEAN, ids=NON_BOOLEAN_IDS)
    def test_non_boolean_apply_to_all_does_not_list_an_unlisted_gauge(
            self, dm, payloads, site_id, monkeypatch, tmp_path, value):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=value, nwrfc_ids=[])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_ALL
        assert min(_issues(out, "nwrfc")) == NWRFC_OLDEST_ISSUE

    @pytest.mark.parametrize("value", ["yes", 1], ids=["str_yes", "int_1"])
    def test_non_boolean_apply_to_all_still_honours_the_listed_ids(
            self, dm, payloads, site_id, monkeypatch, tmp_path, value):
        _stage(dm, monkeypatch, tmp_path, cutoff_issue_date=CUTOFF_TEXT,
               apply_to_all=value, nwrfc_ids=[NWRFC_ID])
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is True
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF


# ---------------------------------------------------------------------------
# the shipped config file
# ---------------------------------------------------------------------------

class TestShippedConfigFile:
    @pytest.fixture(scope="class")
    def shipped(self):
        with open(SHIPPED_STAGE_FILE) as f:
            return json.load(f)

    def test_shipped_stage_file_parses_as_a_json_object(self, shipped):
        assert isinstance(shipped, dict)

    def test_shipped_stage_file_has_the_documented_values(self, shipped):
        assert shipped["apply_to_all"] is True               # the boolean, not "true" or 1
        assert shipped["nwrfc_ids"] == []
        assert shipped["cutoff_issue_date"] == CUTOFF_TEXT
        assert date.fromisoformat(shipped["cutoff_issue_date"]) == CUTOFF

    def test_shipped_stage_file_applies_the_cutoff_to_a_gauge_with_an_nwrfc_id_r8(
            self, dm, fv, payloads, site_id, monkeypatch):
        monkeypatch.setattr(dm, "STAGE_GAUGES_PATH", str(SHIPPED_STAGE_FILE), raising=True)
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is True
        for model in STAGE_MODELS:
            assert min(_issues(out, model)) == CUTOFF, model
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, cutoff=CUTOFF)), model
        assert out["models"]["nwrfc"]["n_pairs"] == NWRFC_PAIRS_FROM_CUTOFF
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == MAMBA_PAIRS_ALL

    def test_shipped_stage_file_does_not_mark_a_gauge_without_an_nwrfc_id_r8(
            self, dm, payloads, site_id, monkeypatch):
        monkeypatch.setattr(dm, "STAGE_GAUGES_PATH", str(SHIPPED_STAGE_FILE), raising=True)
        client = _client(payloads, nwrfc_id=None)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is False
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == MAMBA_PAIRS_ALL


# ---------------------------------------------------------------------------
# Decision (a): an ok result with an unavailable model is not cached
# ---------------------------------------------------------------------------

class TestUnavailableIsNotCached:
    @pytest.mark.parametrize("model", MODELS)
    def test_ok_result_with_an_unavailable_model_is_not_cached(
            self, dm, rvc, payloads, site_id, model):
        client = _client(payloads, **{model: rvc.SourceUnavailable("the service did not respond")})
        mgr = _manager(dm, client)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        assert first["status"] == "ok"
        assert first["models"][model]["status"] == "unavailable"

        # the source recovers
        from tests.test_data_manager_recent_verification import FETCH
        fetch = getattr(client, FETCH[model])
        fetch.side_effect = None
        fetch.return_value = payloads[model]

        second = mgr.get_recent_verification(site_id, today=TODAY)
        assert fetch.call_count == 2                  # asked again, not served from cache
        assert second["status"] == "ok"
        assert second["models"][model]["status"] == "ok"
        assert second["models"][model]["n_pairs"] > 0
        assert len(second["pairs"][model]) > 0
        assert model in second["summary"]["models"]

    def test_recovered_result_is_cached_from_then_on(self, dm, rvc, payloads, site_id):
        client = _client(payloads, nwrfc=rvc.SourceUnavailable("down"))
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, today=TODAY)
        client.fetch_nwrfc.side_effect = None
        client.fetch_nwrfc.return_value = payloads["nwrfc"]
        recovered = mgr.get_recent_verification(site_id, today=TODAY)
        assert all(recovered["models"][m]["status"] == "ok" for m in MODELS)
        calls = _fetch_count(client)
        again = mgr.get_recent_verification(site_id, today=TODAY)
        assert _fetch_count(client) == calls
        assert again["fetched_at"] == recovered["fetched_at"]

    def test_still_unavailable_source_is_asked_again_on_every_call(
            self, dm, rvc, payloads, site_id):
        client = _client(payloads, resid_cast=rvc.SourceUnavailable("down"))
        mgr = _manager(dm, client)
        for expected_calls in (1, 2, 3):
            out = mgr.get_recent_verification(site_id, today=TODAY)
            assert out["models"]["resid_cast"]["status"] == "unavailable"
            assert out["models"]["nwrfc"]["status"] == "ok"       # R25 still holds
            assert client.fetch_resid_cast.call_count == expected_calls

    def test_every_source_unavailable_is_not_cached(self, dm, rvc, payloads, site_id):
        down = rvc.SourceUnavailable("down")
        client = _client(payloads, nwrfc=down, resid_cast=down, ecmwf_mamba=down)
        mgr = _manager(dm, client)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        assert all(first["models"][m]["status"] == "unavailable" for m in MODELS)
        for model in MODELS:
            from tests.test_data_manager_recent_verification import FETCH
            fetch = getattr(client, FETCH[model])
            fetch.side_effect = None
            fetch.return_value = payloads[model]
        second = mgr.get_recent_verification(site_id, today=TODAY)
        assert all(second["models"][m]["status"] == "ok" for m in MODELS)

    def test_ok_result_without_an_unavailable_model_is_still_cached(
            self, dm, payloads, site_id):
        """Contrast: `no_data` and `not_applicable` are answers, not outages, so
        the result is cached as section 4b says ("only ok results are cached")."""
        client = _client(payloads, nwrfc_id=None, ecmwf_mamba=[])
        mgr = _manager(dm, client, basin_key=BASIN_KEY)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        assert first["models"]["nwrfc"]["status"] == "not_applicable"
        assert first["models"]["ecmwf_mamba"]["status"] == "no_data"
        calls = _fetch_count(client)
        second = mgr.get_recent_verification(site_id, today=TODAY)
        assert _fetch_count(client) == calls
        assert second["fetched_at"] == first["fetched_at"]


# ---------------------------------------------------------------------------
# Decision (b): `today` is part of the cache key
# ---------------------------------------------------------------------------

class TestTodayIsPartOfTheCacheKey:
    EARLIER = date(2026, 12, 20)

    def test_a_different_today_is_not_served_from_the_cache(self, dm, fv, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        assert first["status"] == "ok"
        assert _fetch_count(client) == 3
        other = mgr.get_recent_verification(site_id, today=self.EARLIER)
        assert _fetch_count(client) == 6
        assert other["today"] == self.EARLIER
        for model in MODELS:
            valid = {_as_date(v) for v in other["pairs"][model]["valid_date"]}
            assert valid and max(valid) < self.EARLIER, model
            assert _pair_set(other["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, today=self.EARLIER)), model

    def test_each_today_keeps_its_own_cached_result(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        other = mgr.get_recent_verification(site_id, today=self.EARLIER)
        assert _fetch_count(client) == 6
        first_again = mgr.get_recent_verification(site_id, today=TODAY)
        other_again = mgr.get_recent_verification(site_id, today=self.EARLIER)
        assert _fetch_count(client) == 6
        assert first_again["today"] == TODAY
        assert other_again["today"] == self.EARLIER
        assert first_again["fetched_at"] == first["fetched_at"]
        assert other_again["fetched_at"] == other["fetched_at"]
        assert first_again["models"] == first["models"]
        assert other_again["models"] == other["models"]

    def test_same_today_is_served_from_the_cache(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, today=TODAY)
        mgr.get_recent_verification(site_id, today=date(2026, 12, 24))   # equal, new object
        assert _fetch_count(client) == 3
