"""nwps_client.fetch_levels: NOAA's gauge detail and rating curve in one call
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md, "Interfaces" and L5).

No network: requests' transport is replaced, as in test_nwps_client.py. Replies are chosen by
URL, because the two requests run at the same time and arrive in either order.
"""
import json
import threading
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

DETAIL = {"lid": "CRNW1", "usgsId": "12149000", "flood": {
    "stageUnits": "ft", "flowUnits": "cfs",
    "categories": {"action": {"stage": 15, "flow": -9999}, "minor": {"stage": 16.5, "flow": 30000}},
    "impacts": [{"stage": 18, "statement": "Roads flood."}]}}
ROWS = [{"stage": 3.45, "flow": 0}, {"stage": 20, "flow": 50000}]
RATING = {"stageUnits": "ft", "flowUnits": "cfs", "data": ROWS}


@pytest.fixture
def client():
    from usgs_dashboard.data import nwps_client
    return nwps_client


class Reply:
    def __init__(self, body, status=200, error=None):
        self.body = body if isinstance(body, str) else json.dumps(body)
        self.status, self.error = status, error


@pytest.fixture
def noaa(monkeypatch):
    class Fake:
        detail, rating = Reply(DETAIL), Reply(RATING)
        before_reply = staticmethod(lambda: None)

        def __init__(self):
            self.calls = []                                   # (kind, url, timeout)

        def call(self, kind):
            found = [c for c in self.calls if c[0] == kind]
            assert len(found) == 1, self.calls
            return found[0]

    fake = Fake()

    def send(self, request, **kwargs):
        kind = "rating" if "/ratings" in urlsplit(request.url).path else "detail"
        fake.calls.append((kind, request.url, kwargs.get("timeout")))
        fake.before_reply()
        reply = getattr(fake, kind)
        if reply.error:
            raise reply.error
        response = requests.Response()
        response.status_code = reply.status
        response._content = reply.body.encode()
        response.url, response.request = request.url, request
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return fake


def test_returns_the_detail_and_the_curves_rows(client, noaa):
    assert client.fetch_levels("CRNW1") == {"detail": DETAIL, "rating": ROWS}
    assert sorted(kind for kind, _, _ in noaa.calls) == ["detail", "rating"]


def test_requests_the_planned_urls(client, noaa):
    client.fetch_levels("CRNW1")
    base = "https://api.water.noaa.gov/nwps/v1/gauges/CRNW1"
    assert noaa.call("detail")[1].rstrip("/") == base
    url = urlsplit(noaa.call("rating")[1])
    assert f"{url.scheme}://{url.netloc}{url.path}".rstrip("/") == base + "/ratings"
    query = dict(parse_qsl(url.query))
    assert query["limit"] == "100000"          # NOAA's default page would cut the curve short
    assert query["sort"] == "ASC"


@pytest.mark.parametrize("kwargs,expected", [({}, 6), ({"timeout": 2}, 2)])
def test_timeout_applies_to_both_requests(client, noaa, kwargs, expected):
    client.fetch_levels("CRNW1", **kwargs)
    assert [t for _, _, t in noaa.calls] == [expected, expected]


def test_both_requests_run_at_the_same_time(client, noaa):
    barrier = threading.Barrier(2)
    noaa.before_reply = lambda: barrier.wait(5)     # breaks unless both are in flight together
    assert client.fetch_levels("CRNW1")["rating"] == ROWS


# ------------------------------------------------------------------ detail failures
@pytest.mark.parametrize("status", [404, 429, 500, 503])
def test_detail_http_error_raises(client, noaa, status):
    noaa.detail = Reply(DETAIL, status)
    with pytest.raises(Exception):
        client.fetch_levels("CRNW1")
    assert noaa.calls


@pytest.mark.parametrize("body", ["<html>Sorry</html>", "", '{"lid": ', "[]", "null"])
def test_detail_that_is_not_a_json_object_raises(client, noaa, body):
    noaa.detail = Reply(body)
    with pytest.raises(Exception):
        client.fetch_levels("CRNW1")
    assert noaa.calls


@pytest.mark.parametrize("kind", ["detail", "rating"])
@pytest.mark.parametrize("error", [requests.ConnectionError("down"), requests.Timeout("slow")])
def test_connection_failure_of_either_request_raises(client, noaa, kind, error):
    setattr(noaa, kind, Reply("", error=error))
    with pytest.raises(requests.RequestException):
        client.fetch_levels("CRNW1")


# ------------------------------------------------------------------ rating: none or failed
@pytest.mark.parametrize("data", [None, []])
def test_an_empty_table_is_no_curve(client, noaa, data):
    noaa.rating = Reply({"stageUnits": "", "flowUnits": "", "data": data})
    assert client.fetch_levels("CRNW1") == {"detail": DETAIL, "rating": []}


@pytest.mark.parametrize("body", ["Not found", '{"code": 5, "message": "not found"}'])
def test_a_404_is_no_curve(client, noaa, body):
    noaa.rating = Reply(body, 404)
    assert client.fetch_levels("CRNW1") == {"detail": DETAIL, "rating": []}


@pytest.mark.parametrize("status", [400, 403, 429, 500, 502, 503])
def test_any_other_rating_error_raises(client, noaa, status):
    noaa.rating = Reply(RATING, status)
    with pytest.raises(Exception):
        client.fetch_levels("CRNW1")
    assert noaa.calls


@pytest.mark.parametrize("body", ["<html>Sorry</html>", "", '{"data": ['])
def test_a_rating_that_is_not_json_raises(client, noaa, body):
    noaa.rating = Reply(body)
    with pytest.raises(Exception):
        client.fetch_levels("CRNW1")
    assert noaa.calls


@pytest.mark.parametrize("units", [("m", "cfs"), ("ft", "kcfs"), ("ft", "cms")])
def test_l5_a_curve_in_other_units_is_never_used(client, noaa, units):
    # READING: fetch_levels returns rows without their units, so the check has to be here.
    # "Treated as missing values": either no rows, or rows that stage_to_flow ignores.
    from usgs_dashboard.utils.flood_levels import stage_to_flow
    noaa.rating = Reply({"stageUnits": units[0], "flowUnits": units[1], "data": ROWS})
    assert stage_to_flow(20, client.fetch_levels("CRNW1")["rating"]) is None
