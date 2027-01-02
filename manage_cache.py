#!/usr/bin/env python3
"""
Cache management CLI for the USGS Streamflow Dashboard.

Analogous to Django management commands but for this Dash app.
Manages two caches:
  - stats cache: per-day-of-water-year statistics (parquet, used by fast plot path)
  - plot cache:  pre-rendered Plotly figure JSON (served directly on station click)

Usage
-----
  python manage_cache.py rebuild_stats --all-stations
  python manage_cache.py rebuild_stats --active
  python manage_cache.py rebuild_stats --forecast
  python manage_cache.py rebuild_stats --site 14187500

  python manage_cache.py clear_stats [--site 14187500]

  python manage_cache.py rebuild_plots [--site 14187500] [--workers 4] [--force] [--dry-run]
  python manage_cache.py clear_plots [--site 14187500]

Options (rebuild_stats)
-----------------------
  --all-stations   Rebuild for every station in the configured target states.
  --active         Rebuild only for stations classified as active (data in
                   the last 6 months).
  --forecast       Rebuild only for stations that have NWRFC or ResidCast
                   ML forecast data.
  --site SITE_ID   Rebuild for a single USGS site ID.
  --workers N      Number of parallel worker threads (default: 4).
  --force          Rebuild even when a valid cache already exists.
  --dry-run        Print which stations would be processed; do not fetch
                   data or write cache files.

Options (clear_stats)
---------------------
  --site SITE_ID   Clear cache only for this site. Without --site, clears
                   all cache files.

Options (rebuild_plots)
-----------------------
  Rebuilds pre-rendered Plotly figure JSON for forecast stations.
  --all-forecasts  Every station with a forecast from any source, including
                   ECMWF-Mamba-only stations. Use the same flag on rebuild_pngs.
  --site SITE_ID   Rebuild for a single USGS site ID.
  --workers N      Number of parallel worker threads (default: 4).
  --force          Rebuild even when a valid cache already exists.
  --dry-run        Print which stations would be processed; do not render
                   or write anything.

Options (clear_plots)
---------------------
  --site SITE_ID   Clear cache only for this site. Without --site, clears
                   all plot cache files.
"""

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── Bootstrap: load .env and extend path ──────────────────────────────────────
_REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(_REPO_ROOT))

from dotenv import load_dotenv
load_dotenv(_REPO_ROOT / ".env")

from usgs_dashboard.data.stats_cache_manager import (
    STATS_CACHE_DIR,
    _cache_path,
    _current_water_year,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("manage_cache")

# ── Helpers ───────────────────────────────────────────────────────────────────

def _current_runs(runs) -> list:
    """Forecast runs that haven't ended yet. See USGSDataManager.current_runs."""
    from usgs_dashboard.data.data_manager import USGSDataManager
    return USGSDataManager.current_runs(runs, now=datetime.now(timezone.utc))


def _get_data_manager():
    """Initialise and return a USGSDataManager."""
    from usgs_dashboard.data.data_manager import USGSDataManager
    return USGSDataManager(cache_dir=str(_REPO_ROOT / "data"))


def _load_nwrfc_usgs_ids() -> set:
    """Return the set of USGS station IDs that have NWRFC forecast data."""
    crosswalk_path = _REPO_ROOT / "data" / "nwrfc_usgs_crosswalk.json"
    if not crosswalk_path.exists():
        logger.warning(f"NWRFC crosswalk not found: {crosswalk_path}")
        return set()
    with open(crosswalk_path) as f:
        data = json.load(f)
    return set(data.values())


def _cache_exists_for_current_wy(site_id: str) -> bool:
    """Return True if a valid stats cache file exists for the current water year."""
    return os.path.exists(_cache_path(site_id, _current_water_year()))


def _build_station_list(args, dm) -> list[str]:
    """
    Return the list of site IDs to process based on the CLI flags.

    Loads station metadata once and filters in-memory; does not make
    per-station API calls at this stage.
    """
    if args.site:
        return [args.site]

    logger.info("Loading station list from DataOps…")
    stations_df = dm.load_regional_gauges()

    if stations_df.empty:
        logger.error("No stations returned from DataOps — cannot build station list.")
        return []

    # Normalise site_id column name
    id_col = next(
        (c for c in ("station_number", "site_id", "site_no") if c in stations_df.columns),
        None,
    )
    if id_col is None:
        logger.error("Station DataFrame has no recognisable ID column.")
        return []

    all_ids = stations_df[id_col].dropna().astype(str).tolist()

    if args.all_stations:
        return all_ids

    if args.active:
        if "is_active" in stations_df.columns:
            active_mask = stations_df["is_active"].fillna(False).astype(bool)
            return stations_df.loc[active_mask, id_col].dropna().astype(str).tolist()
        else:
            logger.warning("No 'is_active' column found; falling back to all stations.")
            return all_ids

    # Every station with a forecast from any source, Mamba-only ones included. Not the
    # crosswalk behind --forecast: most of its stations have no forecast at all.
    if getattr(args, "all_forecasts", False):
        sources = {
            "NWRFC/ResidCast": set(dm.get_forecast_station_ids()),
            "ECMWF-Mamba": set(dm.get_product_a_station_ids()),
        }
        for name, ids in sources.items():
            if not ids:
                logger.warning(
                    f"{name} returned no forecast stations; stations that only have "
                    f"that forecast are left out of this run")
        forecast_ids = set().union(*sources.values())
        filtered = [sid for sid in all_ids if sid in forecast_ids]
        logger.info(
            "All-forecasts filter: "
            + " + ".join(f"{len(ids)} {name}" for name, ids in sources.items())
            + f" → {len(filtered)} matching dashboard stations")
        return filtered

    # Narrower than --forecast: only the stations configured in
    # config/resid_cast_stations.json. --forecast additionally unions in the
    # full NWRFC crosswalk, which resolves to ~5x as many stations.
    if getattr(args, "nwrfc", False):
        resid_cast_ids = dm.get_resid_cast_station_ids()
        filtered = [sid for sid in all_ids if sid in resid_cast_ids]
        logger.info(
            f"NWRFC filter: {len(resid_cast_ids)} configured stations "
            f"→ {len(filtered)} matching dashboard stations"
        )
        return filtered

    if args.forecast:
        nwrfc_ids = _load_nwrfc_usgs_ids()
        resid_cast_ids = dm.get_resid_cast_station_ids()
        forecast_ids = nwrfc_ids | resid_cast_ids
        filtered = [sid for sid in all_ids if sid in forecast_ids]
        logger.info(
            f"Forecast filter: {len(nwrfc_ids)} NWRFC + {len(resid_cast_ids)} ResidCast "
            f"→ {len(filtered)} matching stations"
        )
        return filtered

    logger.error("No station selection flag provided.")
    return []


# ── Rebuild command ────────────────────────────────────────────────────────────

def _rebuild_one(site_id: str, dm, force: bool) -> tuple[str, str, float]:
    """
    Rebuild the stats cache for a single site.

    Returns (site_id, status, elapsed_seconds).
    Status is one of: 'rebuilt', 'skipped', 'error'.
    """
    if not force and _cache_exists_for_current_wy(site_id):
        return site_id, "skipped", 0.0

    t0 = time.perf_counter()
    try:
        stats = dm.get_flow_statistics(site_id)
        elapsed = time.perf_counter() - t0
        if stats.empty:
            return site_id, "error", elapsed
        return site_id, "rebuilt", elapsed
    except Exception as exc:
        elapsed = time.perf_counter() - t0
        logger.error(f"  [{site_id}] Exception: {exc}")
        return site_id, "error", elapsed


def cmd_rebuild_stats(args):
    """Entry point for the rebuild_stats sub-command."""
    dm = _get_data_manager()
    site_ids = _build_station_list(args, dm)

    if not site_ids:
        logger.error("No stations to process — exiting.")
        sys.exit(1)

    current_wy = _current_water_year()
    logger.info(
        f"\nTarget water year : WY{current_wy}\n"
        f"Stats cache dir   : {STATS_CACHE_DIR}\n"
        f"Stations selected : {len(site_ids)}\n"
        f"Workers           : {args.workers}\n"
        f"Force rebuild     : {args.force}\n"
        f"Dry run           : {args.dry_run}\n"
    )

    if args.dry_run:
        print(f"\n{'─'*60}")
        print(f"DRY RUN — would process {len(site_ids)} station(s):\n")
        for sid in site_ids:
            cached = _cache_exists_for_current_wy(sid)
            action = "skip (cached)" if cached and not args.force else "rebuild"
            print(f"  {sid:<15}  {action}")
        print(f"{'─'*60}\n")
        return

    os.makedirs(STATS_CACHE_DIR, exist_ok=True)

    counters = {"rebuilt": 0, "skipped": 0, "error": 0}
    total = len(site_ids)
    start_time = time.perf_counter()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_rebuild_one, sid, dm, args.force): sid for sid in site_ids}
        for i, future in enumerate(as_completed(futures), start=1):
            site_id, status, elapsed = future.result()
            counters[status] += 1
            icon = {"rebuilt": "✅", "skipped": "⏭️ ", "error": "❌"}[status]
            elapsed_str = f"{elapsed:.1f}s" if status != "skipped" else "—"
            print(
                f"  [{i:>4}/{total}]  {icon}  {site_id:<15}  {status:<8}  {elapsed_str}",
                flush=True,
            )

    wall = time.perf_counter() - start_time
    print(f"\n{'─'*60}")
    print(
        f"Done in {wall:.1f}s  |  "
        f"rebuilt={counters['rebuilt']}  "
        f"skipped={counters['skipped']}  "
        f"errors={counters['error']}"
    )
    print(f"{'─'*60}\n")

    if counters["error"] > 0:
        sys.exit(1)


# ── rebuild_plots helpers ──────────────────────────────────────────────────────

def _rebuild_plot_one(site_id: str, dm, vm, force: bool) -> tuple[str, str, float]:
    """
    Pre-render and cache the historical half of the water-year plot.

    Forecasts are deliberately NOT fetched or drawn here. A cache entry is valid
    until Oct 1, so a baked-in forecast keeps plotting the issue date it was
    built with; viz_manager.add_forecast_layers draws them on every render
    instead. See plot_cache_manager._CACHE_CONTENT.

    Returns (site_id, status, elapsed_seconds).
    Status is one of: 'rebuilt', 'skipped', 'no_data' (no flow this water year), 'error'.
    """
    from usgs_dashboard.data import plot_cache_manager

    if not force and plot_cache_manager.exists(site_id):
        return site_id, "skipped", 0.0

    t0 = time.perf_counter()
    try:
        current_year_data = dm.get_current_year_data(site_id)
        if current_year_data is None or current_year_data.empty:
            logger.info(f"  [{site_id}] No current year data")
            return site_id, "no_data", time.perf_counter() - t0

        statistics = dm.get_flow_statistics(site_id)

        fig = vm.create_water_year_base(
            site_id=site_id,
            current_year_data=current_year_data,
            statistics=statistics,
            data_manager=dm,
        )
        plot_cache_manager.save(site_id, fig)
        return site_id, "rebuilt", time.perf_counter() - t0

    except Exception as exc:
        logger.error(f"  [{site_id}] Exception: {exc}")
        return site_id, "error", time.perf_counter() - t0


def cmd_rebuild_plots(args):
    """Entry point for the rebuild_plots sub-command."""
    import argparse as _argparse
    from usgs_dashboard.components.viz_manager import get_visualization_manager
    from usgs_dashboard.data import plot_cache_manager

    dm = _get_data_manager()
    vm = get_visualization_manager()

    # Filter to forecast stations: --all-forecasts for every station with one,
    # --nwrfc for the resid_cast_stations.json set, otherwise the NWRFC-crosswalk union.
    if args.site:
        site_ids = [args.site]
    else:
        _sel_args = _argparse.Namespace(
            site=None,
            all_stations=False,
            active=False,
            all_forecasts=args.all_forecasts,
            nwrfc=args.nwrfc,
            forecast=not (args.nwrfc or args.all_forecasts),
        )
        site_ids = _build_station_list(_sel_args, dm)

    if not site_ids:
        logger.error("No stations to process — exiting.")
        sys.exit(1)

    logger.info(
        f"\nPlot cache dir    : {plot_cache_manager.PLOT_CACHE_DIR}\n"
        f"Stations selected : {len(site_ids)}\n"
        f"Workers           : {args.workers}\n"
        f"Force rebuild     : {args.force}\n"
        f"Dry run           : {args.dry_run}\n"
    )

    if args.dry_run:
        print(f"\n{'─'*60}")
        print(f"DRY RUN — would process {len(site_ids)} station(s):\n")
        for sid in site_ids:
            cached = plot_cache_manager.exists(sid)
            action = "skip (cached)" if cached and not args.force else "rebuild"
            print(f"  {sid:<15}  {action}")
        print(f"{'─'*60}\n")
        return

    os.makedirs(plot_cache_manager.PLOT_CACHE_DIR, exist_ok=True)

    counters = {"rebuilt": 0, "skipped": 0, "no_data": 0, "error": 0}
    total = len(site_ids)
    start_time = time.perf_counter()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(_rebuild_plot_one, sid, dm, vm, args.force): sid
            for sid in site_ids
        }
        for i, future in enumerate(as_completed(futures), start=1):
            site_id, status, elapsed = future.result()
            counters[status] += 1
            icon = {"rebuilt": "✅", "skipped": "⏭️ ", "no_data": "⚠️ ", "error": "❌"}[status]
            elapsed_str = f"{elapsed:.1f}s" if status != "skipped" else "—"
            print(
                f"  [{i:>4}/{total}]  {icon}  {site_id:<15}  {status:<8}  {elapsed_str}",
                flush=True,
            )

    wall = time.perf_counter() - start_time
    print(f"\n{'─'*60}")
    print(
        f"Done in {wall:.1f}s  |  "
        f"rebuilt={counters['rebuilt']}  "
        f"skipped={counters['skipped']}  "
        f"no_data={counters['no_data']}  "
        f"errors={counters['error']}"
    )
    print(f"{'─'*60}\n")

    if counters["error"] > 0:
        sys.exit(1)


# ── Clear command ──────────────────────────────────────────────────────────────

def cmd_clear_stats(args):
    """Delete stats cache files."""
    cache_dir = Path(STATS_CACHE_DIR)

    if args.site:
        pattern = f"{args.site}_WY*.parquet"
        files = list(cache_dir.glob(pattern))
        if not files:
            print(f"No cache files found for site {args.site}.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
    else:
        files = list(cache_dir.glob("*_WY*.parquet"))
        if not files:
            print("No cache files found.")
            return
        confirm = input(f"Delete all {len(files)} cache file(s)? [y/N] ").strip().lower()
        if confirm != "y":
            print("Aborted.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
        print(f"\nRemoved {len(files)} file(s).")


def cmd_clear_plots(args):
    """Delete plot cache files."""
    from usgs_dashboard.data import plot_cache_manager

    cache_dir = Path(plot_cache_manager.PLOT_CACHE_DIR)

    if not cache_dir.exists():
        print("Plot cache directory does not exist — nothing to clear.")
        return

    if args.site:
        files = list(cache_dir.glob(f"{args.site}_WY*"))
        if not files:
            print(f"No plot cache files found for site {args.site}.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
    else:
        files = list(cache_dir.glob("*_WY*"))
        if not files:
            print("No plot cache files found.")
            return
        confirm = input(f"Delete all {len(files)} plot cache file(s)? [y/N] ").strip().lower()
        if confirm != "y":
            print("Aborted.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
        print(f"\nRemoved {len(files)} file(s).")


# ── rebuild_pngs helpers ──────────────────────────────────────────────────────

def _decode_binary_array(raw_val):
    """
    Decode a Plotly binary-encoded array (dict with 'bdata'/'dtype') into a list.
    Returns the original value unchanged if it is not a binary dict.
    """
    import base64, struct
    if not isinstance(raw_val, dict) or 'bdata' not in raw_val:
        return raw_val
    dtype = raw_val.get('dtype', 'f8')
    fmt_map = {'i1': 'b', 'u1': 'B', 'i2': 'h', 'u2': 'H',
               'i4': 'i', 'u4': 'I', 'i8': 'q', 'u8': 'Q',
               'f4': 'f', 'f8': 'd'}
    fmt = fmt_map.get(dtype, 'd')
    size = struct.calcsize(fmt)
    raw = base64.b64decode(raw_val['bdata'])
    n = len(raw) // size
    return struct.unpack(f'{n}{fmt}', raw[:n * size])


def _find_y_max_in_window(fig, x_min: int, x_max: int, include=None) -> float | None:
    """
    Scan traces and return the max y value where x falls within [x_min, x_max],
    or None when there is no value there. Zero is a value: a dry stream has flow data.
    ``include`` is an optional predicate choosing which traces count (default: all).
    x values are day-of-water-year integers (1–366).
    Handles both plain lists and Plotly binary-encoded arrays.
    """
    y_max = None
    for trace in fig.data:
        if include is not None and not include(trace):
            continue
        xs_raw = trace.x
        ys_raw = trace.y
        if xs_raw is None or ys_raw is None:
            continue
        try:
            xs = _decode_binary_array(xs_raw)
            ys = _decode_binary_array(ys_raw)
            for x_val, y_val in zip(xs, ys):
                if x_val is None or y_val is None:
                    continue
                try:
                    if x_min <= int(x_val) <= x_max:
                        value = float(y_val)
                        if value == value:  # not NaN
                            y_max = value if y_max is None else max(y_max, value)
                except (TypeError, ValueError):
                    continue
        except Exception:
            continue
    return y_max


# Hover PNG layout. The key sits in the top margin, two entries per row. Two rows
# always fit it: one entry per model (three at most) plus the dotted-line note.
_PNG_DAYS_BACK = 16      # covers the 14-day recent mean
_PNG_DAYS_AHEAD = 15     # covers the 14-day Mamba forecast
_PNG_TICK_DAYS = 5
_PNG_MIN_Y_CEILING_CFS = 1.0
_PNG_INK = "#14243A"
_PNG_KEY_NAME = "png_key"
_PNG_KEY_ROW_PX = 15
_PNG_TOP_MARGIN_PX = 8 + 2 * _PNG_KEY_ROW_PX


def _add_key_entry(fig, text: str, color: str, sample: str = "━") -> None:
    """Add one entry to the thumbnail's key, in the next free slot above the plot.

    The colour goes on the line sample only; the words stay in dark ink.
    """
    slot = sum(1 for a in fig.layout.annotations if a.name == _PNG_KEY_NAME)
    fig.add_annotation(
        name=_PNG_KEY_NAME,
        text=f'<span style="color:{color}">{sample}</span> {text}',
        xref="paper", yref="paper", x=0.5 * (slot % 2), y=1,
        yshift=_PNG_KEY_ROW_PX * (1 - slot // 2),
        xanchor="left", yanchor="bottom", showarrow=False,
        font=dict(size=10, color=_PNG_INK),
    )


def _sets_png_y_range(trace) -> bool:
    """True for the lines the thumbnail is about: observed, forecast and recent mean.

    The percentile bands and long-term mean/median are context. Sizing the axis to
    them squashed the forecasts onto the bottom edge.
    """
    from usgs_dashboard.data.png_cache_manager import FORECAST_META_KEY

    meta = trace.meta if isinstance(trace.meta, dict) else {}
    name = trace.name or ""
    return (FORECAST_META_KEY in meta or bool(meta.get("recent_performance"))
            or name == "Real-time Data"
            or (name.startswith("WY ") and name.endswith("(Current)")))


def _add_dated_nwrfc_forecast(fig, vm, dm, site_id: str) -> bool:
    """Draw the newest available NWRFC forecast on `fig`, with its issue date.

    Returns True if a forecast was drawn. The trace and the issue-date label are
    added **together**: a thumbnail cannot be re-overlaid at render time the way
    the interactive figure can (task B7), so the image is the only place its age
    can be shown. ``png_cache_manager.save`` refuses a figure that has one and
    not the other, so the two must never be able to drift apart.

    "Newest available" rather than "issued today": DataOps' only NWRFC pull runs
    at 02:30 PST, hours before NWRFC issues that Pacific day's forecasts, so no
    run is ever in the table for the current Pacific day and a strict rule drew
    nothing at all. The relaxation is safe because the label below states which
    day the drawn run is from.

    The trace itself comes from ``viz_manager._add_forecast_overlay`` -- the same
    drawer the interactive figure uses -- so the thumbnail's line is the line a
    click shows, and the key sample is coloured off the drawn trace rather than
    from a second copy of the palette.
    """
    from usgs_dashboard.data import png_cache_manager

    try:
        runs = _current_runs(dm.get_nwrfc_forecasts(site_id, num_runs=5, display_unit='cfs'))
    except Exception as exc:
        logger.warning(
            f"  [{site_id}] NWRFC fetch failed; thumbnail stays forecast-free: {exc}")
        return False

    run = png_cache_manager.select_newest_run(runs)
    if run is None:
        logger.debug(
            f"  [{site_id}] no NWRFC run with a readable issue date "
            f"({len(runs or [])} run(s) offered); hydrograph only")
        return False

    issue_date = png_cache_manager.pacific_issue_date(run.get('run_date'))
    if issue_date is None:
        # select_newest_run matched on this date, so it parses by
        # construction; kept as a guard because the label is not optional.
        logger.warning(f"  [{site_id}] selected run has no issue date; hydrograph only")
        return False

    n_before = len(fig.data)
    vm._add_forecast_overlay(fig, [run], unit='cfs')
    drawn = list(fig.data)[n_before:]
    if not drawn:
        logger.warning(
            f"  [{site_id}] NWRFC run {issue_date} produced no trace; hydrograph only")
        return False

    stamp = {png_cache_manager.FORECAST_META_KEY: {
        'issue_date': issue_date.isoformat(),
        'source': 'NWRFC',
    }}
    for trace in drawn:
        trace.meta = {**(trace.meta or {}), **stamp}
        trace.visible = True  # a PNG has no legend to un-hide a trace with

    # The Pacific calendar day the run was issued on, in the form save() checks for.
    _add_key_entry(fig, f"NWRFC · {issue_date.isoformat()}", drawn[0].line.color)
    return True


def _add_dated_mamba_median(fig, vm, dm, site_id: str) -> bool:
    """Draw the ECMWF-Mamba median (q50) on `fig`, with its issue date.

    Returns True if the median was drawn. Only the q50 line goes on a thumbnail:
    the quantile fan and the mean render when the point is clicked. The line
    comes from ``viz_manager._add_ensemble_overlay`` -- the drawer the
    interactive figure uses -- run on a scratch figure, so every guard there
    (no issue date, missing quantile, negative discharge) applies here and a
    refused run leaves nothing behind on `fig`.

    As with NWRFC, the trace and its issue-date label are added together:
    ``png_cache_manager.save`` refuses a forecast trace whose date is not on the
    image. An old run is still drawn, under its own date, until its last day has passed.
    """
    import plotly.graph_objects as go
    from usgs_dashboard.data import png_cache_manager

    try:
        runs = _current_runs(dm.get_ensemble_forecasts(site_id, display_unit='cfs'))
    except Exception as exc:
        logger.warning(
            f"  [{site_id}] ECMWF-Mamba fetch failed; thumbnail carries no median: {exc}")
        return False

    if not isinstance(runs, list) or not runs or not isinstance(runs[0], dict):
        return False

    entry = runs[0]
    issue_date = str(
        (entry.get('run') or {}).get('issue_date') or entry.get('run_date') or '')[:10]
    if not issue_date:
        return False

    try:
        scratch = vm._add_ensemble_overlay(go.Figure(), [entry], unit='cfs')
    except Exception as exc:
        logger.warning(
            f"  [{site_id}] ECMWF-Mamba overlay failed; thumbnail carries no median: {exc}")
        return False

    median = next(
        (t for t in (scratch.data if scratch is not None else [])
         if isinstance(t.name, str) and 'median q50' in t.name),
        None,
    )
    if median is None:
        logger.debug(f"  [{site_id}] ECMWF-Mamba run {issue_date} drew no median")
        return False

    median.meta = {**(median.meta or {}), png_cache_manager.FORECAST_META_KEY: {
        'issue_date': issue_date,
        'source': 'ECMWF-Mamba',
    }}
    median.visible = True  # a PNG has no legend to un-hide a trace with

    fig.add_trace(median)
    _add_key_entry(fig, f"ECMWF-Mamba median · {issue_date}", median.line.color)
    return True


def _add_dated_resid_cast_forecast(fig, vm, dm, site_id: str) -> bool:
    """Draw the newest ResidCast forecast on `fig`, with its issue date in the key.

    Returns True if a forecast was drawn. Same contract as the NWRFC function: trace
    and date arrive together, and any failure leaves `fig` untouched.
    """
    import plotly.graph_objects as go
    from usgs_dashboard.data import png_cache_manager

    try:
        run = png_cache_manager.select_newest_run(_current_runs(
            dm.get_resid_cast_forecasts(site_id, num_runs=5, display_unit='cfs')))
        if run is None:
            return False
        issue_date = png_cache_manager.pacific_issue_date(run.get('run_date')).isoformat()
        drawn = list(vm._add_resid_cast_overlay(go.Figure(), [run], unit='cfs').data)
    except Exception as exc:
        logger.warning(
            f"  [{site_id}] ResidCast failed; thumbnail carries no ResidCast: {exc}")
        return False
    if not drawn:
        return False

    for trace in drawn:
        trace.meta = {**(trace.meta or {}), png_cache_manager.FORECAST_META_KEY: {
            'issue_date': issue_date, 'source': 'ResidCast'}}
        trace.visible = True
        fig.add_trace(trace)
    _add_key_entry(fig, f"ResidCast · {issue_date}", drawn[0].line.color)
    return True


def _add_recent_means(fig, vm, dm, site_id: str) -> list[str]:
    """Draw each model's recent mean over the leads in common; return the models drawn.

    Lines only, never the min-max band. They sit on past dates, so they are not
    stamped as forecasts. Empty when USE_RECENT_VERIFICATION is off.
    """
    import plotly.graph_objects as go

    try:
        result = dm.get_recent_verification(site_id)
        scratch = vm.add_recent_performance_overlay(go.Figure(), result, unit='cfs')
        lines = [t for t in scratch.data if (t.meta or {}).get('kind') == 'line']
    except Exception as exc:
        logger.warning(
            f"  [{site_id}] recent means failed; thumbnail carries none: {exc}")
        return []

    for trace in lines:
        trace.marker.size = 4
        fig.add_trace(trace)
    return [t.meta['model'] for t in lines]


def _add_recent_mean_key(fig, models: list[str]) -> None:
    """Explain the dotted lines, naming any model that has no latest forecast on `fig`."""
    from usgs_dashboard.data.png_cache_manager import FORECAST_META_KEY
    from usgs_dashboard.utils import plot_theme
    from usgs_dashboard.utils.config import VERIFICATION_MODEL_NAMES

    if not models:
        return
    dated = {t.meta.get('model') for t in fig.data
             if isinstance(t.meta, dict) and FORECAST_META_KEY in t.meta}
    colors = plot_theme.verification_colors(False)
    for model in models:
        if model not in dated:
            _add_key_entry(fig, f"{VERIFICATION_MODEL_NAMES[model]} · recent mean only",
                           colors[model], sample="•••")
    _add_key_entry(fig, "dotted: recent mean, leads in common", "#4A5C73", sample="•••")


def _base_without_current_flow(site_id: str, dm, vm):
    """Historical bands for a gauge with no flow data this water year, else None.

    Many forecast stations are discontinued gauges, so rebuild_plots has nothing to cache
    for them. Never saved to the plot cache: the app would serve it on click in place of
    the period-of-record view these gauges fall back to.
    """
    import pandas as pd

    current = dm.get_current_year_data(site_id)
    if not (isinstance(current, pd.DataFrame) and current.empty):
        return None     # has data, so the missing JSON is rebuild_plots' to fix
    return vm.create_water_year_base(
        site_id=site_id, current_year_data=current,
        statistics=dm.get_flow_statistics(site_id), data_manager=dm)


def _rebuild_png_one(site_id: str, dm, vm,
                     force: bool) -> tuple[str, str, float, bool]:
    """
    Generate and cache a hover PNG for a single site from its JSON plot cache.

    The historical hydrograph comes from the JSON plot cache (which holds no
    forecast since B7). Every latest forecast the station has (NWRFC, ResidCast, the
    ECMWF-Mamba median) is fetched and drawn here with its issue date, plus each
    model's recent mean.

    Returns (site_id, status, elapsed_seconds, forecast_drawn).
    Status is one of: 'rebuilt', 'skipped', 'error', 'no_json'.
    ``forecast_drawn`` says whether a dated NWRFC trace made it onto the image,
    so the caller can report a pipeline that has quietly stopped carrying them.
    """
    import plotly.graph_objects as go
    from usgs_dashboard.data import plot_cache_manager
    from usgs_dashboard.data import png_cache_manager

    if not force and png_cache_manager.exists(site_id):
        return site_id, "skipped", 0.0, False

    t0 = time.perf_counter()
    try:
        from_cache = plot_cache_manager.exists(site_id)
        if from_cache:
            fig_dict, _ = plot_cache_manager.get(site_id)
            if fig_dict is None:
                return site_id, "error", time.perf_counter() - t0, False
            fig = go.Figure(fig_dict)
        else:
            fig = _base_without_current_flow(site_id, dm, vm)
            if fig is None:
                return site_id, "no_json", 0.0, False

        # Strip the interactive furniture first, so the issue-date label added
        # with the forecast below is not cleared along with it.
        #
        # Assigned directly rather than through update_layout: plotly 6 merges
        # list layout properties ELEMENT-WISE, so `update_layout(annotations=[])`
        # clears nothing and `update_layout(shapes=[filtered])` rewrites shape 0
        # from element 0 instead of replacing the list — measured on 6.5.2, a
        # two-shape figure came back as two copies of the survivor. A B7 cache
        # entry carries neither, so this was inert, but it did not do what it
        # said and this task now depends on it doing it.
        fig.layout.annotations = []
        fig.layout.updatemenus = []
        fig.layout.shapes = tuple(
            s for s in (fig.layout.shapes or [])
            if not (getattr(s, "type", None) == "line"
                    and getattr(s, "x0", None) == getattr(s, "x1", None))
        )

        # Each source is dated, or not drawn at all. Added before the axes are
        # clipped so the y-ceiling below is computed with them on the figure.
        forecast_drawn = _add_dated_nwrfc_forecast(fig, vm, dm, site_id)
        # The others are not counted in forecast_drawn, which reports on the
        # NWRFC pipeline.
        _add_dated_resid_cast_forecast(fig, vm, dm, site_id)
        _add_dated_mamba_median(fig, vm, dm, site_id)
        _add_recent_mean_key(fig, _add_recent_means(fig, vm, dm, site_id))
        if not from_cache and not any(
                isinstance(t.meta, dict) and png_cache_manager.FORECAST_META_KEY in t.meta
                for t in fig.data):
            return site_id, "no_json", time.perf_counter() - t0, False

        # Compute today as day-of-water-year (1=Oct 1 … 366=Sep 30).
        # The stored figure uses a linear integer x-axis, not dates.
        today = datetime.now()
        wy_start_year = today.year - 1 if today.month < 10 else today.year
        wy_start = datetime(wy_start_year, 10, 1)
        wy_end = datetime(wy_start_year + 1, 9, 30)
        wy_length = (wy_end - wy_start).days + 1  # 365 or 366 depending on leap year
        doy_today = (today - wy_start).days + 1
        doy_min = max(1, doy_today - _PNG_DAYS_BACK)
        doy_max = min(wy_length, doy_today + _PNG_DAYS_AHEAD)
        # Calendar dates, counted out from today so today is always labelled.
        tickvals = [d for d in range(doy_min, doy_max + 1)
                    if (d - doy_today) % _PNG_TICK_DAYS == 0]
        ticktext = [(wy_start + timedelta(days=d - 1)).strftime("%b %-d") for d in tickvals]

        y_max = _find_y_max_in_window(fig, doy_min, doy_max, include=_sets_png_y_range)
        if y_max is None:
            y_max = _find_y_max_in_window(fig, doy_min, doy_max)
        y_ceiling = max((y_max or 0.0) * 1.10, _PNG_MIN_Y_CEILING_CFS)

        fig.update_layout(
            xaxis=dict(
                range=[doy_min, doy_max],
                autorange=False,
                tickmode="array",
                tickvals=tickvals,
                ticktext=ticktext,
                title=dict(text="Date", font=dict(size=10, color="#444444")),
                rangeslider=dict(visible=False),
                showgrid=True,
                gridcolor="rgba(0,0,0,0.1)",
                color="#444444",
                tickfont=dict(color="#444444", size=10),
                linecolor="#cccccc",
            ),
            yaxis=dict(
                range=[0, y_ceiling],
                autorange=False,
                showgrid=True,
                gridcolor="rgba(0,0,0,0.1)",
                title=dict(text="Flow (cfs)", font=dict(size=10, color="#444444")),
                color="#444444",
                tickfont=dict(color="#444444", size=10),
                linecolor="#cccccc",
            ),
            showlegend=False,
            title=None,
            margin=dict(t=_PNG_TOP_MARGIN_PX, b=36, l=58, r=8),
            # Match the map hover-tooltip image box (462x268, see app.py
            # map-hover-tooltip-img). Rendering at the display size keeps the
            # native PNG aspect identical to the box so future rebuilds show
            # no stretch.
            height=268,
            width=462,
            plot_bgcolor="#ffffff",
            paper_bgcolor="#ffffff",
        )

        ok = png_cache_manager.save(site_id, fig)
        status = "rebuilt" if ok else "error"
        return site_id, status, time.perf_counter() - t0, bool(ok and forecast_drawn)

    except Exception as exc:
        logger.error(f"  [{site_id}] PNG generation failed: {exc}")
        return site_id, "error", time.perf_counter() - t0, False


def cmd_rebuild_pngs(args):
    """Entry point for the rebuild_pngs sub-command."""
    import argparse as _argparse
    from usgs_dashboard.components.viz_manager import get_visualization_manager
    from usgs_dashboard.data import plot_cache_manager
    from usgs_dashboard.data import png_cache_manager

    # Needed by every path now, not just --nwrfc: the thumbnail carries the
    # current Pacific day's NWRFC forecast, which has to be fetched per station.
    dm = _get_data_manager()
    vm = get_visualization_manager()

    if args.site:
        site_ids = [args.site]
    elif args.nwrfc or args.all_forecasts:
        # Explicit station set, so the nightly job is deterministic rather than
        # "whatever happens to be in the JSON cache". Stations without a JSON
        # plot cache report 'no_json' — run rebuild_plots with the same flag first.
        _sel_args = _argparse.Namespace(
            site=None,
            all_stations=False,
            active=False,
            all_forecasts=args.all_forecasts,
            nwrfc=args.nwrfc,
            forecast=False,
        )
        site_ids = _build_station_list(_sel_args, dm)
    else:
        site_ids = plot_cache_manager.list_cached()

    if not site_ids:
        logger.error("No stations selected — run rebuild_plots first, or pass --all-forecasts.")
        sys.exit(1)

    logger.info(
        f"\nPNG cache dir     : {png_cache_manager.PNG_CACHE_DIR}\n"
        f"Stations selected : {len(site_ids)}\n"
        f"Workers           : {args.workers}\n"
        f"Force rebuild     : {args.force}\n"
        f"Dry run           : {args.dry_run}\n"
    )

    if args.dry_run:
        print(f"\n{'─'*60}")
        print(f"DRY RUN — would process {len(site_ids)} station(s):\n")
        for sid in site_ids:
            cached = png_cache_manager.exists(sid)
            action = "skip (cached)" if cached and not args.force else "rebuild"
            print(f"  {sid:<15}  {action}")
        print(f"{'─'*60}\n")
        return

    os.makedirs(png_cache_manager.PNG_CACHE_DIR, exist_ok=True)

    counters = {"rebuilt": 0, "skipped": 0, "error": 0, "no_json": 0}
    with_forecast = 0
    total = len(site_ids)
    start_time = time.perf_counter()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_rebuild_png_one, sid, dm, vm, args.force): sid
                   for sid in site_ids}
        for i, future in enumerate(as_completed(futures), start=1):
            site_id, status, elapsed, forecast_drawn = future.result()
            counters[status] = counters.get(status, 0) + 1
            with_forecast += 1 if forecast_drawn else 0
            icon = {"rebuilt": "✅", "skipped": "⏭️ ", "error": "❌", "no_json": "⚠️ "}[status]
            elapsed_str = f"{elapsed:.1f}s" if status not in ("skipped", "no_json") else "—"
            fc = " +nwrfc" if forecast_drawn else ""
            print(
                f"  [{i:>4}/{total}]  {icon}  {site_id:<15}  {status:<8}  "
                f"{elapsed_str}{fc}",
                flush=True,
            )

    wall = time.perf_counter() - start_time
    print(f"\n{'─'*60}")
    print(
        f"Done in {wall:.1f}s  |  "
        f"rebuilt={counters['rebuilt']}  "
        f"skipped={counters['skipped']}  "
        f"no_json={counters['no_json']}  "
        f"errors={counters['error']}  "
        f"with_forecast={with_forecast}"
    )
    print(f"{'─'*60}\n")

    # A thumbnail pipeline that silently stops carrying forecasts is the whole
    # defect class this feature sits in, so say so rather than leaving a zero in
    # a counter nobody reads. With B9's "newest available run" rule a zero here
    # means the upstream NOAA_RFC pull has stopped, not merely that it runs
    # early -- under B8's "current Pacific day" rule this fired every night,
    # because DataOps pulls at 02:30 PST and NWRFC issues at ~07:30 PST, so
    # every pull lands the previous Pacific day. See the B8 and B9 reports.
    if counters["rebuilt"] and with_forecast == 0:
        logger.warning(
            "0 of %d rebuilt thumbnails carry an NWRFC forecast: no station "
            "offered a run with a readable issue date. Check that the upstream "
            "NOAA_RFC pull is still running.", counters["rebuilt"])

    if counters["error"] > 0:
        sys.exit(1)


def cmd_clear_pngs(args):
    """Delete PNG cache files."""
    from usgs_dashboard.data import png_cache_manager

    cache_dir = Path(png_cache_manager.PNG_CACHE_DIR)
    if not cache_dir.exists():
        print("PNG cache directory does not exist — nothing to clear.")
        return

    if args.site:
        files = list(cache_dir.glob(f"{args.site}_WY*.png"))
        if not files:
            print(f"No PNG cache files found for site {args.site}.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
    else:
        files = list(cache_dir.glob("*_WY*.png"))
        if not files:
            print("No PNG cache files found.")
            return
        confirm = input(f"Delete all {len(files)} PNG file(s)? [y/N] ").strip().lower()
        if confirm != "y":
            print("Aborted.")
            return
        for f in files:
            f.unlink()
            print(f"Deleted: {f.name}")
        print(f"\nRemoved {len(files)} file(s).")


# ── Argument parser ────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manage_cache.py",
        description="Stats cache management for USGS Streamflow Dashboard",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ── rebuild_stats ──────────────────────────────────────────────────────────
    rebuild = sub.add_parser(
        "rebuild_stats",
        help="Rebuild per-day-of-WY statistics cache",
    )

    group = rebuild.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--all-stations",
        action="store_true",
        help="All stations in the configured target states",
    )
    group.add_argument(
        "--active",
        action="store_true",
        help="Only stations classified as active (data in last 6 months)",
    )
    group.add_argument(
        "--forecast",
        action="store_true",
        help="Only stations with NWRFC or ResidCast ML forecast data",
    )
    group.add_argument(
        "--site",
        metavar="SITE_ID",
        help="Single USGS site ID (e.g. 14187500)",
    )

    rebuild.add_argument(
        "--workers",
        type=int,
        default=4,
        metavar="N",
        help="Parallel worker threads (default: 4)",
    )
    rebuild.add_argument(
        "--force",
        action="store_true",
        help="Rebuild even when a valid cache already exists",
    )
    rebuild.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen without fetching or writing anything",
    )

    # ── clear_stats ────────────────────────────────────────────────────────────
    clear = sub.add_parser(
        "clear_stats",
        help="Delete stats cache files",
    )
    clear.add_argument(
        "--site",
        metavar="SITE_ID",
        help="Clear only this site's cache (default: clear all)",
    )

    # ── rebuild_plots ──────────────────────────────────────────────────────────
    rebuild_plots = sub.add_parser(
        "rebuild_plots",
        help="Pre-render water-year plot figures for NWRFC forecast stations",
    )
    plots_group = rebuild_plots.add_mutually_exclusive_group()
    plots_group.add_argument(
        "--site",
        metavar="SITE_ID",
        help="Single USGS site ID (default: all NWRFC forecast stations)",
    )
    rebuild_plots.add_argument(
        "--workers",
        type=int,
        default=4,
        metavar="N",
        help="Parallel worker threads (default: 4)",
    )
    plots_group.add_argument(
        "--all-forecasts",
        action="store_true",
        help="Every station with a forecast from any source: NWRFC, ResidCast or "
             "ECMWF-Mamba (~650)",
    )
    plots_group.add_argument(
        "--nwrfc",
        action="store_true",
        help="Only stations in config/resid_cast_stations.json (~239) instead of "
             "the wider NWRFC-crosswalk union (~1186)",
    )
    rebuild_plots.add_argument(
        "--force",
        action="store_true",
        help="Rebuild even when a valid cache already exists",
    )
    rebuild_plots.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen without rendering or writing anything",
    )

    # ── clear_plots ────────────────────────────────────────────────────────────
    clear_plots = sub.add_parser(
        "clear_plots",
        help="Delete plot cache files",
    )
    clear_plots.add_argument(
        "--site",
        metavar="SITE_ID",
        help="Clear only this site's cache (default: clear all)",
    )

    # ── rebuild_pngs ───────────────────────────────────────────────────────────
    rebuild_pngs = sub.add_parser(
        "rebuild_pngs",
        help="Generate hover PNG thumbnails from existing JSON plot cache, plus "
             "every latest forecast the station has (dated on the image)",
    )
    pngs_group = rebuild_pngs.add_mutually_exclusive_group()
    pngs_group.add_argument(
        "--site", metavar="SITE_ID",
        help="Single USGS site ID (default: all JSON-cached stations)",
    )
    rebuild_pngs.add_argument(
        "--workers", type=int, default=4, metavar="N",
        help="Parallel worker threads (default: 4)",
    )
    pngs_group.add_argument(
        "--all-forecasts",
        action="store_true",
        help="Every station with a forecast from any source: NWRFC, ResidCast or "
             "ECMWF-Mamba (~650)",
    )
    pngs_group.add_argument("--nwrfc", action="store_true",
        help="Only stations in config/resid_cast_stations.json (~239) instead of "
             "every JSON-cached station")
    rebuild_pngs.add_argument("--force", action="store_true",
        help="Rebuild even when a valid PNG already exists")
    rebuild_pngs.add_argument("--dry-run", action="store_true",
        help="Print what would happen without writing anything")

    # ── clear_pngs ─────────────────────────────────────────────────────────────
    clear_pngs = sub.add_parser("clear_pngs", help="Delete PNG cache files")
    clear_pngs.add_argument("--site", metavar="SITE_ID",
        help="Clear only this site's PNG (default: clear all)")

    return parser


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = _build_parser()
    args = parser.parse_args()

    if args.command == "rebuild_stats":
        cmd_rebuild_stats(args)
    elif args.command == "clear_stats":
        cmd_clear_stats(args)
    elif args.command == "rebuild_plots":
        cmd_rebuild_plots(args)
    elif args.command == "clear_plots":
        cmd_clear_plots(args)
    elif args.command == "rebuild_pngs":
        cmd_rebuild_pngs(args)
    elif args.command == "clear_pngs":
        cmd_clear_pngs(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
