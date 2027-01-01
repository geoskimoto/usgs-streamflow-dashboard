"""usgs_dashboard/data/nwps_client.fetch_gauges
(docs/superpowers/plans/2027-01-01-flood-map-mode.md, "Interfaces" and "Decisions").

No network: requests' transport is replaced, so the tests hold whether the client uses
requests.get or a Session, and the real URL encoding is checked.

# AMBIGUITY: the plan does not show the reply's envelope. NOAA's list call answers
# {"gauges": [...]}, which is what these tests serve.
"""
import json
from urllib.parse import parse_qsl, urlsplit

import pytest
import requests

from tests.flood_helpers import noaa_gauge

GAUGES = [noaa_gauge("CRNW1"), noaa_gauge("FABO3")]


@pytest.fixture
def client():
    from usgs_dashboard.data import nwps_client
    return nwps_client


@pytest.fixture
def noaa(monkeypatch):
    """Serve a canned reply; records (url, timeout) of every request."""
    class Fake:
        status, body, error, calls = 200, json.dumps({"gauges": GAUGES}), None, []

    fake = Fake()
    fake.calls = []

    def send(self, request, **kwargs):
        fake.calls.append((request.url, kwargs.get("timeout")))
        if fake.error:
            raise fake.error
        response = requests.Response()
        response.status_code = fake.status
        response._content = fake.body.encode()
        response.url, response.request = request.url, request
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return fake


def test_returns_the_gauge_list(client, noaa):
    assert client.fetch_gauges() == GAUGES
    assert len(noaa.calls) == 1


def test_requests_the_planned_endpoint_and_bounding_box(client, noaa):
    client.fetch_gauges()
    url = urlsplit(noaa.calls[0][0])
    assert (url.scheme, url.netloc, url.path.rstrip("/")) == (
        "https", "api.water.noaa.gov", "/nwps/v1/gauges")
    query = {k.lower(): v for k, v in parse_qsl(url.query)}
    box = {edge: float(next(v for k, v in query.items() if k.endswith(edge)))
           for edge in ("xmin", "ymin", "xmax", "ymax")}
    assert box == {"xmin": -125, "ymin": 31, "xmax": -105, "ymax": 52}


def test_timeout_defaults_to_60_and_is_passed_on(client, noaa):
    client.fetch_gauges()
    client.fetch_gauges(timeout=7)
    assert [t for _, t in noaa.calls] == [60, 7]


@pytest.mark.parametrize("status", [400, 404, 429, 500, 503])
def test_http_error_raises_even_with_a_valid_body(client, noaa, status):
    noaa.status = status
    with pytest.raises(Exception):
        client.fetch_gauges()
    assert noaa.calls


@pytest.mark.parametrize("error", [requests.ConnectionError("down"), requests.Timeout("slow")])
def test_connection_failure_raises(client, noaa, error):
    noaa.error = error
    with pytest.raises(requests.RequestException):
        client.fetch_gauges()


@pytest.mark.parametrize("body", ["<html>Service unavailable</html>", "", '{"gauges": ['])
def test_non_json_body_raises(client, noaa, body):
    noaa.body = body
    with pytest.raises(Exception):
        client.fetch_gauges()
    assert noaa.calls


@pytest.mark.parametrize("body", ['{"gauges": []}', '{"gauges": null}', "{}"])
def test_empty_gauge_list_raises(client, noaa, body):
    noaa.body = body
    with pytest.raises(Exception):
        client.fetch_gauges()
    assert noaa.calls
