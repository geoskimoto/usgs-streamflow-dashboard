"""
PNG cache manager for hover-tooltip water-year plot thumbnails.

Cache key:  data/png_cache/<site_id>_WY<year>.png
Validity:   Until explicitly invalidated or Oct 1 (new water year).

A thumbnail is a pre-rendered image, so unlike the interactive figure it cannot
have a forecast overlaid at render time (task B7) -- whatever forecast is in it
was baked in when it was written. It also carries no legend, no hover and no
"Cached Nd ago" badge, so the image itself is the only place its age can be
shown. Task B8 therefore allows exactly one forecast in a thumbnail, the current
Pacific day's NWRFC run, under two rules enforced here:

* :func:`select_current_day_run` -- a run is eligible only if it was issued on
  the current **Pacific** calendar day. ``forecast_runs.run_date`` is a UTC
  ``timestamptz``, so that boundary is a timezone conversion, not a string slice.
* :func:`save` -- refuses to publish a figure carrying a forecast trace whose
  issue date is not drawn on it. Every thumbnail passes through ``save``, which
  is why the invariant lives here instead of in each caller.
"""

import logging
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import plotly.graph_objects as go

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PNG_CACHE_DIR = str(_REPO_ROOT / "data" / "png_cache")
_WATER_YEAR_START = 10  # October

# The owner asked for "the current days (PST) NWRFC forecast", and the dashboard
# covers the Pacific Northwest, so the thumbnail's day boundary is Pacific --
# not the server's UTC day and not the forecast timestamps' UTC day.
PACIFIC_TZ = ZoneInfo("America/Los_Angeles")

# Contract between whoever draws a thumbnail forecast and the guard in save().
# A trace tagged with this key in its ``meta`` is a baked-in forecast and must
# have its issue date visible on the same figure.
FORECAST_META_KEY = "thumbnail_forecast"


def _current_water_year() -> int:
    now = datetime.now()
    return now.year + 1 if now.month >= _WATER_YEAR_START else now.year


def get_path(site_id: str) -> Path:
    """Return the expected PNG path for the current water year."""
    wy = _current_water_year()
    return Path(PNG_CACHE_DIR) / f"{site_id}_WY{wy}.png"


def exists(site_id: str) -> bool:
    """Return True if a PNG exists for the current water year."""
    return get_path(site_id).is_file()


def pacific_issue_date(run_date) -> "date | None":
    """Pacific calendar date an NWRFC run was issued on, or None if unusable.

    ``forecast_runs.run_date`` is a ``timestamptz`` stored in UTC and
    ``db_adapter`` hands it on as an ISO string with a ``+00:00`` offset, so the
    Pacific day is a conversion away: NWRFC's afternoon batch lands at
    22:00-01:45 UTC, which is the *previous* Pacific day. Taking the first ten
    characters of the UTC string mislabels every one of those runs.

    A value that arrives with no offset is read as UTC and the assumption is
    logged rather than silently treated as local time. A bare ``YYYY-MM-DD`` is
    already a calendar date and is returned as-is -- converting it would move it
    back a day.
    """
    if run_date is None:
        return None

    if isinstance(run_date, datetime):
        dt = run_date
    else:
        text = str(run_date).strip()
        if not text or text == "unknown":
            return None
        # Date-only: already a calendar date, no conversion.
        if len(text) == 10 and text.count("-") == 2:
            try:
                return date.fromisoformat(text)
            except ValueError:
                logger.warning("NWRFC run_date %r is not a date", run_date)
                return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            logger.warning("NWRFC run_date %r is not an ISO timestamp", run_date)
            return None

    if dt.tzinfo is None:
        logger.warning(
            "NWRFC run_date %r carries no timezone; reading it as UTC "
            "(forecast_runs.run_date is a UTC timestamptz)", run_date)
        dt = dt.replace(tzinfo=timezone.utc)

    return dt.astimezone(PACIFIC_TZ).date()


def select_current_day_run(runs, now: "datetime | None" = None) -> "dict | None":
    """The newest NWRFC run issued on the current Pacific day, else None.

    Deliberately strict: a run from an earlier Pacific day is not "the current
    day's forecast", so it is dropped and the thumbnail keeps the hydrograph
    alone. Showing it instead would be ARCHITECTURE.md 6.6 again -- an old run
    presented as the current one.

    `runs` is the adapter's newest-first list, but the newest same-day run is
    picked by issue time rather than by position so the result does not depend
    on that ordering holding.
    """
    if not runs:
        return None

    today = (now or datetime.now(PACIFIC_TZ)).astimezone(PACIFIC_TZ).date()

    best = None
    best_key = None
    for run in runs:
        if not isinstance(run, dict):
            continue
        raw = run.get("run_date")
        if pacific_issue_date(raw) != today:
            continue
        key = str(raw)
        if best is None or key > best_key:
            best, best_key = run, key
    return best


def undated_forecast_traces(figure: go.Figure) -> list:
    """Names of forecast traces on `figure` whose issue date is not displayed.

    The check is against the date recorded on the trace itself, so a label
    carrying some *other* date -- a constant, or last night's -- does not
    satisfy it. An annotation that is hidden or fully transparent is not on the
    picture and does not count.
    """
    visible_text = [
        a.text for a in (figure.layout.annotations or [])
        if isinstance(a.text, str)
        and a.visible is not False
        and (a.opacity is None or a.opacity > 0)
    ]

    undated = []
    for trace in figure.data:
        meta = getattr(trace, "meta", None)
        if not isinstance(meta, dict) or FORECAST_META_KEY not in meta:
            continue
        stamp = meta.get(FORECAST_META_KEY) or {}
        issue_date = stamp.get("issue_date") if isinstance(stamp, dict) else None
        if not issue_date or not any(issue_date in t for t in visible_text):
            undated.append(trace.name or "<unnamed>")
    return undated


def save(site_id: str, figure: go.Figure) -> bool:
    """
    Write figure to PNG atomically via temp file.
    Figure should already have axes clipped before calling this.
    Returns True on success, False on failure.

    Refuses to write a figure carrying a forecast trace whose issue date is not
    drawn on it: a thumbnail cannot be re-overlaid and has no badge, so an
    undated forecast in one is a stale forecast with nothing to say it is stale.
    Refusing leaves the previous PNG in place -- which carries its own date --
    and reports a non-zero exit from the nightly job, so the failure is loud
    rather than published.
    """
    undated = undated_forecast_traces(figure)
    if undated:
        logger.error(
            "PNG refused for %s: forecast trace(s) %s carry an issue date (%s) "
            "that is not displayed on the image. A thumbnail cannot be "
            "re-overlaid, so an undated forecast in one is undetectably stale.",
            site_id, undated,
            [(m.get(FORECAST_META_KEY) or {}).get("issue_date")
             for m in (t.meta for t in figure.data)
             if isinstance(m, dict) and FORECAST_META_KEY in m],
        )
        return False

    os.makedirs(PNG_CACHE_DIR, exist_ok=True)
    out_path = get_path(site_id)
    dir_ = str(out_path.parent)
    tmp = None

    try:
        with tempfile.NamedTemporaryFile(suffix=".png", dir=dir_, delete=False) as f:
            tmp = f.name
        figure.write_image(tmp, format="png")
        os.replace(tmp, str(out_path))
        logger.info(f"PNG cached: {site_id} WY{_current_water_year()} → {out_path.name}")
        _remove_stale(site_id, _current_water_year())
        return True
    except Exception as exc:
        logger.warning(f"PNG cache write failed for {site_id}: {exc}")
        if tmp is not None:
            try:
                os.unlink(tmp)
            except Exception:
                pass
        return False


def invalidate(site_id: str) -> None:
    """Delete the PNG for the current water year if it exists."""
    p = get_path(site_id)
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def list_cached() -> list[str]:
    """Return site IDs that have a PNG for the current water year."""
    wy = _current_water_year()
    cache_dir = Path(PNG_CACHE_DIR)
    if not cache_dir.exists():
        return []
    return [
        p.stem.replace(f"_WY{wy}", "")
        for p in cache_dir.glob(f"*_WY{wy}.png")
    ]


def _remove_stale(site_id: str, current_wy: int) -> None:
    """Delete PNGs from previous water years for this site."""
    for p in Path(PNG_CACHE_DIR).glob(f"{site_id}_WY*.png"):
        if f"_WY{current_wy}" not in p.stem:
            try:
                p.unlink()
                logger.debug(f"Removed stale PNG cache: {p.name}")
            except OSError:
                pass
