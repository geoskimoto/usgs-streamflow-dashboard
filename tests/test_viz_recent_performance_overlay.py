""""Recent performance" overlay on the water-year plot
(docs/superpowers/plans/2026-12-24-recent-forecast-verification.md, section 4c,
requirements R18-R22).

Written BEFORE `VisualizationManager.add_recent_performance_overlay` and the
`add_forecast_layers(..., recent_verification=, band_model=)` pass-through
exist. Tests that call them are expected to fail with AttributeError /
TypeError until they land.

The base figure and forecast inputs are built the way
tests/test_plot_cache_render_time_forecasts.py builds them.

SCENARIO (daily-mean cfs; observed(day k) = 1400 - 10k; 12 valid dates
day(12) = 2026-12-12 ... day(1) = 2026-12-23):
  nwrfc        leads 1-7, but only 1-5 on the two oldest dates;  error +20*lead
  resid_cast   leads 1-8                                         error -10*lead
  ecmwf_mamba  leads 1-8                                         error  +5*lead
  Leads every model has: 1-5 on day(12), day(11); 1-7 afterwards (R18), so the
  hover lead count is 5, 5, 7, 7, ... (R20).
  line mean = observed + slope * mean(common leads):
    nwrfc day(12): 1280 + 20*3 = 1340;  day(1): 1390 + 20*4 = 1470
    resid day(12): 1280 - 10*3 = 1250;  mamba day(1): 1390 + 5*4 = 1410
  envelope (own leads, R19): mamba min = observed + 5, max = observed + 40.
  Day of water year (Oct 1 = 1): 2026-12-12 -> 31 + 30 + 12 = 73; 2026-12-23 -> 84.

`# SPEC QUESTION:` marks a place where the plan is ambiguous.

AMENDED 2026-12-31: R22 ("must not reuse a forecast colour") is reversed by C3 of
docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md. Each
model's recent mean now has the colour of that model's forecast; dash and
markers tell the two apart. Only class TestColours changed.
"""
import copy
import math
import re

import pandas as pd
import plotly.graph_objects as go
import pytest
from plotly.io.json import to_json_plotly

from tests import verification_ui_helpers as h
from tests.verification_ui_helpers import DISPLAY, day
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.utils.config import WATER_YEAR_START
from usgs_dashboard.utils.water_year_calculator import get_day_of_water_year

SITE = "14187500"
MODEL_COLOURS = {"nwrfc": "#7B2D8E", "resid_cast": "#E69F00", "ecmwf_mamba": "#009E73"}
ENVELOPE_PRIORITY = ("ecmwf_mamba", "resid_cast", "nwrfc")      # 4c default band order


@pytest.fixture(scope="module")
def fv():
    from usgs_dashboard.utils import forecast_verification as fv
    return fv


@pytest.fixture
def vm():
    return VisualizationManager()


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------

def _overlay_pairs() -> dict:
    nwrfc_leads = lambda k: range(1, 6) if k >= 11 else range(1, 8)
    return {
        "nwrfc": h.make_pairs("nwrfc", nwrfc_leads, lambda l, k: 20.0 * l),
        "resid_cast": h.make_pairs("resid_cast", range(1, 9), lambda l, k: -10.0 * l),
        "ecmwf_mamba": h.make_pairs("ecmwf_mamba", range(1, 9), lambda l, k: 5.0 * l,
                                    quantiles=True),
    }


@pytest.fixture(scope="module")
def _result(fv):
    return h.make_result(fv, _overlay_pairs())


@pytest.fixture
def result(_result):
    return copy.deepcopy(_result)


def _result_for(fv, models):
    pairs = _overlay_pairs()
    return h.make_result(fv, {m: pairs[m] for m in models})


def _stats() -> pd.DataFrame:
    return pd.DataFrame({
        "day_of_wy": list(range(1, 367)),
        "q03": [50.0] * 366, "q10": [100.0] * 366, "q25": [200.0] * 366,
        "q50": [300.0] * 366, "q75": [400.0] * 366, "q90": [500.0] * 366,
        "q97": [600.0] * 366, "mean": [310.0] * 366, "median": [300.0] * 366,
    })


def _current_year() -> pd.DataFrame:
    idx = pd.date_range("2026-10-01", periods=84, freq="D")     # through 2026-12-23
    return pd.DataFrame({"datetime": idx, "discharge_cfs": [320.0] * len(idx)})


def _base(vm) -> go.Figure:
    return vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())


def _ensemble_run(issue_date: str):
    dates = pd.date_range(issue_date, periods=14, freq="D")
    base = [700.0 + i * 10 for i in range(14)]
    return [{
        "run_date": issue_date,
        "model_label": "ECMWF-Mamba Ensemble",
        "model_key": "caravan_mamba_ens",
        "source": "product_a",
        "data": pd.DataFrame({
            "datetime": dates, "discharge_cfs": base,
            "q05": [v * 0.70 for v in base], "q25": [v * 0.85 for v in base],
            "q50": [v * 0.96 for v in base], "q75": [v * 1.12 for v in base],
            "q95": [v * 1.40 for v in base],
        }),
        "units": "cfs",
        "run": {"issue_date": issue_date},
        "freshness": {"as_of": f"{issue_date}T14:00:00Z", "age_days": 0, "stale": False,
                      "stale_reason": None, "stale_threshold_days": 2,
                      "expected_issue_date": issue_date, "missing_issue_dates": []},
        "quantile_basis": "vincent_average_over_8_checkpoints",
        "n_members_means": "weather ensemble member count, not a quantile member count",
        "prediction_kind": "quantile_vincent",
        "status": "ok",
    }]


def _forecast_kwargs(issue_date: str = "2026-12-23") -> dict:
    dates = pd.date_range(issue_date, periods=10, freq="D")
    return dict(
        forecast_data=[{"run_date": issue_date,
                        "data": pd.DataFrame({"datetime": dates,
                                              "discharge_cfs": [1000.0] * 10})}],
        resid_cast_data=[{"run_date": issue_date, "model_label": "ResidCast",
                          "model_key": "selection/composite", "source": "resid_cast",
                          "data": pd.DataFrame({"datetime": dates,
                                                "discharge_cfs": [1001.0] * 10})}],
        blended_data=None,
        ensemble_data=_ensemble_run(issue_date),
    )


# ---------------------------------------------------------------------------
# readers
# ---------------------------------------------------------------------------

def _meta(trace) -> dict:
    return trace.meta if isinstance(trace.meta, dict) else {}


def _is_overlay(trace) -> bool:
    return bool(_meta(trace).get("recent_performance"))


def _overlay(fig):
    return [t for t in fig.data if _is_overlay(t)]


def _not_overlay(fig):
    return [t for t in fig.data if not _is_overlay(t)]


def _lines(fig) -> dict:
    out = {}
    for trace in fig.data:
        if _meta(trace).get("kind") == "line" and _is_overlay(trace):
            assert _meta(trace)["model"] not in out, "one line per model"
            out[_meta(trace)["model"]] = trace
    return out


def _bands(fig):
    return [t for t in fig.data if _meta(t).get("kind") == "band"]


def _band_models(fig) -> set:
    return {_meta(t).get("model") for t in _bands(fig)}


def _dowy(d) -> int:
    return int(get_day_of_water_year(pd.Timestamp(d), WATER_YEAR_START))


def _xy(trace) -> list:
    """(x, y) points of a trace, sorted by x."""
    return sorted((float(x), float(y)) for x, y in zip(trace.x, trace.y))


def _expected_line(result, model, unit="cfs") -> list:
    frame = result["summary"]["lines"][model]
    scale = 1.0 if unit == "cfs" else 1.0 / h.CFS_PER_CMS
    return sorted((float(_dowy(r.valid_date)), float(r.mean_cfs) * scale)
                  for r in frame.itertuples())


def _assert_points(actual, expected):
    assert len(actual) == len(expected)
    for (ax, ay), (ex, ey) in zip(actual, expected):
        assert ax == pytest.approx(ex, abs=1e-9)
        assert ay == pytest.approx(ey, rel=1e-4)


_HEX = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$")
_RGB = re.compile(r"^rgba?\(([^)]*)\)$")


def _colour(value):
    """Comparable colour: an (r, g, b) tuple where parseable (alpha ignored), else the name."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace(" ", "")
    m = _HEX.match(text)
    if m:
        digits = m.group(1)
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4))
    m = _RGB.match(text)
    if m:
        return tuple(int(round(float(p))) for p in m.group(1).split(",")[:3])
    return text


def _stroke_colours(traces) -> set:
    """Line and marker colours of traces (translucent fills are not strokes)."""
    out = set()
    for trace in traces:
        for holder in (getattr(trace, "line", None), getattr(trace, "marker", None)):
            colour = _colour(getattr(holder, "color", None)) if holder is not None else None
            if colour is not None:
                out.add(colour)
    return out


def _point_strings(trace, i) -> list:
    """Everything a hover on point i can show beyond x/y: customdata, text, hovertext."""
    out = []
    for attr in ("customdata", "text", "hovertext"):
        values = getattr(trace, attr, None)
        if values is None or isinstance(values, str):
            continue
        item = values[i]
        if isinstance(item, (str, bytes)) or not hasattr(item, "__iter__"):
            item = [item]
        out.extend(item)
    return out


def _states_number(values, n: int) -> bool:
    for value in values:
        if isinstance(value, str):
            if re.search(rf"(?<![\d.]){n}(?![\d.])", value):
                return True
        else:
            try:
                if float(value) == float(n):
                    return True
            except (TypeError, ValueError):
                pass
    return False


# ===========================================================================
# nothing to draw
# ===========================================================================

class TestUnchangedFigure:
    @pytest.mark.parametrize("res", [None, {"status": "disabled"}, {"status": "no_observations"}],
                             ids=["none", "disabled", "no_observations"])
    def test_none_or_non_ok_result_returns_the_figure_unchanged(self, vm, res):
        fig = _base(vm)
        before = fig.to_dict()
        out = vm.add_recent_performance_overlay(fig, res)
        assert isinstance(out, go.Figure)
        assert out.to_dict() == before

    def test_non_ok_result_carrying_a_summary_is_still_not_drawn(self, vm, result):
        result["status"] = "no_observations"
        fig = _base(vm)
        before = fig.to_dict()
        assert vm.add_recent_performance_overlay(fig, result).to_dict() == before

    def test_ok_result_without_any_pairs_adds_no_overlay_traces(self, vm, fv):
        fig = _base(vm)
        n = len(fig.data)
        out = vm.add_recent_performance_overlay(fig, h.make_result(fv, h.all_empty_pairs()))
        assert _overlay(out) == []
        assert len(out.data) == n


# ===========================================================================
# lines (R18, R20)
# ===========================================================================

class TestLines:
    def test_r18_one_line_per_model_with_rows(self, vm, result):
        out = vm.add_recent_performance_overlay(_base(vm), result)
        assert isinstance(out, go.Figure)
        assert set(_lines(out)) == set(h.MODEL_ORDER)

    def test_existing_traces_are_kept(self, vm, result):
        base = _base(vm)
        names = [t.name for t in base.data]
        out = vm.add_recent_performance_overlay(base, result)
        assert [t.name for t in _not_overlay(out)] == names

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_line_meta_is_exactly_as_specified(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))[model]
        assert dict(trace.meta) == {"recent_performance": True, "model": model, "kind": "line"}

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_line_name_starts_with_display_name_and_says_recent_mean(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))[model]
        assert trace.name.startswith(DISPLAY[model])
        assert "recent mean" in trace.name

    def test_model_without_rows_gets_no_line(self, vm, fv):
        res = _result_for(fv, ("nwrfc", "resid_cast"))
        assert len(res["summary"]["lines"].get("ecmwf_mamba", [])) == 0
        out = vm.add_recent_performance_overlay(_base(vm), res)
        assert set(_lines(out)) == {"nwrfc", "resid_cast"}

    def test_single_model_gets_one_line(self, vm, fv):
        out = vm.add_recent_performance_overlay(_base(vm), _result_for(fv, ("resid_cast",)))
        assert set(_lines(out)) == {"resid_cast"}

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_x_is_day_of_water_year_of_the_valid_date(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))[model]
        expected = sorted(float(_dowy(day(k))) for k in range(12, 0, -1))
        assert sorted(float(x) for x in trace.x) == expected

    def test_x_by_hand_water_year_starts_october_first(self, vm, result):
        # 2026-12-12 .. 2026-12-23 -> days 73 .. 84 of water year 2027 (Oct 1 = day 1)
        assert WATER_YEAR_START == 10
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))["nwrfc"]
        assert sorted(float(x) for x in trace.x) == [float(d) for d in range(73, 85)]

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_y_is_the_flattened_mean_in_cfs(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result, unit="cfs"))[model]
        _assert_points(_xy(trace), _expected_line(result, model, "cfs"))

    def test_default_unit_is_cfs(self, vm, result):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))["nwrfc"]
        _assert_points(_xy(trace), _expected_line(result, "nwrfc", "cfs"))

    def test_y_by_hand_uses_only_leads_every_model_has(self, vm, result):
        lines = _lines(vm.add_recent_performance_overlay(_base(vm), result))
        nwrfc, resid, mamba = (dict(_xy(lines[m])) for m in h.MODEL_ORDER)
        assert nwrfc[73.0] == pytest.approx(1340.0)     # leads 1-5: 1280 + 20*3
        assert nwrfc[84.0] == pytest.approx(1470.0)     # leads 1-7: 1390 + 20*4
        assert resid[73.0] == pytest.approx(1250.0)     # 1280 - 10*3 (its leads 6-8 unused)
        assert mamba[84.0] == pytest.approx(1410.0)     # 1390 + 5*4 (its lead 8 unused)

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_y_converts_to_cms(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result, unit="cms"))[model]
        _assert_points(_xy(trace), _expected_line(result, model, "cms"))

    def test_y_cms_by_hand(self, vm, result):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result, unit="cms"))["nwrfc"]
        assert dict(_xy(trace))[84.0] == pytest.approx(1470.0 / 35.3146667, rel=1e-4)

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_r20_every_point_carries_its_lead_count(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))[model]
        frame = result["summary"]["lines"][model]
        n_by_x = {float(_dowy(r.valid_date)): int(r.n_leads) for r in frame.itertuples()}
        assert set(n_by_x.values()) == {5, 7}, "scenario must have a varying lead count"
        for i, x in enumerate(trace.x):
            n = n_by_x[float(x)]
            assert _states_number(_point_strings(trace, i), n), (
                f"point at day {x} must expose its lead count ({n}) to the hover")

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_r20_hovertemplate_states_the_number_of_leads(self, vm, result, model):
        trace = _lines(vm.add_recent_performance_overlay(_base(vm), result))[model]
        template = trace.hovertemplate or ""
        assert "lead" in template.lower()
        assert re.search(r"%\{(customdata|text|hovertext)", template), (
            "the lead count must come from per-point data, not a constant")

    def test_r2_lines_never_extend_outside_the_valid_dates(self, vm, result):
        for trace in _overlay(vm.add_recent_performance_overlay(_base(vm), result)):
            assert all(73.0 <= float(x) <= 84.0 for x in trace.x if x is not None)


# ===========================================================================
# band (R19)
# ===========================================================================

class TestBand:
    def test_default_band_is_mamba_when_it_has_an_envelope(self, vm, result):
        out = vm.add_recent_performance_overlay(_base(vm), result)
        assert _band_models(out) == {"ecmwf_mamba"}

    def test_default_band_falls_back_to_resid_cast_then_nwrfc(self, vm, fv):
        out = vm.add_recent_performance_overlay(_base(vm), _result_for(fv, ("nwrfc", "resid_cast")))
        assert _band_models(out) == {"resid_cast"}
        out = vm.add_recent_performance_overlay(_base(vm), _result_for(fv, ("nwrfc",)))
        assert _band_models(out) == {"nwrfc"}

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_band_is_drawn_only_for_the_selected_model(self, vm, result, model):
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model=model)
        assert _band_models(out) == {model}

    @pytest.mark.parametrize("band_model", [None, "nwrfc", "resid_cast", "ecmwf_mamba"])
    def test_r19_at_most_one_model_has_band_traces(self, vm, result, band_model):
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model=band_model)
        assert len(_band_models(out)) <= 1
        assert set(_lines(out)) == set(h.MODEL_ORDER), "the band never replaces the lines"

    def test_band_traces_are_marked_as_overlay_traces(self, vm, result):
        # 4c fixes meta["kind"] == "band"; R21's "no trace with
        # meta['recent_performance']" check only protects the plot cache if the
        # band carries the flag too.
        for trace in _bands(vm.add_recent_performance_overlay(_base(vm), result)):
            assert _meta(trace).get("recent_performance") is True
            assert _meta(trace).get("model") == "ecmwf_mamba"

    @pytest.mark.parametrize("unit,scale", [("cfs", 1.0), ("cms", 1.0 / h.CFS_PER_CMS)])
    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_band_spans_the_envelope_min_and_max(self, vm, result, model, unit, scale):
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model=model, unit=unit)
        envelope = result["summary"]["envelopes"][model]
        low = {float(_dowy(r.valid_date)): r.min_cfs * scale for r in envelope.itertuples()}
        high = {float(_dowy(r.valid_date)): r.max_cfs * scale for r in envelope.itertuples()}
        seen_low, seen_high = set(), set()
        # The band may be two traces (lower + upper, fill='tonexty') or one
        # closed polygon; either way every vertex is an envelope bound.
        for trace in _bands(out):
            for x, y in zip(trace.x, trace.y):
                x, y = float(x), float(y)
                assert x in low
                if y == pytest.approx(low[x], rel=1e-4):
                    seen_low.add(x)
                elif y == pytest.approx(high[x], rel=1e-4):
                    seen_high.add(x)
                else:
                    pytest.fail(f"band vertex ({x}, {y}) is neither the min nor the max")
        assert seen_low == set(low)
        assert seen_high == set(high)

    def test_band_by_hand_for_mamba(self, vm, result):
        # valid 2026-12-23 (day 84), observed 1390: leads 1-8 forecast 1395 .. 1430
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model="ecmwf_mamba")
        ys = sorted({round(float(y), 3) for t in _bands(out)
                     for x, y in zip(t.x, t.y) if float(x) == 84.0})
        assert ys == [1395.0, 1430.0]

    def test_band_model_without_an_envelope_draws_no_other_models_band(self, vm, fv):
        # SPEC QUESTION: when the selected band_model has no envelope, 4c does
        # not say whether the default takes over. "Drawn only for band_model"
        # is read as: no band for any other model.
        res = _result_for(fv, ("nwrfc", "resid_cast"))
        out = vm.add_recent_performance_overlay(_base(vm), res, band_model="ecmwf_mamba")
        assert _band_models(out) <= {"ecmwf_mamba"}
        assert set(_lines(out)) == {"nwrfc", "resid_cast"}


# ===========================================================================
# colours (C3 of the 2026-12-31 plan, which reverses R22)
# ===========================================================================

class TestColours:
    def test_every_line_has_an_explicit_colour(self, vm, result):
        for trace in _lines(vm.add_recent_performance_overlay(_base(vm), result)).values():
            assert _colour(trace.line.color) is not None

    def test_line_colours_differ_between_models(self, vm, result):
        lines = _lines(vm.add_recent_performance_overlay(_base(vm), result))
        colours = [_colour(t.line.color) for t in lines.values()]
        assert len(set(colours)) == 3

    def test_line_colours_differ_from_traces_already_on_the_base_figure(self, vm, result):
        base = _base(vm)
        used = _stroke_colours(base.data)
        assert used, "the base figure must have coloured traces for this test to mean anything"
        lines = _lines(vm.add_recent_performance_overlay(base, result))
        for model, trace in lines.items():
            assert _colour(trace.line.color) not in used, f"{model} reuses an existing colour"

    @pytest.mark.parametrize("model", h.MODEL_ORDER)
    def test_c3_line_markers_and_band_have_the_models_colour(self, vm, result, model):
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model=model)
        expected = _colour(MODEL_COLOURS[model])
        line = _lines(out)[model]
        assert _colour(line.line.color) == expected
        assert _colour(line.marker.color) == expected
        fills = [_colour(t.fillcolor) for t in _bands(out) if t.fillcolor]
        assert fills == [expected]

    def test_c3_recent_mean_shares_its_models_forecast_colour(self, vm, result):
        # Drawn both ways: onto a figure that already has forecasts, and through
        # add_forecast_layers. Neither may push a line to another colour.
        forecasts = vm.add_forecast_layers(_base(vm), **_forecast_kwargs())
        for out in (vm.add_recent_performance_overlay(forecasts, result),
                    vm.add_forecast_layers(_base(vm), **_forecast_kwargs(),
                                           recent_verification=result)):
            forecast = {_meta(t)["model"]: t for t in _not_overlay(out) if "model" in _meta(t)}
            lines = _lines(out)
            assert set(forecast) == set(lines) == set(h.MODEL_ORDER)
            for model, line in lines.items():
                assert _colour(line.line.color) == _colour(forecast[model].line.color)
                # What tells them apart now: dotted with markers vs a solid line.
                assert line.line.dash == "dot" and line.mode == "lines+markers"
                assert forecast[model].line.dash in (None, "solid")
                assert forecast[model].mode == "lines"
            assert len({_colour(t.line.color) for t in lines.values()}) == 3


# ===========================================================================
# never raises
# ===========================================================================

def _malformed_results():
    bad_frame = pd.DataFrame({"wrong": [1, 2], "columns": [3, 4]})
    garbage_dates = pd.DataFrame({"valid_date": ["not a date", None],
                                  "mean_cfs": ["x", None], "n_leads": [None, "y"]})
    return {
        "ok_without_summary": {"status": "ok"},
        "summary_none": {"status": "ok", "summary": None},
        "summary_empty_dict": {"status": "ok", "summary": {}},
        "summary_not_a_dict": {"status": "ok", "summary": "garbage"},
        "lines_none": {"status": "ok", "summary": {"lines": None, "envelopes": None}},
        "lines_not_frames": {"status": "ok",
                             "summary": {"lines": {"nwrfc": None, "resid_cast": 5},
                                         "envelopes": {"nwrfc": "x"}}},
        "lines_wrong_columns": {"status": "ok",
                                "summary": {"lines": {"nwrfc": bad_frame},
                                            "envelopes": {"nwrfc": bad_frame}}},
        "lines_garbage_values": {"status": "ok",
                                 "summary": {"lines": {"nwrfc": garbage_dates},
                                             "envelopes": {}}},
        "status_missing": {},
        "not_a_dict": "garbage",
        "a_list": [1, 2, 3],
    }


class TestNeverRaises:
    @pytest.mark.parametrize("key", sorted(_malformed_results()))
    def test_malformed_result_returns_the_figure_without_overlay_traces(self, vm, key):
        fig = _base(vm)
        names = [t.name for t in fig.data]
        out = vm.add_recent_performance_overlay(fig, _malformed_results()[key])
        assert isinstance(out, go.Figure)
        assert _overlay(out) == []
        assert _bands(out) == []
        assert [t.name for t in out.data] == names

    @pytest.mark.parametrize("key", sorted(_malformed_results()))
    def test_malformed_result_with_band_model_and_cms(self, vm, key):
        out = vm.add_recent_performance_overlay(_base(vm), _malformed_results()[key],
                                                band_model="ecmwf_mamba", unit="cms")
        assert isinstance(out, go.Figure)
        assert _overlay(out) == []

    def test_unknown_band_model_does_not_raise(self, vm, result):
        out = vm.add_recent_performance_overlay(_base(vm), result, band_model="no_such_model")
        assert isinstance(out, go.Figure)
        assert len(_band_models(out)) <= 1

    def test_error_through_add_forecast_layers_never_blocks_the_hydrograph(self, vm):
        # Section 7: "The overlay failing never blocks the hydrograph".
        plain = vm.add_forecast_layers(_base(vm), **_forecast_kwargs())
        out = vm.add_forecast_layers(_base(vm), **_forecast_kwargs(),
                                     recent_verification={"status": "ok", "summary": "garbage"})
        assert _overlay(out) == []
        assert [t.name for t in out.data] == [t.name for t in plain.data]


# ===========================================================================
# add_forecast_layers pass-through and the cacheable base (R21)
# ===========================================================================

def _canonical_json(obj) -> str:
    """Every field of a figure dict / list of trace dicts as one comparable
    string (plotly's encoder serialises numpy arrays, timestamps, etc.)."""
    return to_json_plotly(obj, pretty=False)


def _built_on_one_calendar_day(build):
    """Run `build()` so that everything it makes was made on one calendar day.

    The figures carry a "now"-dependent Today marker, so two figures built
    either side of midnight may legitimately differ. No clock-freezing library
    is installed, so the build is simply repeated if the date rolled over.
    """
    for _ in range(3):
        before = pd.Timestamp.now().normalize()
        built = build()
        if pd.Timestamp.now().normalize() == before:
            return built
    pytest.fail("could not build the figures within one calendar day")


class TestForecastLayersPassThrough:
    def test_without_the_new_arguments_no_recent_performance_traces(self, vm):
        # Passes before the feature exists (there is nothing to add yet); it is
        # the regression guard for "default off" (R18), not evidence of it.
        out = vm.add_forecast_layers(_base(vm), **_forecast_kwargs())
        assert _overlay(out) == []
        assert _bands(out) == []

    def test_explicit_none_is_exactly_the_same_as_omitting_the_arguments(self, vm):
        plain, explicit = _built_on_one_calendar_day(lambda: (
            vm.add_forecast_layers(_base(vm), **_forecast_kwargs()),
            vm.add_forecast_layers(_base(vm), **_forecast_kwargs(),
                                   recent_verification=None, band_model=None)))
        # Whole figure (data + layout), every field; JSON because the figures
        # hold numpy arrays, which `==` on the dicts cannot compare.
        assert _canonical_json(explicit.to_dict()) == _canonical_json(plain.to_dict())

    def test_recent_verification_adds_the_overlay(self, vm, result):
        out = vm.add_forecast_layers(_base(vm), **_forecast_kwargs(), recent_verification=result)
        assert set(_lines(out)) == set(h.MODEL_ORDER)
        assert _band_models(out) == {"ecmwf_mamba"}

    def test_forecast_traces_are_the_same_with_and_without_the_overlay(self, vm, result):
        plain, out = _built_on_one_calendar_day(lambda: (
            vm.add_forecast_layers(_base(vm), **_forecast_kwargs()),
            vm.add_forecast_layers(_base(vm), **_forecast_kwargs(),
                                   recent_verification=result)))
        assert (_canonical_json([t.to_plotly_json() for t in _not_overlay(out)])
                == _canonical_json([t.to_plotly_json() for t in plain.data]))

    def test_band_model_is_passed_through(self, vm, result):
        out = vm.add_forecast_layers(_base(vm), **_forecast_kwargs(),
                                     recent_verification=result, band_model="nwrfc")
        assert _band_models(out) == {"nwrfc"}

    def test_unit_is_passed_through(self, vm, result):
        out = vm.add_forecast_layers(_base(vm), unit="cms", recent_verification=result)
        _assert_points(_xy(_lines(out)["resid_cast"]), _expected_line(result, "resid_cast", "cms"))

    def test_overlay_works_with_no_forecast_data_at_all(self, vm, result):
        out = vm.add_forecast_layers(_base(vm), recent_verification=result)
        assert set(_lines(out)) == set(h.MODEL_ORDER)

    @pytest.mark.parametrize("res", [{"status": "disabled"}, {"status": "no_observations"}])
    def test_non_ok_result_adds_nothing(self, vm, res):
        plain = vm.add_forecast_layers(_base(vm), **_forecast_kwargs())
        out = vm.add_forecast_layers(_base(vm), **_forecast_kwargs(), recent_verification=res)
        assert _overlay(out) == []
        assert [t.name for t in out.data] == [t.name for t in plain.data]


class TestCacheableBase:
    def test_r21_base_figure_has_no_recent_performance_trace(self, vm):
        # Passes before the feature exists; it is the standing guard that the
        # cacheable half never gains overlay traces.
        base = _base(vm)
        assert len(base.data) > 0
        assert _overlay(base) == []
        assert _bands(base) == []

    def test_r21_base_built_after_an_overlay_render_is_still_clean(self, vm, result):
        vm.add_forecast_layers(_base(vm), **_forecast_kwargs(), recent_verification=result)
        base = _base(vm)
        assert _overlay(base) == []

    def test_r21_overlay_does_not_leak_into_a_second_base_figure_dict(self, vm, result):
        # What plot_cache_manager would store is the base figure's dict; drawing
        # the overlay on one figure must not touch another built from the same inputs.
        cached = _base(vm).to_dict()
        vm.add_recent_performance_overlay(_base(vm), result)
        assert _base(vm).to_dict() == cached
        assert not any((t.get("meta") or {}).get("recent_performance")
                       for t in cached["data"] if isinstance(t.get("meta"), dict))
