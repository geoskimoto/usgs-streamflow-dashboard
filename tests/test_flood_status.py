"""usgs_dashboard/utils/flood_status.py: matching (M1-M3), classes (C1-C5), age (A1-A3)
and the note (U5), written from docs/superpowers/plans/2027-01-01-flood-map-mode.md.

C5 is the safety property: only NOAA's `no_flooding` and `low_threshold` may give 'none'.
Property tests are derandomized, so every run is reproducible.
`# AMBIGUITY:` marks a reading the plan does not settle.
"""
import itertools
import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.flood_helpers import (CLASSES, FETCHED, hours, noaa_detail, noaa_gauge, status_of)

PROPS = settings(max_examples=150, deadline=None, derandomize=True)
REAL = {"no_flooding": "none", "low_threshold": "none", "action": "action",
        "minor": "minor", "moderate": "moderate", "major": "major"}
NOT_CURRENT = ["obs_not_current", "fcst_not_current", "out_of_service"]
UNKNOWN = [None, "", " ", "unknown", "none", "no_level", "no_data", "normal", "ok", "error",
           "no flooding", "record", 0, 1, False, True, -9999, float("nan")]
EVERY_CATEGORY = list(REAL) + NOT_CURRENT + ["not_defined"] + UNKNOWN
LAT, LON = 47.67, -121.92
KM_LAT = 1 / 111.2                                # degrees of latitude per km


@pytest.fixture
def fs():
    from usgs_dashboard.utils import flood_status
    return flood_status


def _fs():
    from usgs_dashboard.utils import flood_status
    return flood_status


def test_constants_match_the_plan(fs):
    assert tuple(fs.FLOOD_CLASSES) == CLASSES
    assert tuple(fs.FLOODING) == ("minor", "moderate", "major")
    assert fs.MAX_MATCH_KM == 2.0


# ------------------------------------------------------------------ matching
def _match(fs, gauges, details, stations, crosswalk=None):
    return fs.match_gauges(gauges, {d["lid"]: d for d in details}, stations, crosswalk or {})


def _one(fs, usgs_id="", station="12149000", km=0.0, crosswalk=None):
    """A single NOAA gauge, km north of a single dashboard station."""
    gauge = noaa_gauge("CRNW1", lat=LAT + km * KM_LAT, lon=LON)
    detail = noaa_detail("CRNW1", usgs_id, lat=LAT + km * KM_LAT, lon=LON, minor=(54.0, -9999))
    return _match(fs, [gauge], [detail], {station: (LAT, LON)}, crosswalk)


class TestMatching:
    def test_m1_noaa_usgs_id_is_used(self, fs):
        assert _one(fs, "12149000") == {"12149000": {"lid": "CRNW1", "has_flood_level": True}}

    def test_m1_noaa_id_wins_over_the_crosswalk_id(self, fs):
        out = _match(fs, [noaa_gauge("CRNW1")], [noaa_detail("CRNW1", "1")],
                     {"1": (LAT, LON), "2": (LAT, LON)}, {"CRNW1": "2"})
        assert set(out) == {"1"}

    @pytest.mark.parametrize("usgs_id", ["", None, "99999999"])
    def test_m1_crosswalk_used_when_noaa_id_is_missing_or_not_a_station(self, fs, usgs_id):
        assert set(_one(fs, usgs_id, crosswalk={"CRNW1": "12149000"})) == {"12149000"}

    def test_m1_crosswalk_used_when_noaa_id_is_too_far(self, fs):
        out = _match(fs, [noaa_gauge("CRNW1")], [noaa_detail("CRNW1", "1")],
                     {"1": (LAT + 1, LON), "2": (LAT, LON)}, {"CRNW1": "2"})
        assert set(out) == {"2"}

    @pytest.mark.parametrize("km,matched", [(0.0, True), (1.62, True), (1.95, True),
                                            (2.05, False), (2.3, False), (70, False)])
    @pytest.mark.parametrize("source", ["noaa", "crosswalk"])
    def test_m1_two_km_limit_applies_to_both_id_sources(self, fs, km, matched, source):
        out = (_one(fs, "12149000", km=km) if source == "noaa"
               else _one(fs, "", km=km, crosswalk={"CRNW1": "12149000"}))
        assert bool(out) is matched

    def test_m1_distance_accounts_for_longitude_shrinking_with_latitude(self, fs):
        # 0.025 degrees of longitude is 1.87 km at 47.67 N, but 2.78 km at the equator.
        out = _match(fs, [noaa_gauge("CRNW1", lon=LON + 0.025)],
                     [noaa_detail("CRNW1", "1", lon=LON + 0.025)], {"1": (LAT, LON)})
        assert set(out) == {"1"}

    def test_m1_no_id_at_all_is_left_out(self, fs):
        assert _one(fs, "") == {}

    def test_m1_gauge_without_a_detail_reply_can_still_match_by_crosswalk(self, fs):
        out = _match(fs, [noaa_gauge("CRNW1")], [], {"1": (LAT, LON)}, {"CRNW1": "1"})
        assert out["1"]["lid"] == "CRNW1"

    @pytest.mark.parametrize("bad", [None, float("nan")])
    @pytest.mark.parametrize("where", ["noaa", "station"])
    def test_m1_missing_coordinates_never_pass_the_distance_test(self, fs, bad, where):
        # NaN > 2 is False, so a careless check would accept these.
        noaa_lat, station_lat = (bad, LAT) if where == "noaa" else (LAT, bad)
        out = _match(fs, [noaa_gauge("CRNW1", lat=noaa_lat)],
                     [noaa_detail("CRNW1", "1", lat=noaa_lat)], {"1": (station_lat, LON)},
                     {"CRNW1": "1"})
        assert out == {}

    def test_empty_inputs(self, fs):
        assert fs.match_gauges([], {}, {}, {}) == {}

    @pytest.mark.parametrize("usgs_id,winner", [("12149000", "CRNW1"), ("12396500", "BCAW1"),
                                                ("14151000", "FABO3"), ("12358500", "WGCM8")])
    def test_m2_crosswalk_gauge_wins_over_a_closer_one_with_a_level(self, fs, usgs_id, winner):
        gauges = [noaa_gauge("AAAA1"), noaa_gauge(winner, lat=LAT + KM_LAT)]
        details = [noaa_detail("AAAA1", usgs_id, minor=(10.0, 100.0)),
                   noaa_detail(winner, usgs_id, lat=LAT + KM_LAT)]
        out = _match(fs, gauges, details, {usgs_id: (LAT, LON)}, {winner: usgs_id})
        assert out == {usgs_id: {"lid": winner, "has_flood_level": False}}

    def test_m2_crosswalk_gauge_beyond_2_km_does_not_win(self, fs):
        gauges = [noaa_gauge("AAAA1"), noaa_gauge("FARR1", lat=LAT + 1)]
        details = [noaa_detail("AAAA1", "1"), noaa_detail("FARR1", "1", lat=LAT + 1)]
        out = _match(fs, gauges, details, {"1": (LAT, LON)}, {"FARR1": "1"})
        assert out["1"]["lid"] == "AAAA1"

    # (lid, km from the station, has a level)
    @pytest.mark.parametrize("gauges,winner", [
        ([("AAAA1", 0.1, False), ("ZZZZ1", 1.5, True)], "ZZZZ1"),    # flood level first
        ([("AAAA1", 1.5, True), ("ZZZZ1", 0.1, True)], "ZZZZ1"),     # then nearest
        ([("AAAA1", 1.5, False), ("ZZZZ1", 0.1, False)], "ZZZZ1"),
        ([("BBBB1", 0.5, True), ("AAAA1", 0.5, True)], "AAAA1"),     # then lowest lid
    ])
    def test_m2_tie_break_order_and_independence_of_input_order(self, fs, gauges, winner):
        for order in itertools.permutations(gauges):
            items = [noaa_gauge(l, lat=LAT + km * KM_LAT) for l, km, _ in order]
            details = [noaa_detail(l, "1", lat=LAT + km * KM_LAT,
                                   **({"minor": (9.0, -9999)} if level else {}))
                       for l, km, level in order]
            assert _match(fs, items, details, {"1": (LAT, LON)})["1"]["lid"] == winner

    @pytest.mark.parametrize("category", ["action", "minor", "moderate", "major"])
    @pytest.mark.parametrize("level", [(50.0, -9999), (-9999, 1200.0), (50.0, 1200.0)])
    def test_m3_any_real_stage_or_flow_counts(self, fs, category, level):
        out = _match(fs, [noaa_gauge("A")], [noaa_detail("A", "1", **{category: level})],
                     {"1": (LAT, LON)})
        assert out["1"]["has_flood_level"] is True

    def test_m3_a_stage_of_zero_is_real(self, fs):
        # AMBIGUITY: the plan names only -9999 as "none", so 0.0 ft is read as a real stage.
        out = _match(fs, [noaa_gauge("A")], [noaa_detail("A", "1", action=(0.0, -9999))],
                     {"1": (LAT, LON)})
        assert out["1"]["has_flood_level"] is True

    @pytest.mark.parametrize("flood", [
        noaa_detail("A")["flood"], {"categories": {}}, {"categories": None}, {}, None,
        {"categories": {"minor": {"stage": None, "flow": None}}}, {"categories": {"minor": None}},
        {"categories": {"minor": {"stage": -9999.0, "flow": -9999.0}}},
        {"categories": {"low": {"stage": 3.0, "flow": 10.0}}},
    ])
    def test_m3_no_real_level_is_false(self, fs, flood):
        detail = dict(noaa_detail("A", "1"), flood=flood)
        out = _match(fs, [noaa_gauge("A")], [detail], {"1": (LAT, LON)})
        assert out["1"]["has_flood_level"] is False

    @PROPS
    @given(st.lists(st.tuples(st.floats(-4, 4), st.floats(-4, 4), st.sampled_from(["", "1", "2"]),
                              st.sampled_from([None, "1", "2"]), st.booleans()), max_size=6))
    def test_every_match_is_within_2_km_and_order_does_not_matter(self, rows):
        fs = _fs()
        stations = {"1": (LAT, LON), "2": (LAT + KM_LAT, LON)}
        items, details, crosswalk, where = [], [], {}, {}
        for i, (north, east, usgs_id, cw, level) in enumerate(rows):
            lid = f"G{i:03d}1"
            lat = LAT + north * KM_LAT
            lon = LON + east * KM_LAT / math.cos(math.radians(LAT))
            where[lid] = (lat, lon)
            items.append(noaa_gauge(lid, lat=lat, lon=lon))
            details.append(noaa_detail(lid, usgs_id, lat=lat, lon=lon,
                                       **({"minor": (1.0, 1.0)} if level else {})))
            if cw:
                crosswalk[lid] = cw
        out = _match(fs, items, details, stations, crosswalk)
        assert out == _match(fs, items[::-1], details, stations, crosswalk)
        for sid, match in out.items():
            (a, b), (c, d) = where[match["lid"]], stations[sid]
            km = math.hypot((a - c) * 111.2, (b - d) * 111.2 * math.cos(math.radians(LAT)))
            assert km <= 2.0 * 1.01
            index = int(match["lid"][1:4])
            assert sid in (rows[index][2], rows[index][3])


def test_committed_gauge_map_has_the_plan_shape_and_known_matches():
    path = Path(__file__).resolve().parent.parent / "config" / "nwps_gauges.json"
    data = json.loads(path.read_text())
    for usgs_id, lid in {"12149000": "CRNW1", "12396500": "BCAW1",
                         "14151000": "FABO3", "12358500": "WGCM8"}.items():
        assert data[usgs_id]["lid"] == lid
    for entry in data.values():
        assert set(entry) == {"lid", "has_flood_level"}
        assert isinstance(entry["has_flood_level"], bool)


# ------------------------------------------------------------------- classes
class TestClassify:
    @pytest.mark.parametrize("other", EVERY_CATEGORY)
    @pytest.mark.parametrize("has_level", [True, False])
    @pytest.mark.parametrize("category,expected", REAL.items())
    def test_c1_c4_real_category_always_wins(self, fs, category, expected, other, has_level):
        assert fs.classify(category, other, has_level) == expected

    @pytest.mark.parametrize("other", EVERY_CATEGORY)
    @pytest.mark.parametrize("has_level", [True, False])
    def test_c2_not_defined_is_no_level(self, fs, other, has_level):
        assert fs.classify("not_defined", other, has_level) == "no_level"

    @pytest.mark.parametrize("own", NOT_CURRENT + UNKNOWN)
    def test_c3_gap_is_no_data_when_a_level_exists(self, fs, own):
        for other in EVERY_CATEGORY:
            if other != "not_defined":
                assert fs.classify(own, other, True) == "no_data", other

    @pytest.mark.parametrize("own", NOT_CURRENT + UNKNOWN)
    def test_c3_gap_is_no_level_when_other_view_is_not_defined(self, fs, own):
        assert fs.classify(own, "not_defined", True) == "no_level"

    @pytest.mark.parametrize("own", NOT_CURRENT + UNKNOWN)
    def test_c3_gap_is_no_level_without_a_flood_level(self, fs, own):
        for other in EVERY_CATEGORY:
            assert fs.classify(own, other, False) == "no_level", other

    def test_c5_only_two_categories_can_give_none_exhaustive(self, fs):
        for own, other, level in itertools.product(EVERY_CATEGORY, EVERY_CATEGORY, [True, False]):
            result = fs.classify(own, other, level)
            assert result in CLASSES
            assert (result == "none") == (own in ("no_flooding", "low_threshold")), (own, other)

    @PROPS
    @given(st.one_of(st.none(), st.integers(), st.floats(), st.text(max_size=20)),
           st.sampled_from(EVERY_CATEGORY), st.booleans())
    def test_c5_arbitrary_values_never_give_none(self, own, other, level):
        # AMBIGUITY: case and padding variants of the two names are left open.
        if isinstance(own, str) and own.strip().lower() in REAL:
            return
        assert _fs().classify(own, other, level) in ("no_data", "no_level")


# ------------------------------------------------------------- status and age
GAUGE_MAP = {"1": {"lid": "AAAA1", "has_flood_level": True},
             "2": {"lid": "BBBB1", "has_flood_level": False},
             "3": {"lid": "CCCC1", "has_flood_level": True}}
GAUGES = [noaa_gauge("AAAA1", "no_flooding", "moderate"),
          noaa_gauge("BBBB1", "no_flooding", "no_flooding"),
          noaa_gauge("CCCC1", "obs_not_current", "action"),
          noaa_gauge("UNMAP", "major", "major")]


def _sites(out, view):
    return {sid: v[view] for sid, v in out["sites"].items()}


class TestBuildFloodStatus:
    def test_each_view_takes_its_own_noaa_category(self, fs):
        out = fs.build_flood_status(GAUGES, GAUGE_MAP, FETCHED, FETCHED)
        assert set(out) == {"state", "fetched_at", "sites"}
        assert _sites(out, "now") == {"1": "none", "2": "none", "3": "no_data"}
        assert _sites(out, "forecast") == {"1": "moderate", "2": "none", "3": "action"}

    def test_fetch_time_is_an_iso_string_and_result_is_json_safe(self, fs):
        out = fs.build_flood_status(GAUGES, GAUGE_MAP, FETCHED, FETCHED + hours(0.5))
        assert datetime.fromisoformat(out["fetched_at"]) == FETCHED
        assert json.loads(json.dumps(out)) == out

    @pytest.mark.parametrize("age,state", [
        (timedelta(0), "fresh"), (timedelta(minutes=59), "fresh"), (hours(1), "fresh"),
        (hours(1) + timedelta(seconds=1), "late"), (hours(2), "late"), (hours(3), "late"),
        (hours(3) + timedelta(seconds=1), "expired"), (timedelta(days=30), "expired")])
    def test_a1_state_by_age(self, fs, age, state):
        assert fs.build_flood_status(GAUGES, GAUGE_MAP, FETCHED, FETCHED + age)["state"] == state

    def test_a1_waiting_with_no_fetch(self, fs):
        out = fs.build_flood_status(None, GAUGE_MAP, None, FETCHED)
        assert out["state"] == "waiting" and out["fetched_at"] is None

    def test_late_data_still_colors_the_map(self, fs):
        out = fs.build_flood_status(GAUGES, GAUGE_MAP, FETCHED, FETCHED + hours(2))
        assert _sites(out, "forecast")["1"] == "moderate"

    @pytest.mark.parametrize("gauges,fetched,now", [
        (None, None, FETCHED), (GAUGES, FETCHED, FETCHED + hours(4))], ids=["waiting", "expired"])
    def test_a2_waiting_and_expired_show_nothing_as_current(self, fs, gauges, fetched, now):
        out = fs.build_flood_status(gauges, GAUGE_MAP, fetched, now)
        for view in ("now", "forecast"):
            assert _sites(out, view) == {"1": "no_data", "2": "no_level", "3": "no_data"}

    @pytest.mark.parametrize("gauges", [[], [noaa_gauge("UNMAP")]])
    def test_a3_gauge_missing_from_the_reply(self, fs, gauges):
        out = fs.build_flood_status(gauges, GAUGE_MAP, FETCHED, FETCHED)
        for view in ("now", "forecast"):
            assert _sites(out, view) == {"1": "no_data", "2": "no_level", "3": "no_data"}

    @pytest.mark.parametrize("status", [None, {}, {"observed": None, "forecast": None},
                                        {"observed": {}, "forecast": {}},
                                        {"observed": {"floodCategory": None}}])
    def test_c5_incomplete_gauge_status_is_no_data(self, fs, status):
        gauge = dict(noaa_gauge("AAAA1"), status=status)
        out = fs.build_flood_status([gauge], GAUGE_MAP, FETCHED, FETCHED)
        assert out["sites"]["1"] == {"now": "no_data", "forecast": "no_data"}

    def test_c5_gauge_without_a_status_key_is_no_data(self, fs):
        gauge = noaa_gauge("AAAA1")
        del gauge["status"]
        out = fs.build_flood_status([gauge], GAUGE_MAP, FETCHED, FETCHED)
        assert out["sites"]["1"] == {"now": "no_data", "forecast": "no_data"}

    @PROPS
    @given(st.sampled_from(EVERY_CATEGORY), st.sampled_from(EVERY_CATEGORY), st.booleans(),
           st.integers(0, 6 * 3600), st.booleans())
    def test_c5_none_needs_unexpired_data_and_a_real_category(self, obs, fcst, level, age, present):
        out = _fs().build_flood_status(
            [noaa_gauge("AAAA1" if present else "OTHER", obs, fcst)],
            {"1": {"lid": "AAAA1", "has_flood_level": level}},
            FETCHED, FETCHED + timedelta(seconds=age))
        for view, category in (("now", obs), ("forecast", fcst)):
            safe = present and age <= 3 * 3600 and category in ("no_flooding", "low_threshold")
            assert (out["sites"]["1"][view] == "none") == safe


# ------------------------------------------------------------ lookup and count
class TestSiteClassAndCount:
    STATUS = status_of({"1": ("none", "major"), "2": ("minor", "action"),
                        "3": ("moderate", "minor"), "4": "no_data", "5": "no_level"})

    def test_site_class_reads_the_requested_view(self, fs):
        assert fs.site_class(self.STATUS, "1", "now") == "none"
        assert fs.site_class(self.STATUS, "1", "forecast") == "major"

    @pytest.mark.parametrize("view", ["now", "forecast"])
    def test_unknown_site_is_no_level(self, fs, view):
        assert fs.site_class(self.STATUS, "99", view) == "no_level"

    def test_count_is_minor_and_above_only(self, fs):
        assert fs.count_flooding(self.STATUS, "forecast") == 2
        assert fs.count_flooding(self.STATUS, "now") == 2
        assert fs.count_flooding(status_of({"1": "action", "2": "none"}), "now") == 0

    @pytest.mark.parametrize("ids,expected", [(["1"], 1), (["1", "2", "99"], 1),
                                              (["1", "3"], 2), ([], 0)])
    def test_count_is_limited_to_site_ids(self, fs, ids, expected):
        # An empty list means "no gauges", not "all gauges".
        assert fs.count_flooding(self.STATUS, "forecast", site_ids=ids) == expected


# ---------------------------------------------------------------------- note
def _busy_sites():
    """7 gauges forecast to flood, 4 flooding now."""
    sites = {f"f{i}": ("none", "minor") for i in range(7)}
    sites.update({f"n{i}": ("moderate", "action") for i in range(4)})
    return sites


def _says(text, number, word):
    gap = r"[^\d.,;|\u00b7\n]{0,45}"
    return re.search(rf"\b{number}\b{gap}{word}|{word}{gap}\b{number}\b", text, re.I)


class TestNote:
    def test_u5_fresh_note_gives_both_counts(self, fs):
        note = fs.status_note(status_of(_busy_sites()))
        assert _says(note, 7, "forecast"), note
        assert _says(note, 4, "now"), note

    def test_u5_counts_follow_site_ids(self, fs):
        note = fs.status_note(status_of(_busy_sites()), site_ids=["f0", "f1", "f2", "n0", "n1"])
        assert _says(note, 3, "forecast"), note
        assert _says(note, 2, "now"), note

    @pytest.mark.parametrize("fetched", [
        datetime(2027, 1, 1, 20, 7, tzinfo=timezone.utc),        # PST
        datetime(2026, 7, 1, 19, 7, tzinfo=timezone.utc)])       # PDT
    def test_u5_time_is_pacific_in_winter_and_summer(self, fs, fetched):
        assert "12:07" in fs.status_note(status_of(_busy_sites(), fetched_at=fetched))

    def test_u5_late_note_adds_a_warning(self, fs):
        fresh = fs.status_note(status_of(_busy_sites()))
        late = fs.status_note(status_of(_busy_sites(), state="late"))
        assert late != fresh
        assert "12:07" in late and _says(late, 7, "forecast") and _says(late, 4, "now")

    @pytest.mark.parametrize("state,fetched", [("waiting", None), ("expired", FETCHED)])
    def test_u5_no_data_note_never_reads_as_no_flooding(self, fs, state, fetched):
        note = fs.status_note(status_of({"1": "no_data", "2": "no_level"}, state, fetched))
        assert isinstance(note, str) and note.strip()
        assert not re.search(r"(?<![\d:])0(?![\d:])|\bno (gauges|flooding|floods)\b", note, re.I), note

    def test_u5_note_is_plain_text(self, fs):
        for state in ("fresh", "late", "expired", "waiting"):
            note = fs.status_note(status_of(_busy_sites(), state, None if state == "waiting" else FETCHED))
            assert isinstance(note, str) and "<" not in note
