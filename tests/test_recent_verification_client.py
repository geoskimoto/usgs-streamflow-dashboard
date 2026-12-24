"""RecentVerificationClient -- HTTP client for the three recent-verification sources
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4b,
section 6 and section 7; data side of R25).

Written BEFORE the implementation exists: resid_cast/recent_verification_client.py
is not there yet, so every test is expected to fail with ModuleNotFoundError.
The module is imported through the `rvc` fixture so that the missing module
fails tests one by one instead of aborting collection.

No network: `client._session` is replaced by a MagicMock and every assertion is
on `session.get(url, params=..., headers=..., timeout=...)` as section 4b
specifies. Happy-path bodies are the payloads recorded from the live loopback
services (tests/fixtures/recent_verif_*.json).

Configuration is set with monkeypatch.setenv / delenv only. All hosts and tokens
below are made up.

READINGS THE TESTS DEPEND ON
  * The client is built with no arguments, after the environment is set.
  * A query value may be given in `params=` or inline in the URL (the plan
    writes both forms); the helpers merge the two before comparing.

`# SPEC QUESTION:` marks a reading the plan does not settle.
"""
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CROSSWALK = PROJECT_ROOT / "data" / "nwrfc_usgs_crosswalk.json"

VERIF_HOST = "verif-host.internal.test"
RESID_HOST = "resid-host.internal.test"
ENS_HOST = "ens-host.internal.test"
PRECIP_HOST = "precip-host.internal.test"
VERIF_URL = f"http://{VERIF_HOST}:8003"
RESID_URL = f"http://{RESID_HOST}:8001"
ENS_URL = f"http://{ENS_HOST}:8002"
PRECIP_URL = f"http://{PRECIP_HOST}:8004"
VERIF_TOKEN = "verif-s3cr3t-token-AAA"
RESID_TOKEN = "resid-s3cr3t-token-BBB"
ENS_TOKEN = "ens-s3cr3t-token-CCC"
ALL_HOSTS = (VERIF_HOST, RESID_HOST, ENS_HOST, PRECIP_HOST)
ALL_TOKENS = (VERIF_TOKEN, RESID_TOKEN, ENS_TOKEN)

NWRFC_ID = "CGMW1"
BASIN_KEY = "hysets_12027500"

ENV_VARS = ("USE_RECENT_VERIFICATION", "VERIFICATION_API_URL", "VERIFICATION_API_TOKEN",
            "RESID_CAST_API_URL", "RESID_CAST_API_TOKEN", "ENSEMBLE_CAST_API_URL",
            "PRECIP_CAST_API_URL", "ENSEMBLE_CAST_API_TOKEN")


def _load(name):
    with open(FIXTURES / name) as f:
        return json.load(f)


@pytest.fixture(scope="module")
def nwrfc_fx():
    return _load("recent_verif_nwrfc_CGMW1.json")


@pytest.fixture(scope="module")
def resid_fx():
    return _load("recent_verif_resid_cast_CGMW1.json")


@pytest.fixture(scope="module")
def mamba_fx():
    return _load("recent_verif_mamba_12027500.json")


@pytest.fixture(scope="module")
def rvc():
    from resid_cast import recent_verification_client as rvc
    return rvc


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Start every test with none of the client's variables set."""
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def full_env(monkeypatch):
    monkeypatch.setenv("USE_RECENT_VERIFICATION", "true")
    monkeypatch.setenv("VERIFICATION_API_URL", VERIF_URL)
    monkeypatch.setenv("VERIFICATION_API_TOKEN", VERIF_TOKEN)
    monkeypatch.setenv("RESID_CAST_API_URL", RESID_URL)
    monkeypatch.setenv("RESID_CAST_API_TOKEN", RESID_TOKEN)
    monkeypatch.setenv("ENSEMBLE_CAST_API_URL", ENS_URL)
    monkeypatch.setenv("ENSEMBLE_CAST_API_TOKEN", ENS_TOKEN)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _resp(status=200, body=None):
    """House-style mocked response (see tests/test_ensemble_adapter.py). The
    HTTPError carries the response so either status_code or raise_for_status
    based handling sees the same status."""
    r = MagicMock()
    r.status_code = status
    r.ok = status < 400
    r.json.return_value = body if body is not None else {}
    if status >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(str(status), response=r)
    else:
        r.raise_for_status.return_value = None
    return r


def _client(rvc, handler):
    """Client with a mocked session. handler(path, params) -> response or raises."""
    client = rvc.RecentVerificationClient()
    session = MagicMock()

    def _get(*args, **kwargs):
        path, params = _split(args, kwargs)
        return handler(path, params)

    session.get.side_effect = _get
    client._session = session
    return client, session


def _split(args, kwargs):
    """(url without query, merged {param: str}) of one session.get call."""
    url = args[0] if args else kwargs["url"]
    parts = urlsplit(url)
    params = {k: str(v) for k, v in parse_qsl(parts.query)}
    params.update({k: str(v) for k, v in (kwargs.get("params") or {}).items()})
    return f"{parts.scheme}://{parts.netloc}{parts.path}", params


def _calls(session):
    """[(url, params, headers, timeout)] for every session.get call, in order."""
    out = []
    for c in session.get.call_args_list:
        url, params = _split(c.args, c.kwargs)
        out.append((url, params, c.kwargs.get("headers") or {}, c.kwargs.get("timeout")))
    return out


def _run_date_keys(nwrfc_fx):
    return [r["run_date"][:10] for r in nwrfc_fx["runs"]]


def _nwrfc_handler(nwrfc_fx, overrides=None):
    overrides = overrides or {}

    def handler(path, params):
        if path.endswith("/api/v1/daily/runs/"):
            return _resp(200, nwrfc_fx["runs"])
        run_date = params.get("run_date")
        if run_date in overrides:
            action = overrides[run_date]
            if isinstance(action, Exception):
                raise action
            return action
        return _resp(200, nwrfc_fx["timeseries"][run_date])
    return handler


def _mamba_handler(mamba_fx, overrides=None):
    overrides = overrides or {}
    by_date = {b["run"]["issue_date"]: b for b in mamba_fx["bodies"]}

    def handler(path, params):
        if path.endswith("/issues/"):
            return _resp(200, mamba_fx["issues"])
        issue_date = path.rstrip("/").rsplit("/", 1)[-1]
        if issue_date in overrides:
            action = overrides[issue_date]
            if isinstance(action, Exception):
                raise action
            return action
        return _resp(200, by_date[issue_date])
    return handler


def _first_request_failure(kind):
    """A handler whose every request fails in the named way."""
    def handler(path, params):
        if kind == "connection":
            raise requests.exceptions.ConnectionError(
                f"HTTPConnectionPool(host='{path}', port=8003): Max retries exceeded "
                f"with url: {path} (Caused by NewConnectionError)")
        if kind == "timeout":
            raise requests.exceptions.Timeout(f"Read timed out. url={path}")
        return _resp(int(kind), {"detail": f"error at {path}"})
    return handler


FETCHES = [("fetch_nwrfc", NWRFC_ID), ("fetch_resid_cast", NWRFC_ID), ("fetch_mamba", BASIN_KEY)]
FETCH_IDS = [f[0] for f in FETCHES]
FIRST_REQUEST_FAILURES = ["connection", "timeout", "401", "403", "500", "503"]


# ---------------------------------------------------------------------------
# enabled()
# ---------------------------------------------------------------------------

class TestEnabled:
    @pytest.mark.parametrize("flag, url, expected", [
        (None, None, False),
        (None, VERIF_URL, False),          # flag defaults to false
        ("false", VERIF_URL, False),
        ("false", None, False),
        ("true", None, False),             # flag on but verification API unconfigured
        ("true", "", False),               # empty URL is not "set"
        ("", VERIF_URL, False),
        ("true", VERIF_URL, True),
    ])
    def test_enabled_truth_table(self, rvc, monkeypatch, flag, url, expected):
        if flag is not None:
            monkeypatch.setenv("USE_RECENT_VERIFICATION", flag)
        if url is not None:
            monkeypatch.setenv("VERIFICATION_API_URL", url)
        assert rvc.RecentVerificationClient().enabled() is expected

    def test_enabled_flag_is_case_insensitive(self, rvc, monkeypatch):
        # SPEC QUESTION: the plan says only "the flag is true". Read as the house
        # convention used by RESID_CAST_USE_API: value.lower() == "true".
        monkeypatch.setenv("USE_RECENT_VERIFICATION", "True")
        monkeypatch.setenv("VERIFICATION_API_URL", VERIF_URL)
        assert rvc.RecentVerificationClient().enabled() is True

    def test_enabled_does_not_need_the_other_services(self, rvc, monkeypatch):
        monkeypatch.setenv("USE_RECENT_VERIFICATION", "true")
        monkeypatch.setenv("VERIFICATION_API_URL", VERIF_URL)
        assert rvc.RecentVerificationClient().enabled() is True   # no resid/ensemble URL

    def test_enabled_makes_no_http_request(self, rvc, full_env):
        client, session = _client(rvc, lambda p, q: _resp(200, []))
        client.enabled()
        assert session.get.call_count == 0

    def test_source_unavailable_is_an_exception(self, rvc):
        assert issubclass(rvc.SourceUnavailable, Exception)


# ---------------------------------------------------------------------------
# fetch_nwrfc
# ---------------------------------------------------------------------------

class TestFetchNwrfc:
    def test_first_request_is_the_daily_runs_list(self, rvc, full_env, nwrfc_fx):
        client, session = _client(rvc, _nwrfc_handler(nwrfc_fx))
        client.fetch_nwrfc(NWRFC_ID)
        url, params, headers, timeout = _calls(session)[0]
        assert url == f"{VERIF_URL}/api/v1/daily/runs/"
        assert headers.get("Authorization") == f"Bearer {VERIF_TOKEN}"
        assert timeout is not None

    def test_one_timeseries_request_per_run_date_as_yyyy_mm_dd(self, rvc, full_env, nwrfc_fx):
        client, session = _client(rvc, _nwrfc_handler(nwrfc_fx))
        client.fetch_nwrfc(NWRFC_ID)
        follow_ups = _calls(session)[1:]
        assert len(follow_ups) == 14
        for url, params, headers, timeout in follow_ups:
            assert url == f"{VERIF_URL}/api/v1/daily/stations/{NWRFC_ID}/timeseries/"
            assert headers.get("Authorization") == f"Bearer {VERIF_TOKEN}"
            assert timeout is not None
        # the runs list carries '2026-12-24T00:00:00'; the query wants the date only
        assert sorted(p["run_date"] for _, p, _, _ in follow_ups) == sorted(_run_date_keys(nwrfc_fx))

    def test_happy_path_returns_timeseries_bodies(self, rvc, full_env, nwrfc_fx):
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx))
        out = client.fetch_nwrfc(NWRFC_ID)
        assert isinstance(out, list)
        assert all(isinstance(b, dict) for b in out)
        recorded = list(nwrfc_fx["timeseries"].values())
        assert all(b in recorded for b in out)
        with_rows = [b for b in recorded if b["run_date"]]
        assert all(b in out for b in with_rows)

    def test_fetched_bodies_normalize_to_non_empty_runs(self, rvc, fv, full_env, nwrfc_fx):
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx))
        runs = fv.normalize_nwrfc(client.fetch_nwrfc(NWRFC_ID))
        assert len(runs) > 0
        assert runs == fv.normalize_nwrfc(list(nwrfc_fx["timeseries"].values()))

    def test_404_for_one_run_date_is_skipped(self, rvc, fv, full_env, nwrfc_fx):
        client, session = _client(rvc, _nwrfc_handler(
            nwrfc_fx, {"2026-12-20": _resp(404, {"detail": "Not found."})}))
        out = client.fetch_nwrfc(NWRFC_ID)
        assert session.get.call_count == 15                 # still tried every run date
        assert nwrfc_fx["timeseries"]["2026-12-20"] not in out
        assert nwrfc_fx["timeseries"]["2026-12-19"] in out
        issue_dates = {str(r["issue_date"]) for r in fv.normalize_nwrfc(out)}
        assert "2026-12-20" not in issue_dates and "2026-12-19" in issue_dates

    @pytest.mark.parametrize("failure", [
        requests.exceptions.ConnectionError("refused"),
        requests.exceptions.Timeout("timed out"),
        500,
    ], ids=["connection", "timeout", "500"])
    def test_one_failing_follow_up_is_skipped(self, rvc, full_env, nwrfc_fx, failure):
        action = _resp(failure, {}) if isinstance(failure, int) else failure
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx, {"2026-12-18": action}))
        out = client.fetch_nwrfc(NWRFC_ID)
        assert nwrfc_fx["timeseries"]["2026-12-18"] not in out
        assert nwrfc_fx["timeseries"]["2026-12-17"] in out
        assert nwrfc_fx["timeseries"]["2026-12-19"] in out

    def test_all_follow_ups_failing_raises_source_unavailable(self, rvc, full_env, nwrfc_fx):
        overrides = {d: _resp(500, {}) for d in _run_date_keys(nwrfc_fx)}
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx, overrides))
        with pytest.raises(rvc.SourceUnavailable):
            client.fetch_nwrfc(NWRFC_ID)

    def test_all_follow_ups_timing_out_raises_source_unavailable(self, rvc, full_env, nwrfc_fx):
        overrides = {d: requests.exceptions.Timeout("timed out")
                     for d in _run_date_keys(nwrfc_fx)}
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx, overrides))
        with pytest.raises(rvc.SourceUnavailable):
            client.fetch_nwrfc(NWRFC_ID)

    def test_empty_runs_list_returns_empty_without_follow_ups(self, rvc, full_env):
        # SPEC QUESTION: "unless every follow-up fails" is vacuously true with no
        # follow-ups. Read as: the source answered and has nothing -> [].
        client, session = _client(rvc, lambda p, q: _resp(200, []))
        assert client.fetch_nwrfc(NWRFC_ID) == []
        assert session.get.call_count == 1


# ---------------------------------------------------------------------------
# fetch_resid_cast
# ---------------------------------------------------------------------------

class TestFetchResidCast:
    def test_request_url_params_and_bearer(self, rvc, full_env, resid_fx):
        client, session = _client(rvc, lambda p, q: _resp(200, resid_fx))
        client.fetch_resid_cast(NWRFC_ID)
        calls = _calls(session)
        assert len(calls) == 1
        url, params, headers, timeout = calls[0]
        assert url == f"{RESID_URL}/api/v1/stations/{NWRFC_ID}/forecasts/"
        assert params == {"limit": "20"}
        assert headers.get("Authorization") == f"Bearer {RESID_TOKEN}"
        assert timeout is not None

    def test_happy_path_returns_the_payload_list(self, rvc, full_env, resid_fx):
        client, _ = _client(rvc, lambda p, q: _resp(200, resid_fx))
        out = client.fetch_resid_cast(NWRFC_ID)
        assert isinstance(out, list)
        assert out == resid_fx
        assert len(out) == 20

    def test_fetched_payload_normalizes_to_non_empty_runs(self, rvc, fv, full_env, resid_fx):
        client, _ = _client(rvc, lambda p, q: _resp(200, resid_fx))
        runs = fv.normalize_resid_cast(client.fetch_resid_cast(NWRFC_ID))
        assert len(runs) > 0
        assert runs == fv.normalize_resid_cast(resid_fx)

    def test_empty_payload_returns_empty_list(self, rvc, full_env):
        client, _ = _client(rvc, lambda p, q: _resp(200, []))
        assert client.fetch_resid_cast(NWRFC_ID) == []


# ---------------------------------------------------------------------------
# fetch_mamba
# ---------------------------------------------------------------------------

class TestFetchMamba:
    def test_first_request_is_the_issues_list(self, rvc, full_env, mamba_fx):
        client, session = _client(rvc, _mamba_handler(mamba_fx))
        client.fetch_mamba(BASIN_KEY)
        url, params, headers, timeout = _calls(session)[0]
        assert url == f"{ENS_URL}/api/v1/ensemble-forecasts/basins/{BASIN_KEY}/issues/"
        assert params == {"limit": "30"}
        assert headers.get("Authorization") == f"Bearer {ENS_TOKEN}"
        assert timeout is not None

    def test_one_request_per_listed_issue_date_in_cfs(self, rvc, full_env, mamba_fx):
        client, session = _client(rvc, _mamba_handler(mamba_fx))
        client.fetch_mamba(BASIN_KEY)
        follow_ups = _calls(session)[1:]
        listed = [i["issue_date"] for i in mamba_fx["issues"]["issues"]]
        assert len(follow_ups) == len(listed) == 11
        base = f"{ENS_URL}/api/v1/ensemble-forecasts/basins/{BASIN_KEY}/issues/"
        assert sorted(u for u, _, _, _ in follow_ups) == sorted(f"{base}{d}/" for d in listed)
        for url, params, headers, timeout in follow_ups:
            assert params == {"units": "cfs"}
            assert headers.get("Authorization") == f"Bearer {ENS_TOKEN}"
            assert timeout is not None

    def test_happy_path_returns_issue_bodies(self, rvc, full_env, mamba_fx):
        client, _ = _client(rvc, _mamba_handler(mamba_fx))
        out = client.fetch_mamba(BASIN_KEY)
        assert isinstance(out, list)
        assert len(out) == 11
        assert all(b in mamba_fx["bodies"] for b in out)
        assert all(b in out for b in mamba_fx["bodies"])

    def test_fetched_bodies_normalize_to_non_empty_runs(self, rvc, fv, full_env, mamba_fx):
        client, _ = _client(rvc, _mamba_handler(mamba_fx))
        runs = fv.normalize_mamba(client.fetch_mamba(BASIN_KEY))
        assert len(runs) > 0
        assert runs == fv.normalize_mamba(mamba_fx["bodies"])

    @pytest.mark.parametrize("failure", [
        requests.exceptions.ConnectionError("refused"),
        requests.exceptions.Timeout("timed out"),
        500,
        404,
    ], ids=["connection", "timeout", "500", "404"])
    def test_one_failing_follow_up_is_skipped(self, rvc, full_env, mamba_fx, failure):
        action = _resp(failure, {}) if isinstance(failure, int) else failure
        client, session = _client(rvc, _mamba_handler(mamba_fx, {"2026-12-20": action}))
        out = client.fetch_mamba(BASIN_KEY)
        assert session.get.call_count == 12
        assert len(out) == 10
        assert "2026-12-20" not in {b["run"]["issue_date"] for b in out}

    def test_all_follow_ups_failing_raises_source_unavailable(self, rvc, full_env, mamba_fx):
        overrides = {i["issue_date"]: requests.exceptions.ConnectionError("refused")
                     for i in mamba_fx["issues"]["issues"]}
        client, _ = _client(rvc, _mamba_handler(mamba_fx, overrides))
        with pytest.raises(rvc.SourceUnavailable):
            client.fetch_mamba(BASIN_KEY)

    def test_no_listed_issues_returns_empty_without_follow_ups(self, rvc, full_env, mamba_fx):
        # SPEC QUESTION: same reading as the empty NWRFC runs list -> [].
        listing = dict(mamba_fx["issues"], issues=[], count=0, returned=0)
        client, session = _client(rvc, lambda p, q: _resp(200, listing))
        assert client.fetch_mamba(BASIN_KEY) == []
        assert session.get.call_count == 1


# ---------------------------------------------------------------------------
# environment fallbacks for the ensemble service
# ---------------------------------------------------------------------------

class TestEnsembleEnvFallbacks:
    def _first_call(self, rvc, mamba_fx):
        client, session = _client(rvc, _mamba_handler(mamba_fx))
        client.fetch_mamba(BASIN_KEY)
        return _calls(session)[0]

    def test_ensemble_url_wins_when_all_three_are_set(self, rvc, full_env, monkeypatch, mamba_fx):
        monkeypatch.setenv("PRECIP_CAST_API_URL", PRECIP_URL)
        url, _, _, _ = self._first_call(rvc, mamba_fx)
        assert url.startswith(ENS_URL + "/")

    def test_falls_back_to_precip_cast_url(self, rvc, full_env, monkeypatch, mamba_fx):
        monkeypatch.delenv("ENSEMBLE_CAST_API_URL")
        monkeypatch.setenv("PRECIP_CAST_API_URL", PRECIP_URL)
        url, _, _, _ = self._first_call(rvc, mamba_fx)
        assert url == f"{PRECIP_URL}/api/v1/ensemble-forecasts/basins/{BASIN_KEY}/issues/"

    def test_falls_back_to_resid_cast_url_last(self, rvc, full_env, monkeypatch, mamba_fx):
        monkeypatch.delenv("ENSEMBLE_CAST_API_URL")
        url, _, _, _ = self._first_call(rvc, mamba_fx)
        assert url == f"{RESID_URL}/api/v1/ensemble-forecasts/basins/{BASIN_KEY}/issues/"

    def test_ensemble_token_is_used_when_set(self, rvc, full_env, mamba_fx):
        _, _, headers, _ = self._first_call(rvc, mamba_fx)
        assert headers.get("Authorization") == f"Bearer {ENS_TOKEN}"

    def test_token_falls_back_to_resid_cast_token(self, rvc, full_env, monkeypatch, mamba_fx):
        monkeypatch.delenv("ENSEMBLE_CAST_API_TOKEN")
        _, _, headers, _ = self._first_call(rvc, mamba_fx)
        assert headers.get("Authorization") == f"Bearer {RESID_TOKEN}"

    def test_each_service_gets_its_own_token(self, rvc, full_env, nwrfc_fx, resid_fx, mamba_fx):
        """The verification token never travels to the other two services."""
        client, session = _client(rvc, _nwrfc_handler(nwrfc_fx))
        client.fetch_nwrfc(NWRFC_ID)
        client, session2 = _client(rvc, lambda p, q: _resp(200, resid_fx))
        client.fetch_resid_cast(NWRFC_ID)
        client, session3 = _client(rvc, _mamba_handler(mamba_fx))
        client.fetch_mamba(BASIN_KEY)
        for sess, host, token in ((session, VERIF_HOST, VERIF_TOKEN),
                                  (session2, RESID_HOST, RESID_TOKEN),
                                  (session3, ENS_HOST, ENS_TOKEN)):
            for url, _, headers, _ in _calls(sess):
                assert host in url
                assert headers.get("Authorization") == f"Bearer {token}"


# ---------------------------------------------------------------------------
# failure behaviour common to every fetch (section 4b last bullet, section 7)
# ---------------------------------------------------------------------------

class TestFirstRequestFailures:
    @pytest.mark.parametrize("method, arg", FETCHES, ids=FETCH_IDS)
    def test_404_on_first_request_returns_empty_list(self, rvc, full_env, method, arg):
        client, session = _client(rvc, lambda p, q: _resp(404, {"detail": "Not found."}))
        assert getattr(client, method)(arg) == []
        assert session.get.call_count == 1

    @pytest.mark.parametrize("kind", FIRST_REQUEST_FAILURES)
    @pytest.mark.parametrize("method, arg", FETCHES, ids=FETCH_IDS)
    def test_first_request_failure_raises_source_unavailable(self, rvc, full_env, method, arg, kind):
        client, session = _client(rvc, _first_request_failure(kind))
        with pytest.raises(rvc.SourceUnavailable):
            getattr(client, method)(arg)
        assert session.get.call_count == 1          # no follow-up after a failed first request

    @pytest.mark.parametrize("method, arg", FETCHES, ids=FETCH_IDS)
    def test_malformed_first_body_never_escapes_as_another_exception(self, rvc, full_env, method, arg):
        # SPEC QUESTION: section 8 lists "malformed bodies" but 4b gives no
        # outcome. Accepted here: SourceUnavailable or []; never a raw ValueError.
        bad = _resp(200, None)
        bad.json.side_effect = ValueError("Expecting value: line 1 column 1 (char 0)")
        client, _ = _client(rvc, lambda p, q: bad)
        try:
            out = getattr(client, method)(arg)
        except rvc.SourceUnavailable:
            return
        assert out == []


class TestUnconfigured:
    @pytest.mark.parametrize("method, arg, unset", [
        ("fetch_nwrfc", NWRFC_ID, ("VERIFICATION_API_URL",)),
        ("fetch_resid_cast", NWRFC_ID, ("RESID_CAST_API_URL",)),
        ("fetch_mamba", BASIN_KEY, ("ENSEMBLE_CAST_API_URL", "PRECIP_CAST_API_URL",
                                    "RESID_CAST_API_URL")),
    ], ids=FETCH_IDS)
    def test_unconfigured_base_url_raises_source_unavailable(self, rvc, full_env, monkeypatch,
                                                             method, arg, unset):
        for var in unset:
            monkeypatch.delenv(var, raising=False)
        client, session = _client(rvc, lambda p, q: _resp(200, []))
        with pytest.raises(rvc.SourceUnavailable):
            getattr(client, method)(arg)
        assert session.get.call_count == 0

    def test_unconfigured_resid_cast_does_not_break_nwrfc(self, rvc, full_env, monkeypatch, nwrfc_fx):
        monkeypatch.delenv("RESID_CAST_API_URL")
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx))
        assert len(client.fetch_nwrfc(NWRFC_ID)) > 0


# ---------------------------------------------------------------------------
# section 6: no URL or token in the exception or in any log record
# ---------------------------------------------------------------------------

def _all_text(exc):
    """Message, repr and args of the SourceUnavailable itself. A chained
    __cause__ is not inspected here; it is caught through the log check when a
    record is emitted with exc_info."""
    parts = [str(exc), repr(exc)] + [str(a) for a in exc.args]
    return " ".join(parts)


def _log_text(caplog):
    fmt = logging.Formatter("%(levelname)s %(name)s %(message)s")
    return "\n".join(fmt.format(r) for r in caplog.records)     # includes exc_info text


def _assert_no_secret(text):
    for host in ALL_HOSTS:
        assert host not in text, f"host {host} leaked"
    for token in ALL_TOKENS:
        assert token not in text, "token leaked"


class TestNoSecretsLeak:
    @pytest.mark.parametrize("kind", FIRST_REQUEST_FAILURES)
    @pytest.mark.parametrize("method, arg", FETCHES, ids=FETCH_IDS)
    def test_first_request_failure_message_and_logs_hide_url_and_token(
            self, rvc, full_env, caplog, method, arg, kind):
        caplog.set_level(logging.DEBUG)
        client, _ = _client(rvc, _first_request_failure(kind))
        with pytest.raises(rvc.SourceUnavailable) as excinfo:
            getattr(client, method)(arg)
        assert str(excinfo.value).strip(), "the message should still say something"
        _assert_no_secret(_all_text(excinfo.value))
        _assert_no_secret(_log_text(caplog))

    def test_all_follow_ups_failing_message_and_logs_hide_url_and_token(
            self, rvc, full_env, caplog, nwrfc_fx):
        caplog.set_level(logging.DEBUG)
        overrides = {d: requests.exceptions.ConnectionError(
            f"HTTPConnectionPool(host='{VERIF_HOST}', port=8003): Max retries exceeded with "
            f"url: /api/v1/daily/stations/{NWRFC_ID}/timeseries/") for d in _run_date_keys(nwrfc_fx)}
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx, overrides))
        with pytest.raises(rvc.SourceUnavailable) as excinfo:
            client.fetch_nwrfc(NWRFC_ID)
        _assert_no_secret(_all_text(excinfo.value))
        _assert_no_secret(_log_text(caplog))

    def test_skipped_follow_up_logs_hide_url_and_token(self, rvc, full_env, caplog, mamba_fx):
        caplog.set_level(logging.DEBUG)
        err = requests.exceptions.ConnectionError(
            f"HTTPConnectionPool(host='{ENS_HOST}', port=8002): Max retries exceeded")
        client, _ = _client(rvc, _mamba_handler(mamba_fx, {"2026-12-20": err}))
        client.fetch_mamba(BASIN_KEY)
        _assert_no_secret(_log_text(caplog))

    @pytest.mark.parametrize("method, arg", FETCHES, ids=FETCH_IDS)
    def test_unconfigured_message_and_logs_hide_token(self, rvc, full_env, monkeypatch, caplog,
                                                      method, arg):
        caplog.set_level(logging.DEBUG)
        for var in ("VERIFICATION_API_URL", "RESID_CAST_API_URL", "ENSEMBLE_CAST_API_URL"):
            monkeypatch.delenv(var)
        client, _ = _client(rvc, lambda p, q: _resp(200, []))
        with pytest.raises(rvc.SourceUnavailable) as excinfo:
            getattr(client, method)(arg)
        _assert_no_secret(_all_text(excinfo.value))
        _assert_no_secret(_log_text(caplog))

    def test_happy_path_logs_hide_url_and_token(self, rvc, full_env, caplog,
                                                nwrfc_fx, resid_fx, mamba_fx):
        caplog.set_level(logging.DEBUG)
        client, _ = _client(rvc, _nwrfc_handler(nwrfc_fx))
        client.fetch_nwrfc(NWRFC_ID)
        client, _ = _client(rvc, lambda p, q: _resp(200, resid_fx))
        client.fetch_resid_cast(NWRFC_ID)
        client, _ = _client(rvc, _mamba_handler(mamba_fx))
        client.fetch_mamba(BASIN_KEY)
        _assert_no_secret(_log_text(caplog))


# ---------------------------------------------------------------------------
# nwrfc_id_for_site: inverse lookup in the real crosswalk
# ---------------------------------------------------------------------------

class TestNwrfcIdForSite:
    def test_unique_usgs_id_maps_back_to_its_nwrfc_id(self, rvc):
        # data/nwrfc_usgs_crosswalk.json: "CGMW1": "12027500", and no other key has it
        assert rvc.RecentVerificationClient().nwrfc_id_for_site("12027500") == "CGMW1"

    def test_usgs_12340500_maps_to_abom8(self, rvc):
        # SPEC QUESTION: the crosswalk is not one-to-one. "12340500" is the value
        # of both ABOM8 and BELM8 (and 38 USGS ids repeat like this). The plan
        # does not say which NWRFC id the inverse returns. Read as: the first in
        # file order, which for 12340500 is ABOM8.
        assert rvc.RecentVerificationClient().nwrfc_id_for_site("12340500") == "ABOM8"

    def test_unknown_site_returns_none(self, rvc):
        client = rvc.RecentVerificationClient()
        assert client.nwrfc_id_for_site("99999999") is None
        assert client.nwrfc_id_for_site("") is None

    def test_lookup_works_with_nothing_configured_and_makes_no_request(self, rvc):
        client, session = _client(rvc, lambda p, q: _resp(200, []))
        assert client.nwrfc_id_for_site("12027500") == "CGMW1"
        assert session.get.call_count == 0

    def test_inverse_round_trips_every_unambiguous_crosswalk_entry(self, rvc):
        with open(CROSSWALK) as f:
            crosswalk = json.load(f)
        counts = {}
        for usgs_id in crosswalk.values():
            counts[usgs_id] = counts.get(usgs_id, 0) + 1
        unambiguous = {n: u for n, u in crosswalk.items() if counts[u] == 1}
        assert len(unambiguous) > 1000                     # guards against a vacuous loop
        client = rvc.RecentVerificationClient()
        wrong = [(u, n) for n, u in unambiguous.items() if client.nwrfc_id_for_site(u) != n]
        assert wrong == []

    def test_ambiguous_usgs_id_returns_one_of_its_nwrfc_ids(self, rvc):
        with open(CROSSWALK) as f:
            crosswalk = json.load(f)
        client = rvc.RecentVerificationClient()
        for usgs_id in ("12340500", "12395500", "12488500"):
            candidates = {n for n, u in crosswalk.items() if u == usgs_id}
            assert len(candidates) > 1
            assert client.nwrfc_id_for_site(usgs_id) in candidates
