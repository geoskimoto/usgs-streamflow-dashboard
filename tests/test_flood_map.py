"""ModernMapComponent.create_gauge_map in flood mode, P1-P6
(docs/superpowers/plans/2027-01-01-flood-map-mode.md).

P1 is checked against tests/fixtures/percentile_map_before_flood_mode.json: figures recorded
from commit 694af53, before any flood code, for the gauges stored in the same file.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.flood_helpers import CLASSES, SEVERITY, status_of
from usgs_dashboard.components import map_component as mc

BASELINE = json.loads((Path(__file__).resolve().parent / "fixtures"
                       / "percentile_map_before_flood_mode.json").read_text())


def _plain(obj):
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items() if k != "template"}
    if isinstance(obj, np.ndarray):
        return [_plain(v) for v in obj.tolist()]
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj.item() if isinstance(obj, np.generic) else obj


def _dump(fig):
    return {"data": [_plain(t.to_plotly_json()) for t in fig.data],
            "layout": _plain(fig.layout.to_plotly_json())}


def _gauges(ids, **columns):
    return pd.DataFrame([dict(site_id=s, station_name=f"Gauge {s}", state="WA",
                              latitude=45.0 + 0.1 * i, longitude=-123.0 + 0.1 * i,
                              station_status="Active", drainage_area=50.0 + 400.0 * i,
                              years_of_record=20, **{k: v[i] for k, v in columns.items()})
                         for i, s in enumerate(ids)])


def _flood(df, status, view="forecast", **kw):
    return mc.ModernMapComponent().create_gauge_map(
        df, color_mode="flood", flood_status=status, flood_view=view, **kw)


def _legend(fig):
    """Traces that make a legend entry, in drawing order."""
    return [t for t in fig.data if t.name and t.showlegend is not False]


def _rows(trace):
    return [list(r) for r in trace.customdata] if trace.customdata is not None else []


def _sizes(trace):
    size = trace.marker.size
    return [float(size)] if np.isscalar(size) else [float(s) for s in size]


def _class_of(trace, members):
    """The class whose gauges this trace draws. members: {class: [site ids]}."""
    ids = {r[0] for r in _rows(trace)}
    return next(c for c, m in members.items() if ids & set(m))


# One gauge per class, two for 'minor'; ids are deliberately not in severity order.
MEMBERS = {"major": ["a"], "none": ["b"], "no_level": ["c"], "minor": ["d", "h"],
           "no_data": ["e"], "action": ["f"], "moderate": ["g"]}
ALL_IDS = list("abcdefgh")
STATUS = status_of({sid: cls for cls, ids in MEMBERS.items() for sid in ids})


@pytest.fixture(scope="module")
def flood_fig():
    return _flood(_gauges(ALL_IDS), STATUS)


# ------------------------------------------------------------------------ P1
class TestPercentileModeUnchanged:
    @pytest.mark.parametrize("case", list(BASELINE["cases"]))
    @pytest.mark.parametrize("explicit", [False, True], ids=["defaults", "explicit_percentile"])
    def test_p1_figure_equals_the_recorded_one(self, case, explicit):
        spec = BASELINE["cases"][case]
        df = pd.DataFrame(BASELINE["gauges"])
        extra = {}
        if explicit:
            extra = dict(color_mode="percentile", flood_view="now",
                         flood_status=status_of({s: "major" for s in df["site_id"]}))
        fig = mc.ModernMapComponent().create_gauge_map(df, **spec["kwargs"], **extra)
        got = _dump(fig)
        assert [t.get("name") for t in got["data"]] == [t.get("name") for t in spec["data"]]
        assert got["data"] == spec["data"]
        assert got["layout"] == spec["layout"]

    def test_p1_pinned_names_colors_and_size_factors(self):
        df = pd.DataFrame(BASELINE["gauges"])
        bands = BASELINE["cases"]["bands_selected"]["kwargs"]["percentile_bands"]
        fig = mc.ModernMapComponent().create_gauge_map(df, percentile_bands=bands)
        expected = [("Much below normal (< 10th) (2)", "#D55E00", 1.20),
                    ("Below normal (10th–25th) (1)", "#E69F00", 1.10),
                    ("Normal (25th–75th) (2)", "#4C9A7B", 1.00),
                    ("Above normal (75th–90th) (2)", "#56B4E9", 1.10),
                    ("Much above normal (> 90th) (3)", "#0A4F9C", 1.25),
                    ("Active — No Percentile (2)", "#32CD32", 0.90),
                    ("No Flow Data (1)", "#808080", 0.90),
                    ("Inactive (1)", "#404040", 0.80)]
        for trace, (name, color, factor) in zip(fig.data, expected):
            assert (trace.name, trace.marker.color) == (name, color)
            base = [r[7] for r in _rows(trace)]
            assert _sizes(trace) == pytest.approx([b * factor for b in base])


# ------------------------------------------------------------------------ P2
class TestLegendAndOrder:
    def test_config_covers_every_class(self):
        assert set(mc.FLOOD_CLASS_CONFIG) == set(CLASSES)
        for cfg in mc.FLOOD_CLASS_CONFIG.values():
            assert {"label", "color", "opacity", "size"} <= set(cfg)
        assert mc.FLOOD_CLASS_CONFIG["none"]["label"] == "No flooding"
        labels = [c["label"] for c in mc.FLOOD_CLASS_CONFIG.values()]
        assert len(set(labels)) == len(CLASSES)

    def test_p2_one_entry_per_class_with_label_and_count(self, flood_fig):
        names = {_class_of(t, MEMBERS): t.name for t in _legend(flood_fig)}
        assert len(_legend(flood_fig)) == len(CLASSES)
        for cls in set(CLASSES) - {"no_data"}:
            assert names[cls] == f"{mc.FLOOD_CLASS_CONFIG[cls]['label']} ({len(MEMBERS[cls])})"
        # AMBIGUITY: P6 gives no_data a label per view; the legend may use it or the config's.
        assert names["no_data"] in {f"{mc.FLOOD_CLASS_CONFIG['no_data']['label']} (1)",
                                    "No current forecast (1)"}

    def test_p2_empty_classes_have_no_entry(self):
        fig = _flood(_gauges(["a", "b"]), status_of({"a": "major", "b": "none"}))
        assert [t.name for t in _legend(fig)] == [
            "No flooding (1)", f"{mc.FLOOD_CLASS_CONFIG['major']['label']} (1)"]

    def test_p2_drawn_least_to_most_severe(self, flood_fig):
        assert [_class_of(t, MEMBERS) for t in _legend(flood_fig)] == list(CLASSES)

    def test_p2_no_lower_class_is_drawn_over_a_flooding_gauge(self, flood_fig):
        order = [_class_of(t, MEMBERS) for t in flood_fig.data if _rows(t)]
        first_flooding = order.index("minor")
        assert set(order[first_flooding:]) <= {"minor", "moderate", "major"}

    def test_p2_legend_lists_most_severe_first(self, flood_fig):
        ranks = {_class_of(t, MEMBERS): t.legendrank for t in _legend(flood_fig)}
        assert None not in ranks.values()
        assert sorted(ranks, key=ranks.get) == list(CLASSES)[::-1]
        assert len(set(ranks.values())) == len(CLASSES)

    def test_p2_view_selects_the_category(self):
        df, status = _gauges(["a"]), status_of({"a": ("none", "major")})
        assert [t.name for t in _legend(_flood(df, status, "now"))] == ["No flooding (1)"]
        major = mc.FLOOD_CLASS_CONFIG["major"]["label"]
        assert [t.name for t in _legend(_flood(df, status, "forecast"))] == [f"{major} (1)"]

    @settings(max_examples=12, deadline=None, derandomize=True)
    @given(st.lists(st.sampled_from(CLASSES), min_size=1, max_size=12))
    def test_every_gauge_is_drawn_once_in_the_legend_traces(self, classes):
        ids = [f"s{i}" for i in range(len(classes))]
        fig = _flood(_gauges(ids), status_of(dict(zip(ids, classes))))
        assert sorted(r[0] for t in _legend(fig) for r in _rows(t)) == sorted(ids)
        assert len(_legend(fig)) == len(set(classes))

    def test_site_missing_from_the_status_is_no_level(self):
        fig = _flood(_gauges(["zz"]), status_of({}))
        assert [t.name for t in _legend(fig)] == [f"{mc.FLOOD_CLASS_CONFIG['no_level']['label']} (1)"]

    def test_c5_no_status_at_all_never_draws_no_flooding(self):
        # flood_status=None is the signature's default.
        fig = _flood(_gauges(["a", "b"]), None)
        assert not any("No flooding" in t.name for t in _legend(fig))

    def test_empty_table_does_not_fail(self):
        assert _flood(_gauges(["a"]).iloc[0:0], STATUS) is not None

    def test_selected_gauge_is_still_highlighted(self):
        fig = _flood(_gauges(ALL_IDS), STATUS, selected_gauge="d")
        assert fig.data[-1].name == "Selected Gauge"


# ------------------------------------------------------------------- P3 - P5
def _layers(fig, site):
    """(size, symbol) of every marker drawn at a gauge, bottom to top."""
    out = []
    for trace in fig.data:
        for i, row in enumerate(_rows(trace)):
            if row[0] == site:
                sizes = _sizes(trace)
                out.append((sizes[i] if len(sizes) > 1 else sizes[0], trace.marker.symbol))
    return out


class TestMarkers:
    def test_p3_config_size_rises_with_severity(self):
        sizes = [mc.FLOOD_CLASS_CONFIG[c]["size"] for c in SEVERITY]
        assert sizes == sorted(sizes) and len(set(sizes)) == len(sizes)

    def test_p3_no_level_is_smallest_and_faintest(self):
        cfg = mc.FLOOD_CLASS_CONFIG
        for other in set(CLASSES) - {"no_level"}:
            assert cfg["no_level"]["size"] < cfg[other]["size"]
            assert cfg["no_level"]["opacity"] < cfg[other]["opacity"]

    def test_p3_drawn_size_is_fixed_per_class_whatever_the_drainage_area(self):
        ids = list("abcd")                          # drainage areas 50 to 1,250 sq mi
        fig = _flood(_gauges(ids), status_of({i: "minor" for i in ids}))
        for trace in fig.data:
            if _rows(trace):
                assert len(set(_sizes(trace))) == 1

    def test_p3_drawn_size_rises_with_severity(self, flood_fig):
        size = {_class_of(t, MEMBERS): _sizes(t)[0] for t in _legend(flood_fig)}
        drawn = [size[c] for c in SEVERITY]
        assert drawn == sorted(drawn) and len(set(drawn)) == len(drawn)
        assert size["no_level"] == min(size.values())

    def test_p4_forecast_points_get_no_extra_dot(self):
        plain = _flood(_gauges(ALL_IDS), STATUS)
        nwrfc = _flood(_gauges(ALL_IDS, nwrfc_id=[f"NW{i}" for i in ALL_IDS]), STATUS)
        assert _dump(nwrfc)["data"] == _dump(plain)["data"]
        assert not any("NWRFC" in (t.name or "") for t in nwrfc.data)

    def test_p5_unknown_classes_differ_in_more_than_hue(self, flood_fig):
        # Shape = number of stacked markers, symbols, and inner-to-outer size ratio.
        def shape(cls):
            layers = _layers(flood_fig, MEMBERS[cls][0])
            return len(layers), tuple(s for _, s in layers), round(layers[-1][0] / layers[0][0], 2)
        outer = {c: _layers(flood_fig, MEMBERS[c][0])[0][0] for c in ("no_data", "no_level", "none")}
        assert shape("no_data") != shape("none")
        assert shape("no_data") != shape("no_level")
        assert shape("no_level") != shape("none") or outer["no_level"] <= 0.75 * outer["none"]


# ------------------------------------------------------------------------ P6
def _row(fig, site):
    """The gauge's customdata; every marker drawn for it must carry the same."""
    rows = [r for t in fig.data for r in _rows(t) if r[0] == site]
    assert rows and all(r == rows[0] for r in rows)
    return rows[0]


class TestHoverData:
    def test_p6_indices_0_to_8_keep_their_meaning(self, flood_fig):
        df = _gauges(ALL_IDS)
        percentile = mc.ModernMapComponent().create_gauge_map(df)
        for site in ALL_IDS:
            old, new = _row(percentile, site), _row(flood_fig, site)
            assert new[:7] == old[:7] and new[8] == old[8]
            assert isinstance(new[7], (int, float))      # index 7 is the marker size

    def test_p6_every_hoverable_marker_has_the_flood_fields(self, flood_fig):
        for trace in flood_fig.data:
            assert all(len(r) >= 12 for r in _rows(trace))

    @pytest.mark.parametrize("cls", [c for c in CLASSES if c != "no_data"])
    def test_p6_class_label_and_view_names(self, cls):
        df, status = _gauges(["a"]), status_of({"a": cls})
        label = mc.FLOOD_CLASS_CONFIG[cls]["label"]
        assert _row(_flood(df, status, "forecast"), "a")[9:12] == [
            label, "Forecast peak", f"Now: {label}"]
        # AMBIGUITY: the plan only shows the "Now: ..." form of the other view.
        assert _row(_flood(df, status, "now"), "a")[9:12] == [
            label, "Now", f"Forecast peak: {label}"]

    def test_p6_example_from_the_plan(self):
        row = _row(_flood(_gauges(["a"]), status_of({"a": ("none", "minor")})), "a")
        assert row[11] == "Now: No flooding"

    def test_p6_no_data_wording_follows_the_view_it_describes(self):
        df, status = _gauges(["a"]), status_of({"a": "no_data"})
        assert _row(_flood(df, status, "forecast"), "a")[9:12] == [
            "No current forecast", "Forecast peak", "Now: No current reading"]
        assert _row(_flood(df, status, "now"), "a")[9:12] == [
            "No current reading", "Now", "Forecast peak: No current forecast"]
