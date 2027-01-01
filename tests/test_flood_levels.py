"""Flood levels, the pure part: requirements L1-L6, D1 and the impact statement of N3
(docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md).

Written before utils/flood_levels.py exists, so every test fails until it does.
Stages are feet, flows are cfs. `# READING:` marks a choice the plan leaves open.
"""
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

MISSING = -9999
RATING = [{"stage": 10, "flow": 1000}, {"stage": 12, "flow": 2000}, {"stage": 20, "flow": 10000}]


@pytest.fixture(scope="module")
def fl():
    from usgs_dashboard.utils import flood_levels
    return flood_levels


def detail(stage_units="ft", flow_units="cfs", **levels):
    """NOAA's detail reply. levels: action=(stage, flow), ...; the others are -9999."""
    cats = {c: {"stage": MISSING, "flow": MISSING} for c in ("action", "minor", "moderate", "major")}
    for name, (stage, flow) in levels.items():
        cats[name] = {"stage": stage, "flow": flow}
    return {"lid": "TEST1", "usgsId": "1",
            "flood": {"stageUnits": stage_units, "flowUnits": flow_units,
                      "categories": cats, "impacts": []}}


def level(name, stage, flow, note=None):
    return {"level": name, "stage_ft": stage, "flow_cfs": flow, "note": note}


def names(levels):
    return [item["level"] for item in levels]


def only(levels):
    assert len(levels) == 1, levels
    return levels[0]


# ------------------------------------------------------------------ constants
def test_level_names_and_labels(fl):
    assert fl.LEVELS == ("action", "minor", "moderate", "major")
    assert fl.LEVEL_LABELS == {"action": "Near flood stage", "minor": "Minor flood",
                               "moderate": "Moderate flood", "major": "Major flood"}


# ------------------------------------------------------------------ L1
@pytest.mark.parametrize("stage,flow", [(10, 1000), (12, 2000), (20, 10000)])
def test_l1_exact_table_stage_returns_its_flow_including_both_ends(fl, stage, flow):
    assert fl.stage_to_flow(stage, RATING) == pytest.approx(flow)


@pytest.mark.parametrize("stage,flow", [(11, 1500), (10.5, 1250), (16, 6000)])
def test_l1_between_two_stages_is_a_straight_line(fl, stage, flow):
    assert fl.stage_to_flow(stage, RATING) == pytest.approx(flow)


@pytest.mark.parametrize("stage", [9.99, 20.01, 0, 500])
def test_l1_outside_the_table_is_none(fl, stage):
    assert fl.stage_to_flow(stage, RATING) is None


@pytest.mark.parametrize("rating", [[], None])
def test_l1_no_table_is_none(fl, rating):
    assert fl.stage_to_flow(12, rating) is None


def test_l1_unsorted_table(fl):
    assert fl.stage_to_flow(11, [RATING[2], RATING[0], RATING[1]]) == pytest.approx(1500)


@pytest.mark.parametrize("bad", [
    {"stage": 11, "flow": MISSING}, {"stage": 11, "flow": None}, {"stage": 11},
    {"stage": MISSING, "flow": 50}, {"stage": None, "flow": 50}, {"flow": 50},
    {"stage": 11, "flow": -1}, {"stage": -1, "flow": 50}])
def test_l1_rows_with_missing_or_negative_values_are_ignored(fl, bad):
    table = [bad] + RATING
    assert fl.stage_to_flow(11, table) == pytest.approx(1500)
    assert fl.stage_to_flow(9, table) is None


def test_l1_a_table_of_only_bad_rows_is_empty(fl):
    assert fl.stage_to_flow(11, [{"stage": 11, "flow": MISSING}]) is None


def test_l1_zero_flow_is_a_real_value(fl):
    table = [{"stage": 3.45, "flow": 0}, {"stage": 4.45, "flow": 10}]
    assert fl.stage_to_flow(3.45, table) == 0
    assert fl.stage_to_flow(3.95, table) == pytest.approx(5)


@pytest.mark.parametrize("stage", [None, float("nan"), MISSING])
def test_l1_missing_stage_is_none(fl, stage):
    assert fl.stage_to_flow(stage, RATING) is None


tables = st.dictionaries(st.integers(0, 6000), st.integers(0, 10**6), min_size=1, max_size=12).map(
    lambda d: [{"stage": s / 100, "flow": f} for s, f in d.items()])      # hundredths of a foot


@settings(max_examples=200, deadline=None)
@given(table=tables, stage=st.floats(-10, 80, allow_nan=False))
def test_l1_property_never_extrapolated_and_never_outside_the_tables_flows(table, stage):
    from usgs_dashboard.utils.flood_levels import stage_to_flow
    stages = [r["stage"] for r in table]
    flow = stage_to_flow(stage, table)
    if not min(stages) <= stage <= max(stages):
        assert flow is None
    else:
        below = max((r for r in table if r["stage"] <= stage), key=lambda r: r["stage"])
        above = min((r for r in table if r["stage"] >= stage), key=lambda r: r["stage"])
        low, high = sorted((below["flow"], above["flow"]))
        assert low - 1e-6 * (1 + low) <= flow <= high + 1e-6 * (1 + high)


@settings(max_examples=100, deadline=None)
@given(table=tables, data=st.data())
def test_l1_property_row_order_does_not_matter(table, data):
    from usgs_dashboard.utils.flood_levels import stage_to_flow
    shuffled = data.draw(st.permutations(table))
    stage = data.draw(st.sampled_from(table))["stage"]
    expected = next(r["flow"] for r in table if r["stage"] == stage)
    assert stage_to_flow(stage, shuffled) == pytest.approx(expected)


# ------------------------------------------------------------------ L2
def test_l2_stage_uses_the_curve_not_the_published_flow(fl):
    out = only(fl.build_levels(detail(minor=(12, 1500)), RATING))
    assert out == level("minor", 12, pytest.approx(2000))


def test_l2_stage_without_a_published_flow_uses_the_curve(fl):
    out = only(fl.build_levels(detail(minor=(16, MISSING)), RATING))
    assert out == level("minor", 16, pytest.approx(6000))


@pytest.mark.parametrize("stage", [9, 21])
@pytest.mark.parametrize("published", [MISSING, 5000])
def test_l2_stage_outside_the_curve(fl, stage, published):
    out = only(fl.build_levels(detail(major=(stage, published)), RATING))
    assert out == level("major", stage, None, "outside_rating")


@pytest.mark.parametrize("rating", [[], None, [{"stage": 12, "flow": MISSING}]])
@pytest.mark.parametrize("published", [MISSING, 5000])
def test_l2_stage_with_no_curve(fl, rating, published):
    out = only(fl.build_levels(detail(minor=(12, published)), rating))
    assert out == level("minor", 12, None, "no_rating")


# ------------------------------------------------------------------ L3
@pytest.mark.parametrize("stage", [MISSING, None])
@pytest.mark.parametrize("rating", [RATING, []])
def test_l3_no_stage_uses_the_published_flow(fl, stage, rating):
    out = only(fl.build_levels(detail(minor=(stage, 5000)), rating))
    assert out == level("minor", None, 5000)


def test_l3_published_flow_of_zero_is_not_a_level(fl):
    assert fl.build_levels(detail(minor=(MISSING, 0)), RATING) == []


# ------------------------------------------------------------------ L4
@pytest.mark.parametrize("published", [4001, 999, 2329000])
def test_l4_more_than_a_factor_of_two_apart_either_way(fl, published):
    out = only(fl.build_levels(detail(minor=(12, published)), RATING))     # the curve says 2000
    assert out == level("minor", 12, None, "sources_disagree")


@pytest.mark.parametrize("published", [4000, 1000])
def test_l4_exactly_a_factor_of_two_is_accepted(fl, published):
    out = only(fl.build_levels(detail(minor=(12, published)), RATING))
    assert out == level("minor", 12, pytest.approx(2000))


@pytest.mark.parametrize("published", [0, MISSING, None])
def test_l4_a_published_flow_not_above_zero_is_no_disagreement(fl, published):
    out = only(fl.build_levels(detail(minor=(12, published)), RATING))
    assert out == level("minor", 12, pytest.approx(2000))


def test_l4_the_moea3_case(fl):
    rating = [{"stage": 1, "flow": 0}, {"stage": 5, "flow": 4}, {"stage": 9, "flow": 90}]
    out = only(fl.build_levels(detail(action=(5, 2329)), rating))
    assert (out["flow_cfs"], out["note"]) == (None, "sources_disagree")


def test_l4_curve_flow_of_zero_against_a_published_flow(fl):
    rating = [{"stage": 1, "flow": 0}, {"stage": 9, "flow": 90}]
    out = only(fl.build_levels(detail(action=(1, 50)), rating))
    assert out["note"] == "sources_disagree"


# ------------------------------------------------------------------ L5
def test_l5_levels_with_neither_value_are_left_out_and_the_rest_keep_their_order(fl):
    out = fl.build_levels(detail(major=(20, MISSING), action=(10, MISSING)), RATING)
    assert names(out) == ["action", "major"]


def test_l5_order_does_not_depend_on_noaas_key_order(fl):
    d = detail(action=(10, MISSING), minor=(12, MISSING), moderate=(16, MISSING), major=(20, MISSING))
    d["flood"]["categories"] = dict(reversed(d["flood"]["categories"].items()))
    assert names(fl.build_levels(d, RATING)) == list(fl.LEVELS)


@pytest.mark.parametrize("entry", [{}, None, {"stage": None, "flow": None}, {"stage": MISSING}])
def test_l5_missing_keys(fl, entry):
    d = detail(minor=(12, MISSING))
    d["flood"]["categories"]["action"] = entry
    del d["flood"]["categories"]["major"]
    assert names(fl.build_levels(d, RATING)) == ["minor"]


@pytest.mark.parametrize("d", [{}, None, {"flood": None}, {"flood": {}}, {"flood": {"categories": None}}])
def test_l5_detail_without_flood_data_has_no_levels(fl, d):
    assert fl.build_levels(d, RATING) == []


def test_l5_stage_in_other_units_is_missing(fl):
    d = detail(stage_units="m", minor=(12, 1500), major=(20, MISSING))
    assert fl.build_levels(d, RATING) == [level("minor", None, 1500)]


def test_l5_flow_in_other_units_is_missing(fl):
    d = detail(flow_units="kcfs", minor=(12, 1.5), major=(MISSING, 10))
    assert fl.build_levels(d, RATING) == [level("minor", 12, pytest.approx(2000))]


def test_l5_nothing_usable_in_either_unit(fl):
    assert fl.build_levels(detail("m", "cms", minor=(12, 1500)), RATING) == []


# ------------------------------------------------------------------ D1
FOUR = [level("action", 10, 100), level("minor", 12, 200), level("moderate", 14, 400),
        level("major", 16, 800)]


@pytest.mark.parametrize("top,drawn", [
    (1000, ["action", "minor", "moderate", "major"]),
    (400, ["action", "minor", "moderate"]),              # at the top counts as reached; 800 > 600
    (267, ["action", "minor", "moderate"]),              # 400 <= 400.5
    (266, ["action", "minor"]),                          # 400 > 399
    (200, ["action", "minor"]),
    (70, ["action"]),
    (60, []),
])
def test_d1_levels_reached_plus_the_next_if_it_is_close(fl, top, drawn):
    assert names(fl.levels_to_draw(FOUR, top)) == drawn


def test_d1_exactly_one_and_a_half_times_the_top_is_drawn(fl):
    assert names(fl.levels_to_draw([level("minor", 12, 150)], 100)) == ["minor"]
    assert fl.levels_to_draw([level("minor", 12, 150.1)], 100) == []


def test_d1_only_the_lowest_level_above_the_top(fl):
    close = [level("action", 10, 110), level("minor", 12, 120), level("moderate", 14, 130)]
    assert names(fl.levels_to_draw(close, 100)) == ["action"]


@pytest.mark.parametrize("top", [None, float("nan"), 0, -5])
def test_d1_nothing_without_a_usable_top(fl, top):
    assert fl.levels_to_draw(FOUR, top) == []


@pytest.mark.parametrize("note", ["no_rating", "outside_rating", "sources_disagree"])
def test_d1_levels_without_a_flow_are_not_drawn(fl, note):
    levels = [level("action", 10, 100), level("minor", 12, None, note)]
    assert fl.levels_to_draw(levels, 1000) == levels[:1]


def test_d1_no_levels(fl):
    assert fl.levels_to_draw([], 1000) == []


def test_d1_returns_the_given_levels_and_leaves_the_input_alone(fl):
    levels = [dict(item) for item in FOUR]
    out = fl.levels_to_draw(levels, 300)
    assert all(item in FOUR for item in out)
    assert levels == FOUR


@settings(max_examples=200, deadline=None)
@given(steps=st.lists(st.floats(1, 1e5), min_size=1, max_size=4), top=st.floats(0.1, 1e6))
def test_d1_property_for_increasing_levels(steps, top):
    from usgs_dashboard.utils.flood_levels import LEVELS, levels_to_draw
    flows = [sum(steps[:i + 1]) for i in range(len(steps))]
    levels = [level(n, 10 + i, f) for i, (n, f) in enumerate(zip(LEVELS, flows))]
    drawn = levels_to_draw(levels, top)
    assert drawn == levels[:len(drawn)]                                 # in order, no gaps
    reached = [item for item in levels if item["flow_cfs"] <= top]
    assert drawn[:len(reached)] == reached
    assert len(drawn) - len(reached) in (0, 1)
    assert all(item["flow_cfs"] <= 1.5 * top for item in drawn)


# ------------------------------------------------------------------ L6
@pytest.mark.parametrize("minor_flow", [100, 90])
def test_l6_contradicting_levels_are_both_dropped(fl, minor_flow):
    levels = [level("action", 10, 100), level("minor", 12, minor_flow), level("major", 16, 800)]
    assert names(fl.levels_to_draw(levels, 1000)) == ["major"]


def test_l6_contradiction_between_levels_that_are_not_neighbours(fl):
    levels = [level("action", 10, 500), level("minor", 12, 600), level("moderate", 14, 450),
              level("major", 16, 800)]
    assert names(fl.levels_to_draw(levels, 1000)) == ["major"]


def test_l6_applies_whatever_the_top_is(fl):
    # moderate alone is under the top, minor is just above it: neither can be trusted.
    levels = [level("action", 10, 100), level("minor", 12, 900), level("moderate", 14, 800)]
    assert names(fl.levels_to_draw(levels, 850)) == ["action"]


def test_l6_a_level_without_a_stage_cannot_contradict(fl):
    # READING: "when their stages say it should be" needs both stages.
    levels = [level("action", None, 100), level("minor", 12, 90)]
    assert names(fl.levels_to_draw(levels, 1000)) == ["action", "minor"]


def test_l6_a_level_with_no_flow_does_not_contradict(fl):
    levels = [level("action", 10, None, "sources_disagree"), level("minor", 12, 90)]
    assert names(fl.levels_to_draw(levels, 1000)) == ["minor"]


def test_l6_same_stage_is_one_line_labelled_as_the_more_severe(fl):
    levels = [level("action", 10, 100), level("minor", 12, 200), level("moderate", 12, 200)]
    assert names(fl.levels_to_draw(levels, 1000)) == ["action", "moderate"]


def test_l6_three_levels_at_the_same_stage(fl):
    levels = [level(n, 12, 200) for n in ("minor", "moderate", "major")]
    assert names(fl.levels_to_draw(levels, 1000)) == ["major"]


def test_l6_same_stage_just_above_the_top(fl):
    levels = [level("minor", 12, 120), level("moderate", 12, 120)]
    assert names(fl.levels_to_draw(levels, 100)) == ["moderate"]


def test_l6_contradicting_levels_stay_in_the_list_for_the_panel(fl):
    # "dropped from drawing": N1 still lists every level.
    rating = [{"stage": 10, "flow": 500}, {"stage": 12, "flow": 400}]
    out = fl.build_levels(detail(action=(10, MISSING), minor=(12, MISSING)), rating)
    assert names(out) == ["action", "minor"]
    assert fl.levels_to_draw(out, 1000) == []


# ------------------------------------------------------------------ impact_for (N3)
# READING: impacts are NOAA's own items, {'stage', 'statement'}, as in the detail reply.
IMPACTS = [{"stage": 18, "statement": "Road floods"}, {"stage": 14, "statement": "Banks full"},
           {"stage": 21, "statement": "Town floods"}]


@pytest.mark.parametrize("stage,expected", [
    (25, 21), (21, 21), (20.9, 18), (18, 18), (14, 14)])
def test_n3_highest_statement_at_or_below_the_stage(fl, stage, expected):
    out = fl.impact_for(IMPACTS, stage)
    assert out["stage_ft"] == expected
    assert out["statement"] == next(i["statement"] for i in IMPACTS if i["stage"] == expected)


def test_n3_below_every_statement_gives_the_lowest(fl):
    assert fl.impact_for(IMPACTS, 3) == {"stage_ft": 14, "statement": "Banks full"}


@pytest.mark.parametrize("impacts", [[], None, [{"stage": MISSING, "statement": "x"}]])
def test_n3_no_usable_statement(fl, impacts):
    assert fl.impact_for(impacts, 18) is None


@pytest.mark.parametrize("stage", [None, math.nan])
def test_n3_unknown_stage_never_picks_a_statement_as_if_reached(fl, stage):
    # READING: with no stage, nothing or the lowest statement are both defensible.
    assert fl.impact_for(IMPACTS, stage) in (None, {"stage_ft": 14, "statement": "Banks full"})
