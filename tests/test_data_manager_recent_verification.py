"""USGSDataManager.get_recent_verification -- fetch, pair, summarise, cache
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4b;
R8, R24, R25, R26 data side; section 7 failure behaviour).

Written BEFORE the implementation exists. Expected failure today:
AttributeError ('USGSDataManager' object has no attribute
'get_recent_verification'), plus ModuleNotFoundError for
resid_cast.recent_verification_client where a test needs SourceUnavailable.

HOW THE MANAGER IS BUILT
The manager is NOT constructed through its real __init__ (that builds live
adapters). It is built with USGSDataManager.__new__(USGSDataManager) and given
only what section 4b names:
    mgr._recent_verification   a stand-in RecentVerificationClient (or None)
    mgr._ensemble_forecast     a stand-in with basin_key_for_site(site_id, agency=...)
    mgr.get_current_year_data  patched to return the observations frame

# SPEC QUESTION: section 4b names no attribute for the one-hour cache. Because
# these tests bypass __init__, any other attribute the implementation needs
# (the cache dict, a lock, ...) must be created lazily inside
# get_recent_verification or through a documented helper, not only in __init__.
# The tests use a different site id per test, so they pass whether the cache is
# held per instance or shared; say which one is intended.

# SPEC QUESTION: the plan fixes the stage-gauge file at
# config/stage_as_discharge_gauges.json but gives no way to point the code at
# another file. These tests assume a module-level constant
#     usgs_dashboard.data.data_manager.STAGE_GAUGES_PATH
# holding that path, read at call time (not memoised at import), which the
# tests monkeypatch to a temp file. If another seam is chosen (env var,
# constructor argument), the stage-gauge fixtures here need the test author's
# update -- they are the only tests that depend on it.

No network, no real config, no production data. Forecast payloads are the
bodies recorded from the live loopback services for CGMW1 / USGS 12027500
(tests/fixtures/recent_verif_*.json); observations are synthesized daily-mean
cfs for 2026-10-01 .. 2026-12-24 (the current water year to "today").

Other `# SPEC QUESTION:` marks are inline.
"""
import itertools
import json
import numbers
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MODELS = ["nwrfc", "resid_cast", "ecmwf_mamba"]
TODAY = date(2026, 12, 24)
NWRFC_ID = "CGMW1"
BASIN_KEY = "hysets_12027500"
OBS_START = date(2026, 10, 1)                 # water year 2027 starts 2026-10-01
RESULT_KEYS_OK = {"status", "site_id", "today", "fetched_at", "observed", "pairs",
                  "summary", "stage_gauge", "models"}
SUMMARY_KEYS = {"models", "matched", "lead_scores", "bucket_scores",
                "skill_persistence", "skill_nwrfc", "coverage", "error_grid",
                "lines", "envelopes", "n_matched_cells"}
TOP_STATUSES = {"disabled", "no_observations", "ok"}
MODEL_STATUSES = {"ok", "no_data", "not_applicable", "unavailable"}
FETCH = {"nwrfc": "fetch_nwrfc", "resid_cast": "fetch_resid_cast", "ecmwf_mamba": "fetch_mamba"}

_site_counter = itertools.count(1)


def _load(name):
    with open(FIXTURES / name) as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# fixtures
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
    """What each fetch returns on the happy path (section 4b list[dict] shapes)."""
    return {"nwrfc": list(_load("recent_verif_nwrfc_CGMW1.json")["timeseries"].values()),
            "resid_cast": _load("recent_verif_resid_cast_CGMW1.json"),
            "ecmwf_mamba": _load("recent_verif_mamba_12027500.json")["bodies"]}


@pytest.fixture
def site_id():
    """A site id no other test uses (see the cache SPEC QUESTION in the header)."""
    return f"120{next(_site_counter):05d}"


@pytest.fixture(autouse=True)
def _no_stage_file(dm, monkeypatch, tmp_path):
    """Default for every test: the stage-gauge file is missing -> no gauge listed."""
    monkeypatch.setattr(dm, "STAGE_GAUGES_PATH",
                        str(tmp_path / "absent" / "stage_as_discharge_gauges.json"),
                        raising=False)


@pytest.fixture
def clock(monkeypatch):
    """Controllable time.monotonic: real clock plus an offset the test advances."""
    real = time.monotonic
    state = {"offset": 0.0}
    monkeypatch.setattr(time, "monotonic", lambda: real() + state["offset"])

    def advance(seconds):
        state["offset"] += seconds
    return advance


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _obs_frame(start=OBS_START, end=TODAY, drop=()):
    """get_current_year_data(site, "cfs") shape: `datetime`, `discharge` (daily-mean cfs).
    Value on start + i days is 3000 + 10 * i.

    # SPEC QUESTION: the plan does not say whether `datetime` is tz-aware. The
    # frame here uses tz-naive midnight timestamps, one row per gage-local day.
    """
    n = (end - start).days + 1
    days = [start + timedelta(days=i) for i in range(n)]
    rows = [{"datetime": pd.Timestamp(d), "discharge": 3000.0 + 10.0 * i}
            for i, d in enumerate(days) if d not in drop]
    return pd.DataFrame(rows, columns=["datetime", "discharge"])


def _obs_value(d):
    return 3000.0 + 10.0 * (d - OBS_START).days


def _obs_series(frame=None):
    frame = _obs_frame() if frame is None else frame
    return pd.Series(list(frame["discharge"]), index=[t.date() for t in frame["datetime"]],
                     dtype=float)


def _client(payloads, *, enabled=True, nwrfc_id=NWRFC_ID, **overrides):
    """Stand-in RecentVerificationClient. overrides: model key -> list to return,
    or an Exception instance to raise."""
    client = MagicMock(name="RecentVerificationClient")
    client.enabled.return_value = enabled
    client.nwrfc_id_for_site.return_value = nwrfc_id
    for model, method in FETCH.items():
        value = overrides.get(model, payloads[model])
        mock = getattr(client, method)
        if isinstance(value, BaseException):
            mock.side_effect = value
        else:
            mock.return_value = value
    return client


def _manager(dm, client, *, observations=None, basin_key=BASIN_KEY):
    mgr = dm.USGSDataManager.__new__(dm.USGSDataManager)
    mgr._recent_verification = client
    mgr._ensemble_forecast = MagicMock(name="EnsembleForecastAdapter")
    mgr._ensemble_forecast.basin_key_for_site.return_value = basin_key
    obs = _obs_frame() if observations is None else observations
    if isinstance(obs, BaseException):
        mgr.get_current_year_data = MagicMock(side_effect=obs)
    else:
        mgr.get_current_year_data = MagicMock(return_value=obs)
    return mgr


def _fetch_count(client):
    return sum(getattr(client, m).call_count for m in FETCH.values())


def _as_date(x):
    if isinstance(x, (pd.Timestamp, datetime)):
        return x.date()
    return x


def _pair_set(df):
    return {(_as_date(r.issue_date), _as_date(r.valid_date), int(r.lead),
             round(float(r.forecast_cfs), 3), round(float(r.observed_cfs), 3))
            for r in df.itertuples()}


def _expected_pairs(fv, payloads, model, *, today=TODAY, observed=None, cutoff=None):
    """Section 4b: pairs are 'built with fv.build_pairs' from the normalised payload."""
    normalise = {"nwrfc": fv.normalize_nwrfc, "resid_cast": fv.normalize_resid_cast,
                 "ecmwf_mamba": fv.normalize_mamba}[model]
    observed = _obs_series() if observed is None else observed
    return fv.build_pairs(model, normalise(payloads[model]), observed, today=today,
                          exclude_issue_before=cutoff)


def _write_stage_file(dm, monkeypatch, tmp_path, content):
    path = tmp_path / "stage_as_discharge_gauges.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    monkeypatch.setattr(dm, "STAGE_GAUGES_PATH", str(path), raising=True)
    return path


# ---------------------------------------------------------------------------
# status "disabled"
# ---------------------------------------------------------------------------

class TestDisabled:
    def test_disabled_when_client_is_none(self, dm, site_id):
        mgr = _manager(dm, None)
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert isinstance(out, dict)
        assert out["status"] == "disabled"

    def test_disabled_when_client_is_not_enabled(self, dm, payloads, site_id):
        client = _client(payloads, enabled=False)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "disabled"

    def test_disabled_fetches_nothing(self, dm, payloads, site_id):
        client = _client(payloads, enabled=False)
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, today=TODAY)
        assert _fetch_count(client) == 0
        assert mgr.get_current_year_data.call_count == 0      # "nothing is fetched"

    def test_disabled_with_no_client_does_not_fetch_observations(self, dm, site_id):
        mgr = _manager(dm, None)
        mgr.get_recent_verification(site_id, today=TODAY)
        assert mgr.get_current_year_data.call_count == 0

    def test_disabled_result_carries_no_scores(self, dm, site_id):
        out = _manager(dm, None).get_recent_verification(site_id, today=TODAY)
        assert out.get("summary") is None
        assert not out.get("pairs")


# ---------------------------------------------------------------------------
# status "no_observations" (R25, section 7)
# ---------------------------------------------------------------------------

class TestNoObservations:
    @pytest.mark.parametrize("observations", [
        pd.DataFrame(),
        pd.DataFrame(columns=["datetime", "discharge"]),
        RuntimeError("DataOps API did not respond"),
        ConnectionError("connection refused"),
    ], ids=["empty", "empty_with_columns", "runtime_error", "connection_error"])
    def test_no_observations_when_observations_are_empty_or_raise_r25(
            self, dm, payloads, site_id, observations):
        mgr = _manager(dm, _client(payloads), observations=observations)
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "no_observations"

    def test_no_observations_scores_nothing_r25(self, dm, fv, payloads, site_id, monkeypatch):
        summarize = MagicMock(name="summarize")
        build_pairs = MagicMock(name="build_pairs")
        monkeypatch.setattr(fv, "summarize", summarize, raising=False)
        monkeypatch.setattr(fv, "build_pairs", build_pairs)
        mgr = _manager(dm, _client(payloads), observations=pd.DataFrame())
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "no_observations"
        assert summarize.call_count == 0
        assert build_pairs.call_count == 0
        assert out.get("summary") is None
        assert not out.get("pairs")

    def test_no_observations_when_every_discharge_is_missing(self, dm, payloads, site_id):
        # SPEC QUESTION: "observations empty" is read to include a frame whose
        # discharge values are all NaN -- there is no daily mean to score against.
        frame = _obs_frame()
        frame["discharge"] = float("nan")
        out = _manager(dm, _client(payloads), observations=frame).get_recent_verification(
            site_id, today=TODAY)
        assert out["status"] == "no_observations"

    def test_observations_are_requested_in_cfs_for_the_site(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads))
        mgr.get_recent_verification(site_id, today=TODAY)
        call = mgr.get_current_year_data.call_args
        assert call.args[0] == site_id
        unit = call.args[1] if len(call.args) > 1 else call.kwargs.get("display_unit")
        assert unit == "cfs"


# ---------------------------------------------------------------------------
# status "ok": keys and types
# ---------------------------------------------------------------------------

class TestOkResult:
    @pytest.fixture
    def out(self, dm, payloads, site_id):
        return _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)

    def test_ok_result_has_every_documented_key(self, out):
        assert out["status"] == "ok"
        assert RESULT_KEYS_OK <= set(out), f"missing: {RESULT_KEYS_OK - set(out)}"

    def test_site_id_is_echoed(self, out, site_id):
        assert out["site_id"] == site_id

    def test_today_is_the_explicit_date(self, out):
        assert out["today"] == TODAY
        assert type(out["today"]) is date

    def test_fetched_at_is_an_aware_utc_datetime(self, dm, payloads, site_id):
        before = datetime.now(ZoneInfo("UTC"))
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        after = datetime.now(ZoneInfo("UTC"))
        fetched = out["fetched_at"]
        assert isinstance(fetched, datetime)
        assert fetched.tzinfo is not None
        assert fetched.utcoffset() == timedelta(0)
        assert before <= fetched <= after

    def test_observed_is_a_cfs_series_indexed_by_date(self, out):
        observed = out["observed"]
        assert isinstance(observed, pd.Series)
        assert len(observed) > 0
        assert all(isinstance(d, date) and not isinstance(d, datetime) for d in observed.index)
        for d in (date(2026, 12, 10), date(2026, 12, 23)):
            assert float(observed[d]) == pytest.approx(_obs_value(d))

    def test_pairs_has_a_frame_for_all_three_models(self, out):
        assert set(out["pairs"]) == set(MODELS)
        for model in MODELS:
            assert isinstance(out["pairs"][model], pd.DataFrame)
            assert {"model", "issue_date", "valid_date", "lead", "forecast_cfs",
                    "observed_cfs"} <= set(out["pairs"][model].columns)

    def test_pairs_are_those_build_pairs_gives_for_the_fetched_payloads(self, out, fv, payloads):
        for model in MODELS:
            want = _expected_pairs(fv, payloads, model)
            assert len(want) > 0
            assert _pair_set(out["pairs"][model]) == _pair_set(want), model

    def test_pairs_are_scored_against_the_supplied_observations(self, out):
        for model in MODELS:
            for row in out["pairs"][model].itertuples():
                assert float(row.observed_cfs) == pytest.approx(_obs_value(_as_date(row.valid_date)))

    def test_no_pair_for_the_current_day_or_outside_the_14_day_window(self, out):
        for model in MODELS:
            valid = {_as_date(v) for v in out["pairs"][model]["valid_date"]}
            assert min(valid) >= TODAY - timedelta(days=14)
            assert max(valid) <= TODAY - timedelta(days=1)

    def test_summary_is_a_summarize_result_for_the_pairs(self, out):
        summary = out["summary"]
        assert isinstance(summary, dict)
        assert SUMMARY_KEYS <= set(summary)
        assert summary["models"] == MODELS
        for model in MODELS:
            assert len(summary["error_grid"][model]) == len(out["pairs"][model])
        assert summary["coverage"] is not None

    def test_stage_gauge_is_a_bool_and_false_when_not_listed(self, out):
        assert out["stage_gauge"] is False

    def test_models_has_status_newest_issue_and_n_pairs_for_all_three(self, out):
        assert set(out["models"]) == set(MODELS)
        for model in MODELS:
            info = out["models"][model]
            assert {"status", "newest_issue", "n_pairs"} <= set(info)
            assert info["status"] in MODEL_STATUSES
            assert isinstance(info["n_pairs"], numbers.Integral)

    def test_all_three_models_are_ok_with_recorded_payloads(self, out):
        assert {m: out["models"][m]["status"] for m in MODELS} == {m: "ok" for m in MODELS}

    def test_n_pairs_is_the_number_of_pairs(self, out):
        for model in MODELS:
            assert out["models"][model]["n_pairs"] == len(out["pairs"][model])
        # By hand from the recorded payloads, today = 2026-12-24:
        # NWRFC runs 12-11..12-16 give 7 scoreable leads each (42), runs
        # 12-17..12-22 give 6+5+4+3+2+1 (21) -> 63.
        assert out["models"]["nwrfc"]["n_pairs"] == 63
        # Mamba issues 12-15 and 12-16 give leads 1-8 (16), 12-17..12-23 give
        # 7+6+5+4+3+2+1 (28) -> 44. 12-14 is a late re-issue (R6), 12-24 has no
        # complete valid day.
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == 44

    def test_newest_issue_is_the_newest_issue_date_among_the_pairs_r26(self, out):
        # lead 1 of an NWRFC / ResidCast run is valid the day after issue, so the
        # newest run with a complete valid day is 12-22; Mamba's lead 1 is valid
        # on its issue date, so its newest is 12-23.
        assert out["models"]["nwrfc"]["newest_issue"] == date(2026, 12, 22)
        assert out["models"]["resid_cast"]["newest_issue"] == date(2026, 12, 22)
        assert out["models"]["ecmwf_mamba"]["newest_issue"] == date(2026, 12, 23)
        for model in MODELS:
            newest = out["models"][model]["newest_issue"]
            assert isinstance(newest, date) and not isinstance(newest, datetime)
            assert newest == max(_as_date(d) for d in out["pairs"][model]["issue_date"])


class TestSourceCalls:
    def test_each_source_is_fetched_once_with_the_right_identifier(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, today=TODAY)
        client.fetch_nwrfc.assert_called_once_with(NWRFC_ID)
        client.fetch_resid_cast.assert_called_once_with(NWRFC_ID)
        client.fetch_mamba.assert_called_once_with(BASIN_KEY)

    def test_nwrfc_id_is_looked_up_for_the_site(self, dm, payloads, site_id):
        client = _client(payloads)
        _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert client.nwrfc_id_for_site.call_args.args[0] == site_id

    def test_mamba_basin_is_looked_up_with_site_and_agency(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads))
        mgr.get_recent_verification(site_id, today=TODAY)
        mgr._ensemble_forecast.basin_key_for_site.assert_called_with(site_id, agency="USGS")

    def test_agency_argument_reaches_the_basin_lookup(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads))
        mgr.get_recent_verification(site_id, agency="EC", today=TODAY)
        mgr._ensemble_forecast.basin_key_for_site.assert_called_with(site_id, agency="EC")


# ---------------------------------------------------------------------------
# per-model statuses
# ---------------------------------------------------------------------------

class TestModelStatuses:
    @pytest.mark.parametrize("model", MODELS)
    def test_no_data_when_the_source_answers_with_nothing(self, dm, payloads, site_id, model):
        client = _client(payloads, **{model: []})
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        info = out["models"][model]
        assert info["status"] == "no_data"
        assert info["n_pairs"] == 0
        assert info["newest_issue"] is None
        assert len(out["pairs"][model]) == 0
        others = [m for m in MODELS if m != model]
        assert all(out["models"][m]["status"] == "ok" for m in others)
        assert out["summary"]["models"] == others

    def test_no_data_when_payloads_hold_nothing_scoreable(self, dm, payloads, site_id):
        """Source answered, but no run has a valid date in the window that also
        has an observation: observations stop on 2026-12-05."""
        frame = _obs_frame(end=date(2026, 12, 5))
        out = _manager(dm, _client(payloads), observations=frame).get_recent_verification(
            site_id, today=TODAY)
        assert out["status"] == "ok"
        for model in MODELS:
            assert out["models"][model] == {"status": "no_data", "newest_issue": None,
                                            "n_pairs": 0} or (
                out["models"][model]["status"] == "no_data"
                and out["models"][model]["n_pairs"] == 0
                and out["models"][model]["newest_issue"] is None)
        assert out["summary"]["models"] == []

    def test_not_applicable_without_an_nwrfc_id_and_sources_not_called(self, dm, payloads, site_id):
        client = _client(payloads, nwrfc_id=None)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert client.fetch_nwrfc.call_count == 0
        assert client.fetch_resid_cast.call_count == 0
        for model in ("nwrfc", "resid_cast"):
            assert out["models"][model]["status"] == "not_applicable"
            assert out["models"][model]["n_pairs"] == 0
            assert out["models"][model]["newest_issue"] is None
            assert len(out["pairs"][model]) == 0
        assert out["models"]["ecmwf_mamba"]["status"] == "ok"
        assert client.fetch_mamba.call_count == 1
        assert out["summary"]["models"] == ["ecmwf_mamba"]          # R24: one model only

    def test_not_applicable_without_a_basin_key_and_mamba_not_called(self, dm, payloads, site_id):
        client = _client(payloads)
        out = _manager(dm, client, basin_key=None).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert client.fetch_mamba.call_count == 0
        assert out["models"]["ecmwf_mamba"]["status"] == "not_applicable"
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == 0
        assert out["models"]["ecmwf_mamba"]["newest_issue"] is None
        assert out["models"]["nwrfc"]["status"] == "ok"
        assert out["models"]["resid_cast"]["status"] == "ok"
        assert out["summary"]["models"] == ["nwrfc", "resid_cast"]
        assert out["summary"]["coverage"] is None

    def test_gauge_with_no_forecast_source_is_ok_with_nothing_applicable_r24(
            self, dm, payloads, site_id):
        # SPEC QUESTION: for a gauge with neither an NWRFC id nor a Mamba basin
        # the top-level status is read as "ok" (observations loaded) with every
        # model "not_applicable"; the tab derives "no forecasts are verified for
        # this gauge" from that. The plan defines no separate top-level status.
        client = _client(payloads, nwrfc_id=None)
        out = _manager(dm, client, basin_key=None).get_recent_verification(site_id, today=TODAY)
        assert _fetch_count(client) == 0
        assert out["status"] == "ok"
        assert all(out["models"][m]["status"] == "not_applicable" for m in MODELS)
        assert set(out["pairs"]) == set(MODELS)
        assert out["summary"]["models"] == []

    @pytest.mark.parametrize("model", MODELS)
    def test_unavailable_source_is_named_and_the_others_still_come_back_r25(
            self, dm, rvc, payloads, site_id, model):
        client = _client(payloads, **{model: rvc.SourceUnavailable("the service did not respond")})
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        info = out["models"][model]
        assert info["status"] == "unavailable"
        assert info["n_pairs"] == 0
        assert info["newest_issue"] is None
        assert len(out["pairs"][model]) == 0
        others = [m for m in MODELS if m != model]
        for other in others:
            assert out["models"][other]["status"] == "ok"
            assert out["models"][other]["n_pairs"] > 0
            assert len(out["pairs"][other]) > 0
        assert out["summary"]["models"] == others

    def test_every_source_unavailable_still_returns_ok_with_all_unavailable_r25(
            self, dm, rvc, payloads, site_id):
        down = rvc.SourceUnavailable("down")
        client = _client(payloads, nwrfc=down, resid_cast=down, ecmwf_mamba=down)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert all(out["models"][m]["status"] == "unavailable" for m in MODELS)
        assert out["summary"]["models"] == []

    def test_unavailable_is_distinct_from_no_data(self, dm, rvc, payloads, site_id):
        client = _client(payloads, nwrfc=rvc.SourceUnavailable("down"), resid_cast=[])
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["models"]["nwrfc"]["status"] == "unavailable"
        assert out["models"]["resid_cast"]["status"] == "no_data"
        assert out["models"]["ecmwf_mamba"]["status"] == "ok"


# ---------------------------------------------------------------------------
# never raises
# ---------------------------------------------------------------------------

class TestNeverRaises:
    @pytest.mark.parametrize("model", MODELS)
    def test_arbitrary_exception_from_a_fetch_does_not_escape(self, dm, payloads, site_id, model):
        # SPEC QUESTION: the plan maps only SourceUnavailable to "unavailable".
        # An unexpected exception from a fetch is read as "unavailable" too (the
        # source did not deliver); the other models must still come back.
        client = _client(payloads, **{model: RuntimeError("boom")})
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["models"][model]["status"] == "unavailable"
        for other in (m for m in MODELS if m != model):
            assert out["models"][other]["status"] == "ok"

    @pytest.mark.parametrize("model, garbage", [
        ("nwrfc", [{"detail": "Not found."}, {}]),
        ("resid_cast", [{"unexpected": True}]),
        ("resid_cast", {"detail": "not a list"}),
        ("ecmwf_mamba", [{"basin": None}]),
        ("ecmwf_mamba", None),
    ], ids=["nwrfc_error_bodies", "resid_wrong_keys", "resid_not_a_list", "mamba_wrong_keys",
            "mamba_none"])
    def test_malformed_payload_does_not_escape(self, dm, payloads, site_id, model, garbage):
        client = _client(payloads, **{model: garbage})
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["models"][model]["status"] in {"no_data", "unavailable"}
        assert out["models"][model]["n_pairs"] == 0
        for other in (m for m in MODELS if m != model):
            assert out["models"][other]["status"] == "ok"

    def test_enabled_raising_does_not_escape(self, dm, payloads, site_id):
        client = _client(payloads)
        client.enabled.side_effect = RuntimeError("boom")
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert isinstance(out, dict) and out["status"] in TOP_STATUSES

    def test_nwrfc_lookup_raising_does_not_escape(self, dm, payloads, site_id):
        client = _client(payloads)
        client.nwrfc_id_for_site.side_effect = OSError("crosswalk unreadable")
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert isinstance(out, dict) and out["status"] in TOP_STATUSES

    def test_basin_lookup_raising_does_not_escape(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads))
        mgr._ensemble_forecast.basin_key_for_site.side_effect = RuntimeError("registry down")
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert isinstance(out, dict) and out["status"] in TOP_STATUSES
        if out["status"] == "ok":
            assert out["models"]["nwrfc"]["status"] == "ok"
            assert out["models"]["ecmwf_mamba"]["status"] in {"not_applicable", "unavailable"}

    def test_missing_ensemble_adapter_does_not_escape(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads))
        mgr._ensemble_forecast = None
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert isinstance(out, dict) and out["status"] in TOP_STATUSES

    def test_observations_raising_does_not_escape(self, dm, payloads, site_id):
        mgr = _manager(dm, _client(payloads), observations=ValueError("bad frame"))
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "no_observations"


# ---------------------------------------------------------------------------
# today
# ---------------------------------------------------------------------------

class TestToday:
    def test_today_defaults_to_the_current_pacific_date(self, dm, payloads, site_id):
        pacific = ZoneInfo("America/Los_Angeles")
        before = datetime.now(pacific).date()
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id)
        after = datetime.now(pacific).date()
        assert out["status"] == "ok"
        assert isinstance(out["today"], date) and not isinstance(out["today"], datetime)
        assert out["today"] in {before, after}

    def test_explicit_today_moves_the_14_day_window(self, dm, fv, payloads, site_id):
        earlier = date(2026, 12, 20)
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=earlier)
        assert out["today"] == earlier
        for model in MODELS:
            valid = {_as_date(v) for v in out["pairs"][model]["valid_date"]}
            assert valid, model
            assert max(valid) <= date(2026, 12, 19)
            assert min(valid) >= date(2026, 12, 6)
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, today=earlier))
        # newest issue with a complete valid day before 12-20
        assert out["models"]["nwrfc"]["newest_issue"] == date(2026, 12, 18)
        assert out["models"]["ecmwf_mamba"]["newest_issue"] == date(2026, 12, 19)

    def test_a_day_without_an_observation_is_not_scored(self, dm, payloads, site_id):
        """R4 through the data layer: the gap is left as a gap, never filled."""
        gap = date(2026, 12, 21)
        frame = _obs_frame(drop=(gap,))
        out = _manager(dm, _client(payloads), observations=frame).get_recent_verification(
            site_id, today=TODAY)
        assert gap not in set(out["observed"].index)
        for model in MODELS:
            valid = {_as_date(v) for v in out["pairs"][model]["valid_date"]}
            assert gap not in valid
            assert date(2026, 12, 22) in valid


# ---------------------------------------------------------------------------
# R8: stage-as-discharge gauges
# ---------------------------------------------------------------------------

class TestStageGauges:
    def test_listed_gauge_sets_stage_gauge_true_r8(self, dm, payloads, site_id, monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": ["XXXW1", NWRFC_ID]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is True

    def test_listed_gauge_drops_nwrfc_and_resid_cast_issues_before_the_cutoff_r8(
            self, dm, fv, payloads, site_id, monkeypatch, tmp_path):
        cutoff = date(2026, 12, 18)
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": [NWRFC_ID]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        for model in ("nwrfc", "resid_cast"):
            issues = {_as_date(d) for d in out["pairs"][model]["issue_date"]}
            assert issues, model
            assert min(issues) == cutoff, model            # the cutoff date itself is kept
            assert _pair_set(out["pairs"][model]) == _pair_set(
                _expected_pairs(fv, payloads, model, cutoff=cutoff))
        # NWRFC runs 12-18..12-22 leave 5+4+3+2+1 scoreable leads
        assert out["models"]["nwrfc"]["n_pairs"] == 15
        assert out["models"]["nwrfc"]["newest_issue"] == date(2026, 12, 22)

    def test_listed_gauge_leaves_mamba_unaffected_r8(self, dm, fv, payloads, site_id,
                                                     monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": [NWRFC_ID]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        mamba = out["pairs"]["ecmwf_mamba"]
        assert min(_as_date(d) for d in mamba["issue_date"]) == date(2026, 12, 15)
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == 44
        assert _pair_set(mamba) == _pair_set(_expected_pairs(fv, payloads, "ecmwf_mamba"))

    def test_cutoff_is_read_from_the_file_not_hard_coded_r8(self, dm, payloads, site_id,
                                                            monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-20", "nwrfc_ids": [NWRFC_ID]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        for model in ("nwrfc", "resid_cast"):
            assert min(_as_date(d) for d in out["pairs"][model]["issue_date"]) == date(2026, 12, 20)
        assert out["models"]["nwrfc"]["n_pairs"] == 6          # 3 + 2 + 1

    def test_summary_of_a_stage_gauge_is_built_from_the_filtered_pairs_r8(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": [NWRFC_ID]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        grid = out["summary"]["error_grid"]["nwrfc"]
        assert len(grid) == 15
        assert min(_as_date(d) for d in grid["issue_date"]) == date(2026, 12, 18)

    def test_unlisted_gauge_is_not_a_stage_gauge_and_keeps_every_issue(
            self, dm, payloads, site_id, monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": ["XXXW1", "YYYO3"]})
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == 63
        assert min(_as_date(d) for d in out["pairs"]["nwrfc"]["issue_date"]) == date(2026, 12, 11)

    def test_missing_file_means_no_gauge_is_listed(self, dm, payloads, site_id):
        # the autouse fixture points the path at a file that does not exist
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == 63

    @pytest.mark.parametrize("content", [
        "{not json",
        "[]",
        json.dumps({"nwrfc_ids": "CGMW1"}),
    ], ids=["invalid_json", "wrong_top_level_type", "no_cutoff_and_ids_not_a_list"])
    def test_unreadable_file_means_no_gauge_is_listed(self, dm, payloads, site_id, monkeypatch,
                                                      tmp_path, content):
        # SPEC QUESTION: "unreadable" is read to include a file that parses but
        # does not have the documented shape (third case: ids not a list and no
        # cutoff). No gauge is listed and nothing is raised.
        _write_stage_file(dm, monkeypatch, tmp_path, content)
        out = _manager(dm, _client(payloads)).get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["stage_gauge"] is False
        assert out["models"]["nwrfc"]["n_pairs"] == 63

    def test_gauge_without_an_nwrfc_id_is_never_a_stage_gauge(self, dm, payloads, site_id,
                                                              monkeypatch, tmp_path):
        _write_stage_file(dm, monkeypatch, tmp_path,
                          {"cutoff_issue_date": "2026-12-18", "nwrfc_ids": [NWRFC_ID]})
        client = _client(payloads, nwrfc_id=None)
        out = _manager(dm, client).get_recent_verification(site_id, today=TODAY)
        assert out["stage_gauge"] is False
        assert out["models"]["ecmwf_mamba"]["n_pairs"] == 44


# ---------------------------------------------------------------------------
# R26: one-hour cache, ok results only, per (site_id, agency)
# ---------------------------------------------------------------------------

class TestCaching:
    def test_second_call_within_the_hour_makes_no_client_calls_r26(self, dm, payloads, site_id, clock):
        client = _client(payloads)
        mgr = _manager(dm, client)
        first = mgr.get_recent_verification(site_id, today=TODAY)
        assert first["status"] == "ok"
        assert _fetch_count(client) == 3
        clock(3599)
        second = mgr.get_recent_verification(site_id, today=TODAY)
        assert _fetch_count(client) == 3
        assert second["status"] == "ok"
        assert second["fetched_at"] == first["fetched_at"]
        assert second["models"] == first["models"]

    def test_cache_expires_after_one_hour_r26(self, dm, payloads, site_id, clock):
        client = _client(payloads)
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, today=TODAY)
        clock(3601)
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert _fetch_count(client) == 6

    def test_no_observations_result_is_not_cached(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client, observations=pd.DataFrame())
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "no_observations"
        mgr.get_current_year_data.return_value = _obs_frame()
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert out["models"]["nwrfc"]["n_pairs"] == 63

    def test_failed_observations_result_is_not_cached(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client, observations=RuntimeError("down"))
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "no_observations"
        mgr.get_current_year_data.side_effect = None
        mgr.get_current_year_data.return_value = _obs_frame()
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "ok"

    def test_disabled_result_is_not_cached(self, dm, payloads, site_id):
        client = _client(payloads, enabled=False)
        mgr = _manager(dm, client)
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "disabled"
        client.enabled.return_value = True
        out = mgr.get_recent_verification(site_id, today=TODAY)
        assert out["status"] == "ok"
        assert _fetch_count(client) == 3

    def test_cache_is_per_site(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        other_site = site_id + "9"
        first = mgr.get_recent_verification(site_id, today=TODAY)
        other = mgr.get_recent_verification(other_site, today=TODAY)
        assert _fetch_count(client) == 6
        assert first["site_id"] == site_id
        assert other["site_id"] == other_site
        mgr.get_recent_verification(site_id, today=TODAY)
        mgr.get_recent_verification(other_site, today=TODAY)
        assert _fetch_count(client) == 6

    def test_cache_is_per_agency(self, dm, payloads, site_id):
        client = _client(payloads)
        mgr = _manager(dm, client)
        mgr.get_recent_verification(site_id, agency="USGS", today=TODAY)
        assert _fetch_count(client) == 3
        mgr.get_recent_verification(site_id, agency="EC", today=TODAY)
        assert _fetch_count(client) == 6
        mgr.get_recent_verification(site_id, agency="USGS", today=TODAY)
        mgr.get_recent_verification(site_id, agency="EC", today=TODAY)
        mgr.get_recent_verification(site_id, today=TODAY)            # default agency is USGS
        assert _fetch_count(client) == 6

    def test_cached_ok_result_survives_the_client_being_switched_off_only_until_checked(
            self, dm, payloads, site_id):
        # SPEC QUESTION: "disabled" is defined on the client state ("client is
        # None or not enabled; nothing is fetched"). Read as: the flag is checked
        # before the cache, so a disabled client reports "disabled" even when an
        # ok result is still cached.
        client = _client(payloads)
        mgr = _manager(dm, client)
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "ok"
        client.enabled.return_value = False
        assert mgr.get_recent_verification(site_id, today=TODAY)["status"] == "disabled"
        assert _fetch_count(client) == 3
