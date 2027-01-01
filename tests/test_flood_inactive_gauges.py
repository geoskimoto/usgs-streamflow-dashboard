"""Flooding gauges are shown even when marked Inactive, V1-V6 of the follow-up in
docs/superpowers/plans/2027-01-01-flood-map-mode.md. Written before the implementation,
by an agent that does not implement it.

The map callback is run through test_flood_app's `_map`, which fills any input not given
here from the layout's initial value. No network.

Tests marked GUARD state what must not change, so they pass before the feature exists too.
"""
import itertools
from unittest.mock import patch

import pytest

from tests.flood_helpers import CLASSES, status_of
from tests.test_flood_app import _map, _shown, app_module
from tests.test_layout_ids import _find, _get_layout
from usgs_dashboard.utils import flood_status
from usgs_dashboard.utils.config import TARGET_STATES

FLOODING = ("minor", "moderate", "major")
CALM = ("no_level", "no_data", "none", "action")
VIEWS = ("forecast", "now")
STATION_STATUSES = ("all", "active", "inactive")


def _gauge(site_id, station_status="Inactive", **fields):
    row = dict(site_id=site_id, station_name=f"Gauge {site_id}", state="WA", latitude=45.0,
               longitude=-120.0, station_status=station_status, drainage_area=100.0,
               basin="B", huc_code="17", years_of_record=10)
    return {**row, **fields}


def _sites_shown(gauges, status, view="forecast", station_status="active", mode="flood", **inputs):
    return _shown(_map(**{"gauges-store.data": gauges, "flood-status-store.data": status,
                          "map-color-mode.value": mode, "flood-view.value": view,
                          "station-status-filter.value": station_status, **inputs}))


def _without_exception(station_status):
    """What the filter leaves of one Active ('on') and one Inactive ('off') gauge."""
    return {"all": {"on", "off"}, "active": {"on"}, "inactive": {"off"}}[station_status]


PAIR = [_gauge("on", "Active"), _gauge("off", "Inactive")]


# ----------------------------------------------------------- is_flooding (V1, V3, V5)
@pytest.mark.parametrize("now,forecast", list(itertools.product(CLASSES, CLASSES)))
def test_is_flooding_is_true_when_either_view_floods(now, forecast):
    """Every pair of classes, so no property test is needed."""
    expected = now in FLOODING or forecast in FLOODING
    assert flood_status.is_flooding(status_of({"a": (now, forecast)}), "a") is expected


def test_is_flooding_reads_only_the_gauge_asked_for():
    status = status_of({"a": "major", "b": "none"})
    assert flood_status.is_flooding(status, "b") is False
    assert flood_status.is_flooding(status, "unknown") is False


def test_is_flooding_still_holds_for_late_data():
    # V5 names only None, waiting and expired; `late` data is still drawn (A1, A2).
    assert flood_status.is_flooding(status_of({"a": "major"}, "late"), "a") is True


@pytest.mark.parametrize("status", [None, {}, status_of({}, "waiting", None),
                                    status_of({"a": "no_data"}, "expired")],
                         ids=["none", "empty", "waiting", "expired"])
def test_v5_is_flooding_is_false_without_flood_data(status):
    assert flood_status.is_flooding(status, "a") is False


@pytest.mark.parametrize("state", ["waiting", "expired"])
def test_v5_is_flooding_goes_by_the_state_not_the_leftover_classes(state):
    # AMBIGUITY: build_flood_status already blanks the classes in these states (A2).
    # V5 is read literally: nothing gets an exception, even if old classes are still there.
    assert flood_status.is_flooding(status_of({"a": "major"}, state), "a") is False


# ------------------------------------------------------------------------ V1
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("flooding_in", VIEWS)
@pytest.mark.parametrize("cls", FLOODING)
def test_v1_flooding_gauge_passes_every_station_status_setting(cls, flooding_in, view, station_status):
    classes = (cls, "none") if flooding_in == "now" else ("none", cls)
    status = status_of({"on": classes, "off": classes})
    assert _sites_shown(PAIR, status, view, station_status) == {"on", "off"}


@pytest.mark.parametrize("station_status", ["active", "inactive"])
def test_v1_gauge_of_unknown_station_status_also_passes(station_status):
    gauges = [_gauge("u", "Unknown"), _gauge("v", None)]
    status = status_of({"u": "major", "v": "major"})
    assert _sites_shown(gauges, status, station_status=station_status) == {"u", "v"}


def test_v1_passing_gauge_is_drawn_in_its_flood_class():
    fig = _map(**{"gauges-store.data": PAIR, "flood-status-store.data": status_of({"off": "major"}),
                  "station-status-filter.value": "active"})["gauge-map.figure"]
    drawn = [t for t in fig.data if t.customdata is not None
             and "off" in {row[0] for row in t.customdata}]
    assert len(drawn) == 1
    assert "major" in drawn[0].name.lower()


def test_v1_gauge_flooding_now_stays_with_the_hide_box_on():
    # no_data in the view shown, so U2 keeps it too.
    shown = _sites_shown(PAIR, status_of({"off": ("major", "no_data")}),
                         **{"flood-hide-no-level.value": ["hide"]})
    assert shown == {"off"}


# ------------------------------------------------------------------------ V2
FILTERS = {
    "search": ({"search-input.value": "kettle"}, {"station_name": "Kettle River"}),
    "state": ({"state-filter.value": ["OR"]}, {"state": "OR"}),
    "drainage_area": ({"drainage-area-filter.value": [500, 1000]}, {"drainage_area": 750.0}),
    "basin": ({"basin-filter.value": ["Other"]}, {"basin": "Other"}),
    "huc": ({"huc-filter.value": ["18"]}, {"huc_code": "18"}),
}
ID_FILTERS = {
    "nwrfc_forecast": ("forecast-filter.value", "get_forecast_station_ids"),
    "resid_cast": ("resid-cast-filter.value", "get_resid_cast_perstation_ids"),
    "product_a": ("product-a-filter.value", "get_product_a_station_ids"),
    # Not named in V2, but "it passes only that filter" covers it.
    "realtime": ("realtime-filter.value", "get_sites_with_realtime_data"),
}
BOTH_FLOOD = status_of({"match": "major", "other": "major"})


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("name", FILTERS)
def test_v2_other_filters_still_apply_to_a_flooding_gauge(name, station_status, view):
    inputs, matching = FILTERS[name]
    gauges = [_gauge("match", **matching), _gauge("other")]
    assert _sites_shown(gauges, BOTH_FLOOD, view, station_status, **inputs) == {"match"}


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("name", ID_FILTERS)
def test_v2_forecast_and_realtime_filters_still_apply(name, station_status, view):
    control, source = ID_FILTERS[name]
    with patch.object(app_module.data_manager, source, return_value={"match"}):
        shown = _sites_shown([_gauge("match"), _gauge("other")], BOTH_FLOOD, view,
                             station_status, **{control: True})
    assert shown == {"match"}


@pytest.mark.parametrize("name", ID_FILTERS)
def test_v2_a_filter_with_no_stations_shows_nothing(name):
    """GUARD: these filters leave a table without columns or rows; that must not fail."""
    control, source = ID_FILTERS[name]
    with patch.object(app_module.data_manager, source, return_value=set()):
        assert _sites_shown([_gauge("match")], BOTH_FLOOD, **{control: True}) == set()


# ------------------------------------------------------------------------ V3
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("cls", CALM)
def test_v3_gauge_that_is_not_flooding_gets_no_exception(cls, view, station_status):
    """GUARD."""
    status = status_of({"on": cls, "off": cls})
    assert _sites_shown(PAIR, status, view, station_status) == _without_exception(station_status)


def test_v3_only_the_flooding_gauge_gets_the_exception():
    gauges = [_gauge(c) for c in CLASSES] + [_gauge("unmapped")]
    assert _sites_shown(gauges, status_of({c: c for c in CLASSES})) == set(FLOODING)


# ------------------------------------------------------------------------ V4
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("view", VIEWS)
def test_v4_percentile_mode_has_no_exception(view, station_status):
    """GUARD: flood data is loaded, but the map is colored by percentile."""
    status = status_of({"on": "major", "off": "major"})
    shown = _sites_shown(PAIR, status, view, station_status, mode="percentile")
    assert shown == _without_exception(station_status)


# ------------------------------------------------------------------------ V5
@pytest.mark.parametrize("station_status", STATION_STATUSES)
@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("status", [None, status_of({}, "waiting", None),
                                    status_of({"on": "no_data", "off": "no_data"}, "expired")],
                         ids=["none", "waiting", "expired"])
def test_v5_without_flood_data_the_filter_works_as_before(status, view, station_status):
    """GUARD."""
    assert _sites_shown(PAIR, status, view, station_status) == _without_exception(station_status)


# ------------------------------------------------------------------------ V6
CALIFORNIA = [_gauge("ca", state="CA"), _gauge("calm", state="CA")]
CA_STATUS = status_of({"ca": ("none", "major"), "calm": "none"})


def _opening_map(mode):
    """The map with every filter as the page opens: none is given, so the layout's are used."""
    return _shown(_map(**{"gauges-store.data": CALIFORNIA, "flood-status-store.data": CA_STATUS,
                          "map-color-mode.value": mode}))


def test_v6_state_filter_starts_with_every_target_state():
    assert set(_find(_get_layout(), "state-filter").value) == set(TARGET_STATES)


def test_v6_flooding_inactive_california_gauge_shows_on_the_opening_flood_map():
    assert _opening_map("flood") == {"ca"}


def test_v6_inactive_california_gauges_stay_off_the_percentile_map():
    """GUARD."""
    assert _opening_map("percentile") == set()
