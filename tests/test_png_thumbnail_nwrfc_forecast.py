"""The hover-tooltip PNG carries the current Pacific day's NWRFC forecast (task B8).

B7 moved every forecast overlay to render time because a ``plot_cache_manager``
entry is valid until 1 October, so a figure with a fan baked in kept drawing the
issue date it was built with. A PNG inherited that split and lost its forecast
lines entirely: an image cannot be re-overlaid at render time, so a forecast in
one *is*, by construction, a cached forecast.

The owner wants one back — "just the current days (PST) NWRFC forecast" — so
this task deliberately reintroduces a baked-in forecast and the whole job is
making that safe. A thumbnail carries no badge, no hover and no ``freshness``
block, so the only place staleness can be shown is **inside the picture**.

Two mechanisms, pinned here:

1. ``png_cache_manager.select_newest_run`` draws the newest run whose issue
   date can be read, in **Pacific** terms. The timestamps are UTC
   (``forecast_runs.run_date`` is a ``timestamptz``), so the day boundary is a
   conversion, not a string slice. B8 restricted this to the current Pacific
   day; B9 relaxed it to the newest available run after measuring that the
   strict rule can never match — the only upstream NWRFC pull runs at 02:30
   PST, hours before NWRFC issues that Pacific day's forecasts.
2. ``png_cache_manager.save`` **refuses to publish** a figure carrying a
   forecast trace whose issue date is not displayed on it. That is the central
   guard: the defect B7 removed is a forecast on screen with nothing saying how
   old it is, and a PNG has nowhere else to say it.

The central test is :func:`test_an_undated_forecast_is_never_published`.

AMENDED all-forecasts 2026-12-31, for
docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md:
ResidCast is allowed on the image (P1), the label reads "NWRFC · <date>" (R3)
and the window is 16 days back to 15 ahead (R2). ``_dm`` offers no ResidCast
run and no recent verification, so this file stays about NWRFC; the other cases
are in tests/test_png_all_forecasts.py.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import plotly.graph_objects as go
import pytest

import manage_cache as mc
from usgs_dashboard.components.viz_manager import VisualizationManager
from usgs_dashboard.data import plot_cache_manager, png_cache_manager

SITE = "14187500"

# Legend names every *other* forecast source can produce. The thumbnail must
# carry none of them — the rest of the stack renders on click (B7).
# AMENDED Mamba-median 2026-12-26: "ECMWF-Mamba" removed. The thumbnail may now
# carry the ECMWF-Mamba median (and only the median) — that rule is specified in
# tests/test_png_thumbnail_mamba_median.py.
# "ResidCast" stays listed although P1 allows it since 2026-12-31: ``_dm``
# offers no ResidCast run, so none may appear in these figures.
OTHER_SOURCE_FRAGMENTS = (
    "ResidCast", "MuTHRE", "XGBoost", "LSTM", "EA-LSTM", "Blended",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def cache_dirs(tmp_path, monkeypatch):
    """Redirect both caches so nothing touches data/plot_cache or data/png_cache."""
    monkeypatch.setattr(plot_cache_manager, "PLOT_CACHE_DIR", str(tmp_path / "plots"))
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))
    (tmp_path / "plots").mkdir()
    (tmp_path / "pngs").mkdir()
    return tmp_path


def _stats() -> pd.DataFrame:
    return pd.DataFrame({
        "day_of_wy": list(range(1, 367)),
        "q03": [50.0] * 366,
        "q10": [100.0] * 366,
        "q25": [200.0] * 366,
        "q50": [300.0] * 366,
        "q75": [400.0] * 366,
        "q90": [500.0] * 366,
        "q97": [700.0] * 366,
        "mean": [320.0] * 366,
        "median": [300.0] * 366,
    })


def _current_year() -> pd.DataFrame:
    """Observed discharge up to today, so the clipped window is not empty."""
    end = pd.Timestamp.now().normalize()
    start = end - pd.Timedelta(days=70)
    idx = pd.date_range(start, end, freq="D")
    return pd.DataFrame({"datetime": idx, "discharge_cfs": [600.0] * len(idx)})


def _pacific_now() -> datetime:
    return datetime.now(png_cache_manager.PACIFIC_TZ)


def _run_issued_pacific(day_offset: int = 0, level: float = 1500.0,
                        hour_pacific: int = 8) -> dict:
    """An NWRFC run issued at `hour_pacific` on the Pacific day `day_offset` away.

    ``run_date`` is written as a **UTC** ISO timestamp, which is what
    ``db_adapter`` emits (``forecast_runs.run_date`` is a UTC ``timestamptz``),
    so the test exercises the conversion rather than a convenient local string.
    """
    pac = _pacific_now() + timedelta(days=day_offset)
    issued = pac.replace(hour=hour_pacific, minute=30, second=0, microsecond=0)
    valid_from = pd.Timestamp(issued.date())
    stamps = pd.date_range(valid_from, periods=40, freq="6h")
    return {
        "run_date": issued.astimezone(timezone.utc).isoformat(),
        "data": pd.DataFrame({"datetime": stamps, "discharge_cfs": [level] * len(stamps)}),
    }


def _forecast_traces(fig: go.Figure) -> list[str]:
    return [t.name for t in fig.data
            if isinstance(getattr(t, "meta", None), dict)
            and png_cache_manager.FORECAST_META_KEY in t.meta]


def _annotation_texts(fig: go.Figure) -> list[str]:
    return [a.text for a in (fig.layout.annotations or []) if isinstance(a.text, str)]


def _levels(fig: go.Figure, name_fragment: str) -> set[float]:
    out: set[float] = set()
    for t in fig.data:
        if name_fragment in (t.name or "") and getattr(t, "y", None) is not None:
            out.update(float(y) for y in t.y)
    return out


def _cache_a_base(vm: VisualizationManager) -> None:
    plot_cache_manager.save(SITE, vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats()))


def _dm(runs) -> MagicMock:
    """A data manager whose only populated source is NWRFC.

    The blended accessor returns a real run, so "the thumbnail carries one
    trace" cannot be an artefact of empty mocks. ResidCast is empty since
    2026-12-31, when it became a drawn source.

    AMENDED Mamba-median 2026-12-26: ``get_ensemble_forecasts`` now returns
    ``[]`` ("no ECMWF-Mamba run for this station"). The thumbnail builder reads
    that accessor since the Mamba-median requirement, so its answer is set
    explicitly here to keep every test in this file about NWRFC alone. The
    Mamba-present cases live in tests/test_png_thumbnail_mamba_median.py.
    """
    dm = MagicMock()
    dm.get_nwrfc_forecasts.return_value = runs
    dm.get_realtime_data.return_value = pd.DataFrame()
    other = [_run_issued_pacific(0, 9999.0)]
    dm.get_resid_cast_forecasts.return_value = []
    dm.get_recent_verification.return_value = {"status": "disabled"}
    dm.get_blended_forecasts.return_value = other
    dm.get_ensemble_forecasts.return_value = []
    dm.convert_forecast_runs.return_value = other
    return dm


def _published(monkeypatch, dm, force: bool = True):
    """Drive the real ``_rebuild_png_one`` and capture what it hands to save().

    ``save`` is replaced by a spy that keeps the figure and skips the kaleido
    render; the guard inside the real ``save`` is exercised separately.
    """
    captured = {}

    def _spy(site_id, figure):
        captured["site_id"] = site_id
        captured["figure"] = figure
        return True

    monkeypatch.setattr(png_cache_manager, "save", _spy)
    site, status, _, forecast_drawn = mc._rebuild_png_one(
        SITE, dm, VisualizationManager(), force=force)
    captured["status"] = status
    captured["forecast_drawn"] = forecast_drawn
    return captured


# ---------------------------------------------------------------------------
# THE central test — a thumbnail may not show a forecast it does not date
# ---------------------------------------------------------------------------

def test_an_undated_forecast_is_never_published(cache_dirs, caplog):
    """A figure carrying a forecast trace with no visible issue date is refused.

    This is the B7 regression in one assertion. A PNG has no badge, no hover and
    no freshness block, so if the issue date is not drawn into the image there is
    nothing anywhere to say the forecast is a day old. ``save`` is the single
    choke point every thumbnail passes through, so the invariant is enforced
    there rather than trusted to each caller.

    Asserts the *specific* refusal, not merely "returned False": the existing
    ``except Exception`` in ``save`` turns any internal breakage into
    ``PNG cache write failed``, which would satisfy a weaker assertion for
    entirely the wrong reason.
    """
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[1, 2, 3], y=[10.0, 11.0, 12.0], name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {"issue_date": "2026-12-15"}},
    ))

    with caplog.at_level(logging.DEBUG, logger="usgs_dashboard.data.png_cache_manager"):
        ok = png_cache_manager.save(SITE, fig)

    assert ok is False
    assert not png_cache_manager.exists(SITE), "nothing may reach the cache directory"
    assert any("PNG refused" in r.message and "2026-12-15" in r.message
               for r in caplog.records), \
        f"expected the specific refusal, got: {[r.message for r in caplog.records]}"
    assert not any("PNG cache write failed" in r.message for r in caplog.records), \
        "the refusal must not arrive via the generic write-failure handler"


def test_a_label_for_a_different_day_does_not_satisfy_the_guard(cache_dirs, caplog):
    """The guard is about *this* forecast's date, not about any date being present.

    Without this, stamping a constant string — or last night's date — would pass.
    """
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[10.0, 11.0], name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {"issue_date": "2026-12-15"}},
    ))
    fig.add_annotation(text="NWRFC forecast issued 2026-12-14 PST",
                       xref="paper", yref="paper", x=0.02, y=0.98, showarrow=False)

    with caplog.at_level(logging.DEBUG, logger="usgs_dashboard.data.png_cache_manager"):
        assert png_cache_manager.save(SITE, fig) is False
    assert any("PNG refused" in r.message for r in caplog.records)


def test_an_invisible_label_does_not_satisfy_the_guard(cache_dirs):
    """A label that is on the layout but not on the picture is not a label."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[10.0, 11.0], name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {"issue_date": "2026-12-15"}},
    ))
    fig.add_annotation(text="NWRFC forecast issued 2026-12-15 PST", visible=False,
                       xref="paper", yref="paper", x=0.02, y=0.98, showarrow=False)
    assert png_cache_manager.save(SITE, fig) is False


def test_a_dated_forecast_is_published(cache_dirs):
    """The other direction, so the guard cannot be rejecting everything.

    Writes a real PNG through kaleido — the figure the guard accepts has to
    survive the actual render, not just the predicate.
    """
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[10.0, 11.0], name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {"issue_date": "2026-12-15"}},
    ))
    fig.add_annotation(text="NWRFC forecast issued 2026-12-15 PST",
                       xref="paper", yref="paper", x=0.02, y=0.98, showarrow=False)
    assert png_cache_manager.save(SITE, fig) is True
    assert png_cache_manager.exists(SITE)


def test_a_figure_with_no_forecast_is_published_unchanged(cache_dirs):
    """A station with no NWRFC run gets the hydrograph alone, as before B8."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=[1, 2], y=[10.0, 11.0], name="WY 2026 (Current)"))
    assert png_cache_manager.save(SITE, fig) is True


# ---------------------------------------------------------------------------
# Which run: the current Pacific day's, decided in Pacific time
# ---------------------------------------------------------------------------

def test_the_issue_date_is_the_pacific_day_not_the_utc_day():
    """17:00 PST is the next UTC day. The label must say the Pacific day.

    This is the trap the whole feature turns on: ``forecast_runs.run_date`` is
    UTC, the nightly rebuild runs at 01:20 UTC = 17:20 PST on the *previous*
    Pacific day, and NWRFC's afternoon batch lands at 22:00–01:45 UTC. Slicing
    the date off the UTC string mislabels every afternoon run by a day.
    """
    assert png_cache_manager.pacific_issue_date("2026-12-15T01:44:00+00:00") == date(2026, 12, 14)
    assert png_cache_manager.pacific_issue_date("2026-12-15T16:12:00+00:00") == date(2026, 12, 15)


def test_a_date_only_run_date_is_not_shifted_by_a_timezone():
    """A bare 'YYYY-MM-DD' is already a calendar date; converting it moves it back a day."""
    assert png_cache_manager.pacific_issue_date("2026-12-14") == date(2026, 12, 14)


def test_a_naive_run_date_is_read_as_utc_and_the_assumption_is_logged(caplog):
    """Gap-fill and timezone assumptions are logged, never silent (CLAUDE.md)."""
    with caplog.at_level(logging.DEBUG, logger="usgs_dashboard.data.png_cache_manager"):
        got = png_cache_manager.pacific_issue_date("2026-12-15T01:44:00")
    assert got == date(2026, 12, 14)
    assert any("no timezone" in r.message for r in caplog.records)


def test_an_unparseable_run_date_yields_no_issue_date(caplog):
    assert png_cache_manager.pacific_issue_date("unknown") is None
    assert png_cache_manager.pacific_issue_date(None) is None


def test_the_newest_run_is_selected_whatever_day_it_came_from():
    """Today's wins when there is one; yesterday's is taken when there is not."""
    now = datetime(2026, 12, 15, 10, 0, tzinfo=png_cache_manager.PACIFIC_TZ)
    todays = {"run_date": "2026-12-15T16:12:00+00:00", "data": pd.DataFrame()}
    yesterdays = {"run_date": "2026-12-14T16:12:00+00:00", "data": pd.DataFrame()}
    assert png_cache_manager.select_newest_run([todays, yesterdays], now=now) is todays
    assert png_cache_manager.select_newest_run([yesterdays], now=now) is yesterdays
    assert png_cache_manager.select_newest_run(None, now=now) is None
    assert png_cache_manager.select_newest_run([], now=now) is None


def test_a_run_dated_in_the_future_is_never_drawn():
    """A label reading tomorrow is worse than no label -- B8's survivor 1, inverted.

    ``now`` survives the relaxation for exactly this: clock skew or a bad
    ``run_date`` must not put a future date on a thumbnail.
    """
    now = datetime(2026, 12, 15, 10, 0, tzinfo=png_cache_manager.PACIFIC_TZ)
    tomorrows = {"run_date": "2026-12-16T16:12:00+00:00", "data": pd.DataFrame()}
    todays = {"run_date": "2026-12-15T16:12:00+00:00", "data": pd.DataFrame()}
    assert png_cache_manager.select_newest_run([tomorrows, todays], now=now) is todays
    assert png_cache_manager.select_newest_run([tomorrows], now=now) is None


def test_the_newest_run_of_a_pacific_day_wins():
    """NWRFC publishes two batches a Pacific day; the later one supersedes."""
    now = datetime(2026, 12, 16, 16, 0, tzinfo=png_cache_manager.PACIFIC_TZ)
    afternoon = {"run_date": "2026-12-15T22:46:00+00:00", "data": pd.DataFrame()}
    morning = {"run_date": "2026-12-15T16:12:00+00:00", "data": pd.DataFrame()}
    # Adapter contract is newest-first; assert the newest is taken either way.
    assert png_cache_manager.select_newest_run([afternoon, morning], now=now) is afternoon
    assert png_cache_manager.select_newest_run([morning, afternoon], now=now) is afternoon


# ---------------------------------------------------------------------------
# The rebuilt thumbnail
# ---------------------------------------------------------------------------

def test_the_rebuilt_thumbnail_shows_todays_forecast_and_its_issue_date(
        cache_dirs, monkeypatch):
    """End to end through the real ``_rebuild_png_one``: trace **and** date."""
    vm = VisualizationManager()
    _cache_a_base(vm)

    out = _published(monkeypatch, _dm([_run_issued_pacific(0, 1500.0)]))

    assert out["status"] == "rebuilt"
    fig = out["figure"]
    assert _forecast_traces(fig) == ["NWRFC Forecast"], _forecast_traces(fig)
    assert 1500.0 in _levels(fig, "NWRFC Forecast")

    today = _pacific_now().date().isoformat()
    assert any(today in t for t in _annotation_texts(fig)), \
        f"the issue date must be drawn on the image; annotations: {_annotation_texts(fig)}"


def test_an_earlier_pacific_days_run_is_drawn_and_dated_as_that_day(
        cache_dirs, monkeypatch):
    """B9's relaxation, and the only reason it is honest.

    B8 dropped yesterday's run on the grounds that it is not "the current day's
    forecast". That was then measured to drop *every* run, on every station, at
    every hour: DataOps' only NWRFC pull runs at 02:30 PST, hours before NWRFC
    issues that Pacific day's forecasts, so nothing issued on the current
    Pacific day is ever in the table. The owner relaxed the rule to the newest
    available run.

    What keeps that out of ARCHITECTURE.md §6.6 territory is the label: the
    image states the day the drawn run came from, so an older run reads as an
    older run. Asserted here against *yesterday's* date specifically, not just
    "some date" — a constant or the server's clock would satisfy the weaker
    form.
    """
    vm = VisualizationManager()
    _cache_a_base(vm)

    out = _published(monkeypatch, _dm([_run_issued_pacific(-1, 1500.0)]))

    assert out["status"] == "rebuilt"
    assert _forecast_traces(out["figure"]) == ["NWRFC Forecast"]
    assert 1500.0 in _levels(out["figure"], "NWRFC Forecast")

    yesterday = (_pacific_now() - timedelta(days=1)).date().isoformat()
    texts = _annotation_texts(out["figure"])
    assert any(yesterday in t for t in texts), (yesterday, texts)
    assert not any(_pacific_now().date().isoformat() in t for t in texts), texts
    # The publish guard agrees: the label matches what the trace records.
    assert png_cache_manager.undated_forecast_traces(out["figure"]) == []


def test_no_nwrfc_forecast_leaves_the_hydrograph_alone(cache_dirs, monkeypatch):
    vm = VisualizationManager()
    _cache_a_base(vm)

    out = _published(monkeypatch, _dm(None))

    assert out["status"] == "rebuilt"
    assert _forecast_traces(out["figure"]) == []
    assert len(out["figure"].data) > 0, "the hydrograph must still be there"


# AMENDED Mamba-median 2026-12-26
def test_exactly_one_forecast_trace_is_drawn_out_of_five_runs(cache_dirs, monkeypatch):
    """``get_nwrfc_forecasts`` returns up to 5 runs; only one may be drawn.

    The interactive figure shows the older runs as legend-toggleable traces.
    A PNG has no legend, so an older run would be an undated line nobody can
    turn off.

    Amended: "exactly one" is now exactly one **NWRFC** trace. Assertions are
    unchanged — ``_dm`` offers no ECMWF-Mamba run, so NWRFC is still the only
    stamped forecast here. One NWRFC out of five *alongside* a Mamba median is
    ``test_t9_the_thumbnail_carries_exactly_one_stamped_forecast_per_source``.
    """
    vm = VisualizationManager()
    _cache_a_base(vm)
    runs = [_run_issued_pacific(-n, 1000.0 + n) for n in range(5)]

    out = _published(monkeypatch, _dm(runs))

    assert _forecast_traces(out["figure"]) == ["NWRFC Forecast"]
    assert 1000.0 in _levels(out["figure"], "NWRFC Forecast")
    for older in (1001.0, 1002.0, 1003.0, 1004.0):
        assert older not in _levels(out["figure"], "NWRFC Forecast")


# AMENDED Mamba-median 2026-12-26
def test_the_thumbnail_carries_no_other_forecast_source(cache_dirs, monkeypatch):
    """The blend and the retired models render on click, not in the image.

    ResidCast is drawn when it has a run (P1, 2026-12-31); none is offered here.

    Amended: the ECMWF-Mamba median is now allowed on the thumbnail, so
    "ECMWF-Mamba" left ``OTHER_SOURCE_FRAGMENTS`` and the assertion that
    ``get_ensemble_forecasts`` is never called was removed (the builder must
    call it). With no Mamba run offered, nothing of that source may appear.
    """
    vm = VisualizationManager()
    _cache_a_base(vm)
    dm = _dm([_run_issued_pacific(0, 1500.0)])

    out = _published(monkeypatch, dm)

    names = " ".join(t.name or "" for t in out["figure"].data)
    for fragment in OTHER_SOURCE_FRAGMENTS:
        assert fragment not in names, f"{fragment} must not be in a thumbnail"
    assert "ECMWF-Mamba" not in names, "no Mamba run was offered for this station"
    assert dm.get_blended_forecasts.call_count == 0


def test_the_forecast_is_inside_the_clipped_axes(cache_dirs, monkeypatch):
    """A forecast drawn above the y-ceiling is a forecast nobody sees.

    The thumbnail clips to a window around today and a y-ceiling computed from the
    traces in that window, so the ceiling has to be computed *after* the
    forecast is on the figure.
    """
    vm = VisualizationManager()
    _cache_a_base(vm)

    out = _published(monkeypatch, _dm([_run_issued_pacific(0, 5000.0)]))

    fig = out["figure"]
    y_hi = fig.layout.yaxis.range[1]
    assert y_hi >= 5000.0, f"y-ceiling {y_hi} clips a 5000 cfs forecast"

    xs = [x for t in fig.data if png_cache_manager.FORECAST_META_KEY
          in (getattr(t, "meta", None) or {}) for x in t.x]
    x_lo, x_hi = fig.layout.xaxis.range
    assert min(xs) <= x_hi and max(xs) >= x_lo, "the forecast is outside the window"


def test_no_json_plot_cache_means_no_thumbnail(cache_dirs, monkeypatch):
    """Unchanged pre-B8 behaviour: the PNG is rendered from the JSON plot cache."""
    out = _published(monkeypatch, _dm([_run_issued_pacific(0, 1500.0)]))
    assert out["status"] == "no_json"
    assert "figure" not in out


def test_a_forecast_fetch_failure_still_publishes_the_hydrograph(
        cache_dirs, monkeypatch):
    """A forecast outage must not cost the map its thumbnails."""
    vm = VisualizationManager()
    _cache_a_base(vm)
    dm = _dm(None)
    dm.get_nwrfc_forecasts.side_effect = RuntimeError("DataOps down")

    out = _published(monkeypatch, dm)

    assert out["status"] == "rebuilt"
    assert _forecast_traces(out["figure"]) == []


def test_the_label_states_the_runs_issue_date_not_the_servers_date(
        cache_dirs, monkeypatch):
    """The label describes the run that was drawn, not the clock.

    ``datetime.now().date()`` is the server's **UTC** date, and the nightly job
    runs at 01:20 UTC — 17:20 PST on the *previous* Pacific day. For those eight
    hours of every day the two dates differ, so stamping "today" would label the
    thumbnail with tomorrow's date for exactly the window in which it is built.
    Survived the first mutation run because every other test uses a run issued
    today, where the two coincide.
    """
    vm = VisualizationManager()
    _cache_a_base(vm)
    old = _run_issued_pacific(-9, 1500.0)
    monkeypatch.setattr(png_cache_manager, "select_newest_run",
                        lambda runs, now=None: old)

    out = _published(monkeypatch, _dm([old]))

    texts = _annotation_texts(out["figure"])
    expected = (_pacific_now() - timedelta(days=9)).date().isoformat()
    assert any(expected in t for t in texts), f"expected {expected} in {texts}"
    assert not any(_pacific_now().date().isoformat() in t for t in texts), texts
    assert not any(datetime.now().date().isoformat() in t for t in texts), texts
    # and the publish guard agrees: the label matches what the trace records
    assert png_cache_manager.undated_forecast_traces(out["figure"]) == []


def test_the_cached_bases_own_furniture_is_stripped_from_the_thumbnail(
        cache_dirs, monkeypatch):
    """Only B8's label may be on the image, and no leftover vertical rule.

    plotly 6 merges list layout properties **element-wise**, so
    ``update_layout(annotations=[])`` is a no-op and
    ``update_layout(shapes=[...])`` rewrites shape 0 from element 0 rather than
    replacing the list — measured on plotly 6.5.2. A cached base carrying its
    own annotation would therefore have kept it beside B8's label, and its
    "Today" rule would have been rewritten into another shape instead of
    removed. Inert today only because a B7 base carries neither.
    """
    vm = VisualizationManager()
    base = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    base.add_annotation(text="stale base caption", xref="paper", yref="paper",
                        x=0.5, y=0.5, showarrow=False)
    base.add_shape(type="line", x0=40, x1=40, y0=0, y1=1, yref="paper")
    base.add_shape(type="rect", x0=10, x1=20, y0=0, y1=1, yref="paper")
    plot_cache_manager.save(SITE, base)

    out = _published(monkeypatch, _dm([_run_issued_pacific(0, 1500.0)]))

    texts = _annotation_texts(out["figure"])
    assert not any("stale base caption" in t for t in texts), texts
    assert len(texts) == 1 and "NWRFC · " in texts[0], texts
    kinds = [s.type for s in (out["figure"].layout.shapes or [])]
    assert kinds == ["rect"], f"the vertical rule was not removed: {kinds}"


# ---------------------------------------------------------------------------
# A pipeline that has quietly stopped carrying forecasts must say so
# ---------------------------------------------------------------------------

def test_the_nightly_job_reports_when_no_thumbnail_carried_a_forecast(
        cache_dirs, monkeypatch, caplog):
    """Zero forecasts across every station is a pipeline fault, not a quiet day.

    Measured 2026-12-15: StreamFlow DataOps pulls ``NOAA_RFC`` once daily at
    10:30 UTC and that pull lands the *previous* Pacific day's runs, so with the
    schedule as it stands no station can ever have a run issued on the current
    Pacific day — the strict rule makes every thumbnail forecast-free. That is
    exactly the kind of silently-inert feature this stack keeps shipping, so the
    nightly job states it instead of leaving a zero in a counter.
    """
    args = type("A", (), {
        "site": SITE, "nwrfc": False, "workers": 1, "force": True, "dry_run": False,
    })()
    monkeypatch.setattr(mc, "_get_data_manager", lambda: _dm([_run_issued_pacific(-1)]))
    monkeypatch.setattr(
        mc, "_rebuild_png_one",
        lambda sid, dm, vm, force: (sid, "rebuilt", 0.1, False))

    with caplog.at_level(logging.WARNING, logger="manage_cache"):
        mc.cmd_rebuild_pngs(args)

    assert any("carry an NWRFC forecast" in r.message for r in caplog.records), \
        f"expected the zero-forecast warning; got {[r.message for r in caplog.records]}"


def test_the_nightly_job_is_quiet_when_thumbnails_do_carry_a_forecast(
        cache_dirs, monkeypatch, caplog):
    """The other direction, so the warning is not simply always on."""
    args = type("A", (), {
        "site": SITE, "nwrfc": False, "workers": 1, "force": True, "dry_run": False,
    })()
    monkeypatch.setattr(mc, "_get_data_manager", lambda: _dm([_run_issued_pacific(0)]))
    monkeypatch.setattr(
        mc, "_rebuild_png_one",
        lambda sid, dm, vm, force: (sid, "rebuilt", 0.1, True))

    with caplog.at_level(logging.WARNING, logger="manage_cache"):
        mc.cmd_rebuild_pngs(args)

    assert not any("carry an NWRFC forecast" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# B7 must not regress: the interactive figure still draws everything, fresh
# ---------------------------------------------------------------------------

def test_the_interactive_figure_still_draws_every_source_at_render_time():
    """B8 touches the PNG builder only. ``add_forecast_layers`` is unchanged.

    Also pins that the thumbnail marker does not leak into the interactive
    figure — if it ever did, ``save``'s guard would start refusing figures the
    dashboard never publishes as PNGs, and the two paths would be coupled.
    """
    vm = VisualizationManager()
    fig = vm.create_water_year_base(
        site_id=SITE, current_year_data=_current_year(), statistics=_stats())
    nwrfc = [_run_issued_pacific(0, 1000.0), _run_issued_pacific(-1, 900.0)]
    resid = [dict(_run_issued_pacific(0, 1100.0), model_label="ResidCast",
                  model_key="selection/composite", source="resid_cast")]
    vm.add_forecast_layers(fig, forecast_data=nwrfc, resid_cast_data=resid)

    names = " ".join(t.name or "" for t in fig.data)
    assert "NWRFC Forecast" in names
    assert "Forecast (" in names, "older NWRFC runs still render in the full figure"
    assert "ResidCast" in names
    assert _forecast_traces(fig) == [], \
        "the thumbnail marker must stay out of the interactive figure"


def test_a_run_whose_date_cannot_be_read_is_never_selected():
    """No issue date means no label, and no label means the guard refuses it.

    Dropping it here keeps the failure at selection time rather than at publish
    time, where it would leave the previous PNG in place and exit non-zero.
    """
    now = datetime(2026, 12, 15, 13, 0, tzinfo=png_cache_manager.PACIFIC_TZ)
    good = {"run_date": "2026-12-14T16:12:00+00:00", "data": pd.DataFrame()}
    assert png_cache_manager.select_newest_run(
        [{"run_date": "unknown"}, {"run_date": None}, good], now=now) is good
    assert png_cache_manager.select_newest_run([{"run_date": "unknown"}], now=now) is None
    assert png_cache_manager.select_newest_run([], now=now) is None
    assert png_cache_manager.select_newest_run(None, now=now) is None


def test_an_older_run_still_cannot_be_published_undated(tmp_path, monkeypatch, caplog):
    """The guard the relaxation leans on, re-pinned against its new normal case.

    Before B9 every forecast a thumbnail could carry was issued today. Now the
    ordinary case is a run one or two Pacific days old — exactly the case where
    an undated image is most misleading — so the refusal is asserted with one.
    """
    import logging
    monkeypatch.setattr(png_cache_manager, "PNG_CACHE_DIR", str(tmp_path / "pngs"))

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[1, 2], y=[10.0, 11.0], mode="lines", name="NWRFC Forecast",
        meta={png_cache_manager.FORECAST_META_KEY: {
            "issue_date": "2026-12-13", "source": "NWRFC"}},
    ))

    with caplog.at_level(logging.ERROR,
                         logger="usgs_dashboard.data.png_cache_manager"):
        assert png_cache_manager.save("14187500", fig) is False
    assert png_cache_manager.undated_forecast_traces(fig) == ["NWRFC Forecast"]
    messages = [r.getMessage() for r in caplog.records]
    # The specific refusal, carrying the date — not the generic write failure,
    # which ``save``'s ``except Exception`` would also produce (B3's survivor).
    assert any("not displayed" in m and "2026-12-13" in m for m in messages), messages
    assert not any("PNG cache write failed" in m for m in messages), messages
    assert list((tmp_path / "pngs").glob("*.png")) == []

    # ...and accepts it once the date is on the picture.
    fig.add_annotation(text="NWRFC forecast issued 2026-12-13 PST",
                       xref="paper", yref="paper", x=0.02, y=0.98,
                       showarrow=False)
    assert png_cache_manager.undated_forecast_traces(fig) == []
