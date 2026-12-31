# PNG Hover Tooltip Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pre-generate per-station PNG thumbnails (±45 days, y-clipped to data) and display them as `dcc.Tooltip` overlays when hovering over station dots on the map.

**Architecture:** A new `png_cache_manager.py` mirrors `plot_cache_manager.py` and handles PNG path logic. A new `rebuild_pngs` command in `manage_cache.py` loads each station's existing JSON figure, clips axes, and writes a PNG via kaleido. A Flask route serves PNGs; a single server-side callback wires `gauge-map` hoverData → `dcc.Tooltip` show/bbox/img-src. A nightly cron job keeps the cache fresh. The debug overlay added in the previous session is removed first.

**Tech Stack:** Python 3.12, Plotly/kaleido (PNG export), Dash `dcc.Tooltip`, Flask (static route), systemd cron

---

## File Map

| Action | File | Responsibility |
|--------|------|----------------|
| Remove | debug lines in `app.py` | Clean up temporary debug overlay |
| Create | `usgs_dashboard/data/png_cache_manager.py` | PNG path helpers: `exists`, `get_path`, `save`, `list_cached`, `invalidate` |
| Modify | `manage_cache.py` | Add `rebuild_pngs` + `clear_pngs` sub-commands |
| Modify | `app.py` | Flask `/plot-png/<site_id>` route, `dcc.Tooltip` in layout, hover callback |
| Modify | `requirements.txt` | Add `kaleido>=1.0.0` |
| Modify | `.gitignore` | Add `data/png_cache/` |
| Create | `tests/test_png_cache_manager.py` | Unit tests for png_cache_manager |

---

## Task 1: Remove debug overlay

**Files:**
- Modify: `app.py`

- [ ] **Step 1: Remove the three debug lines added in the previous session**

In `app.py`, remove these three lines (they are consecutive, around line 960):

```python
    dcc.Store(id='map-hover-debug-store', data=None),
    html.Pre(id='map-hover-debug-out', style={'position':'fixed','bottom':'10px','left':'10px','zIndex':9999,'background':'rgba(0,0,0,0.8)','color':'lime','fontSize':'11px','maxWidth':'500px','maxHeight':'200px','overflow':'auto','padding':'6px','display':'block'}),
```

And remove the debug callback near the bottom of app.py (before `if __name__ == '__main__':`):

```python
# DEBUG: capture raw map hoverData to verify bbox presence — remove after testing
@app.callback(
    Output('map-hover-debug-out', 'children'),
    Input('gauge-map', 'hoverData'),
    prevent_initial_call=True,
)
def _debug_map_hover(hover_data):
    import json
    if not hover_data:
        return 'no hoverData'
    pt = hover_data['points'][0] if hover_data.get('points') else {}
    keys = list(pt.keys())
    bbox = pt.get('bbox', 'MISSING')
    customdata = pt.get('customdata', 'MISSING')
    return json.dumps({'keys': keys, 'bbox': bbox, 'customdata_0': customdata[0] if isinstance(customdata, list) else customdata}, indent=2)
```

- [ ] **Step 2: Commit**

```bash
git add app.py
git commit -m "chore: remove temporary map hoverData debug overlay"
```

---

## Task 2: `png_cache_manager.py`

**Files:**
- Create: `usgs_dashboard/data/png_cache_manager.py`
- Create: `tests/test_png_cache_manager.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_png_cache_manager.py`:

```python
"""Tests for PNG cache manager."""
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest


@pytest.fixture
def tmp_png_dir(tmp_path):
    """Patch PNG_CACHE_DIR to a temp directory."""
    with patch("usgs_dashboard.data.png_cache_manager.PNG_CACHE_DIR", str(tmp_path)):
        yield tmp_path


def test_exists_returns_false_when_no_file(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import exists
    assert exists("12345678") is False


def test_get_path_returns_correct_path(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import get_path, _current_water_year
    wy = _current_water_year()
    path = get_path("12345678")
    assert path == tmp_png_dir / f"12345678_WY{wy}.png"


def test_exists_returns_true_after_file_created(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import exists, get_path
    get_path("12345678").touch()
    assert exists("12345678") is True


def test_invalidate_removes_file(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import exists, get_path, invalidate
    get_path("12345678").touch()
    assert exists("12345678") is True
    invalidate("12345678")
    assert exists("12345678") is False


def test_list_cached_returns_site_ids(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import list_cached, get_path, _current_water_year
    wy = _current_water_year()
    (tmp_png_dir / f"12345678_WY{wy}.png").touch()
    (tmp_png_dir / f"99887766_WY{wy}.png").touch()
    result = list_cached()
    assert set(result) == {"12345678", "99887766"}


def test_list_cached_ignores_stale_water_year(tmp_png_dir):
    from usgs_dashboard.data.png_cache_manager import list_cached, _current_water_year
    stale_wy = _current_water_year() - 1
    (tmp_png_dir / f"12345678_WY{stale_wy}.png").touch()
    assert list_cached() == []
```

- [ ] **Step 2: Run tests — expect failures**

```bash
cd /home/geoskimoto/projects/usgs-streamflow-dashboard
pytest tests/test_png_cache_manager.py -v
```

Expected: `ModuleNotFoundError` — `png_cache_manager` does not exist yet.

- [ ] **Step 3: Implement `png_cache_manager.py`**

Create `usgs_dashboard/data/png_cache_manager.py`:

```python
"""
PNG cache manager for hover-tooltip water-year plot thumbnails.

Cache key:  data/png_cache/<site_id>_WY<year>.png
Validity:   Until explicitly invalidated or Oct 1 (new water year).
"""

import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path

import plotly.graph_objects as go

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PNG_CACHE_DIR = str(_REPO_ROOT / "data" / "png_cache")
_WATER_YEAR_START = 10  # October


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


def save(site_id: str, figure: go.Figure) -> bool:
    """
    Write figure to PNG atomically via temp file.
    Figure should already have axes clipped before calling this.
    Returns True on success, False on failure.
    """
    os.makedirs(PNG_CACHE_DIR, exist_ok=True)
    out_path = get_path(site_id)
    dir_ = str(out_path.parent)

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
```

- [ ] **Step 4: Run tests — expect pass**

```bash
pytest tests/test_png_cache_manager.py -v
```

Expected: all 6 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add usgs_dashboard/data/png_cache_manager.py tests/test_png_cache_manager.py
git commit -m "feat: add PNG cache manager with path helpers and unit tests"
```

---

## Task 3: `rebuild_pngs` command in `manage_cache.py`

**Files:**
- Modify: `manage_cache.py`

This task adds `rebuild_pngs` and `clear_pngs` sub-commands. The PNG is generated by loading the existing JSON figure from `plot_cache_manager`, clipping the x-axis to ±45 days around today and the y-axis to the data max in that window, then writing via kaleido.

- [ ] **Step 1: Add imports and helpers at the top of `manage_cache.py`** (after the existing imports block, before `_get_data_manager`):

```python
# ── PNG helpers (added below existing imports) ────────────────────────────────
from datetime import timedelta
```

- [ ] **Step 2: Add `_find_y_max_in_window` and `_rebuild_png_one` functions** — insert after `cmd_clear_plots` and before `_build_parser`:

```python
# ── rebuild_pngs helpers ──────────────────────────────────────────────────────

def _find_y_max_in_window(fig, x_min_str: str, x_max_str: str) -> float:
    """
    Scan all traces in fig and return the maximum y value whose x falls
    within [x_min_str, x_max_str] (ISO date strings). Returns 0.0 if no
    data is found in the window.
    """
    import pandas as pd

    x_min_dt = pd.to_datetime(x_min_str)
    x_max_dt = pd.to_datetime(x_max_str)
    y_max = 0.0

    for trace in fig.data:
        xs = getattr(trace, "x", None)
        ys = getattr(trace, "y", None)
        if xs is None or ys is None:
            continue
        try:
            for x_val, y_val in zip(xs, ys):
                if x_val is None or y_val is None:
                    continue
                try:
                    x_dt = pd.to_datetime(x_val)
                except Exception:
                    continue
                if x_min_dt <= x_dt <= x_max_dt:
                    try:
                        y_max = max(y_max, float(y_val))
                    except (TypeError, ValueError):
                        pass
        except Exception:
            continue

    return y_max


def _rebuild_png_one(site_id: str, force: bool) -> tuple[str, str, float]:
    """
    Generate and cache a hover PNG for a single site from its JSON plot cache.

    Loads the existing JSON figure, clips x-axis to ±45 days around today,
    clips y-axis to max(data in window) * 1.10, strips chrome, writes PNG.

    Returns (site_id, status, elapsed_seconds).
    Status is one of: 'rebuilt', 'skipped', 'error', 'no_json'.
    """
    import plotly.graph_objects as go
    from usgs_dashboard.data import plot_cache_manager
    from usgs_dashboard.data import png_cache_manager

    if not force and png_cache_manager.exists(site_id):
        return site_id, "skipped", 0.0

    if not plot_cache_manager.exists(site_id):
        return site_id, "no_json", 0.0

    t0 = time.perf_counter()
    try:
        fig_dict, _ = plot_cache_manager.get(site_id)
        if fig_dict is None:
            return site_id, "error", time.perf_counter() - t0

        fig = go.Figure(fig_dict)

        today = datetime.now()
        x_min = (today - timedelta(days=45)).strftime("%Y-%m-%d")
        x_max = (today + timedelta(days=45)).strftime("%Y-%m-%d")

        y_max = _find_y_max_in_window(fig, x_min, x_max)
        y_ceiling = max(y_max * 1.10, 10.0)  # avoid zero range on dry stations

        fig.update_layout(
            xaxis=dict(
                range=[x_min, x_max],
                rangeslider=dict(visible=False),
                showgrid=True,
                gridcolor="rgba(128,128,128,0.2)",
            ),
            yaxis=dict(
                range=[0, y_ceiling],
                showgrid=True,
                gridcolor="rgba(128,128,128,0.2)",
                title=dict(text="Flow (cfs)", font=dict(size=10)),
            ),
            showlegend=False,
            title=None,
            margin=dict(t=8, b=36, l=58, r=8),
            height=220,
            width=400,
            updatemenus=[],
            annotations=[],
            shapes=[
                s for s in (fig.layout.shapes or [])
                if not (getattr(s, "type", None) == "line" and getattr(s, "x0", None) == getattr(s, "x1", None))
            ],
            plot_bgcolor="white",
            paper_bgcolor="white",
        )

        ok = png_cache_manager.save(site_id, fig)
        status = "rebuilt" if ok else "error"
        return site_id, status, time.perf_counter() - t0

    except Exception as exc:
        logger.error(f"  [{site_id}] PNG generation failed: {exc}")
        return site_id, "error", time.perf_counter() - t0


def cmd_rebuild_pngs(args):
    """Entry point for the rebuild_pngs sub-command."""
    from usgs_dashboard.data import plot_cache_manager
    from usgs_dashboard.data import png_cache_manager

    if args.site:
        site_ids = [args.site]
    else:
        # Default: all stations that have a JSON plot cache
        site_ids = plot_cache_manager.list_cached()

    if not site_ids:
        logger.error("No stations with JSON plot cache found — run rebuild_plots first.")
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
    total = len(site_ids)
    start_time = time.perf_counter()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_rebuild_png_one, sid, args.force): sid for sid in site_ids}
        for i, future in enumerate(as_completed(futures), start=1):
            site_id, status, elapsed = future.result()
            counters[status] = counters.get(status, 0) + 1
            icon = {"rebuilt": "✅", "skipped": "⏭️ ", "error": "❌", "no_json": "⚠️ "}[status]
            elapsed_str = f"{elapsed:.1f}s" if status not in ("skipped", "no_json") else "—"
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
        f"no_json={counters['no_json']}  "
        f"errors={counters['error']}"
    )
    print(f"{'─'*60}\n")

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
```

- [ ] **Step 3: Register the new commands in `_build_parser`** — inside `_build_parser()`, after the `clear_plots` sub-parser block and before `return parser`:

```python
    # ── rebuild_pngs ───────────────────────────────────────────────────────────
    rebuild_pngs = sub.add_parser(
        "rebuild_pngs",
        help="Generate hover PNG thumbnails from existing JSON plot cache",
    )
    rebuild_pngs.add_argument(
        "--site",
        metavar="SITE_ID",
        help="Single USGS site ID (default: all JSON-cached stations)",
    )
    rebuild_pngs.add_argument(
        "--workers", type=int, default=4, metavar="N",
        help="Parallel worker threads (default: 4)",
    )
    rebuild_pngs.add_argument("--force", action="store_true",
        help="Rebuild even when a valid PNG already exists")
    rebuild_pngs.add_argument("--dry-run", action="store_true",
        help="Print what would happen without writing anything")

    # ── clear_pngs ─────────────────────────────────────────────────────────────
    clear_pngs = sub.add_parser("clear_pngs", help="Delete PNG cache files")
    clear_pngs.add_argument("--site", metavar="SITE_ID",
        help="Clear only this site's PNG (default: clear all)")
```

- [ ] **Step 4: Register commands in `main()`** — add two `elif` branches after the `clear_plots` branch:

```python
    elif args.command == "rebuild_pngs":
        cmd_rebuild_pngs(args)
    elif args.command == "clear_pngs":
        cmd_clear_pngs(args)
```

- [ ] **Step 5: Add `from datetime import timedelta` to the existing imports block** (it's already imported as `datetime` but `timedelta` is needed):

The existing import at the top is `from datetime import datetime`. Change it to:

```python
from datetime import datetime, timedelta
```

- [ ] **Step 6: Smoke-test with a single station dry-run**

```bash
cd /home/geoskimoto/projects/usgs-streamflow-dashboard
python manage_cache.py rebuild_pngs --site 12465000 --dry-run
```

Expected output: shows `12465000  rebuild` (or `skip (cached)` if already built).

- [ ] **Step 7: Generate one real PNG to confirm kaleido works**

```bash
python manage_cache.py rebuild_pngs --site 12465000 --force
```

Expected: `✅  12465000        rebuilt    X.Xs` and file exists at `data/png_cache/12465000_WY2026.png`.

Verify file size is reasonable (40–150 KB):
```bash
ls -lh data/png_cache/12465000_WY2026.png
```

- [ ] **Step 8: Commit**

```bash
git add manage_cache.py
git commit -m "feat: add rebuild_pngs and clear_pngs commands to manage_cache.py"
```

---

## Task 4: Flask route, `dcc.Tooltip`, and hover callback in `app.py`

**Files:**
- Modify: `app.py`

### 4a — Flask route

- [ ] **Step 1: Add the PNG static route** — add this block immediately after the `import flask` line near the top of app.py (around line 19), or place it after the `app.server` is available (after the `app = dash.Dash(...)` block). The correct placement is **after** the Dash app is created. Find the line `app = dash.Dash(...)` and its closing `)`, then add:

```python
# Serve pre-generated hover PNG thumbnails
import mimetypes as _mimetypes
from usgs_dashboard.data import png_cache_manager as _png_cache_mgr

@app.server.route("/plot-png/<site_id>")
def serve_plot_png(site_id):
    """Serve a pre-generated hover PNG for the given site."""
    # Sanitise: only allow alphanumeric + common USGS ID characters
    import re
    if not re.match(r'^[A-Za-z0-9_\-]+$', site_id):
        return flask.abort(400)
    png_path = _png_cache_mgr.get_path(site_id)
    if not png_path.is_file():
        return flask.abort(404)
    return flask.send_file(str(png_path), mimetype="image/png")
```

### 4b — Layout: add `dcc.Tooltip`

- [ ] **Step 2: Find the `dcc.Store(id='hover-data-store')` line** (around line 959 after Task 1 cleanup) and add `dcc.Tooltip` immediately after the stores block, before the `dcc.Interval` lines:

```python
    dcc.Tooltip(
        id='map-hover-tooltip',
        children=html.Img(
            id='map-hover-tooltip-img',
            src='',
            style={
                'width': '400px',
                'height': '220px',
                'display': 'block',
                'borderRadius': '6px',
            }
        ),
        show=False,
        direction='bottom',
        background_color='rgba(255,255,255,0.97)',
        border_color='#cccccc',
        zindex=9000,
    ),
```

### 4c — Hover callback

- [ ] **Step 3: Add the hover callback** — place it near the other map callbacks (after `update_map_with_simplified_filters`). This is a lightweight callback: it only reads hoverData, checks if a PNG exists, and updates three outputs.

```python
@app.callback(
    Output('map-hover-tooltip', 'show'),
    Output('map-hover-tooltip', 'bbox'),
    Output('map-hover-tooltip-img', 'src'),
    Input('gauge-map', 'hoverData'),
    prevent_initial_call=True,
)
def show_map_hover_tooltip(hover_data):
    """Show pre-generated PNG tooltip when hovering over a station on the map."""
    from usgs_dashboard.data import png_cache_manager as _png_mgr

    if not hover_data or not hover_data.get('points'):
        return False, no_update, no_update

    pt = hover_data['points'][0]
    bbox = pt.get('bbox')
    customdata = pt.get('customdata')

    if not bbox or not customdata:
        return False, no_update, no_update

    site_id = str(customdata[0]) if customdata else None
    if not site_id or not _png_mgr.exists(site_id):
        return False, no_update, no_update

    return True, bbox, f"/plot-png/{site_id}"
```

- [ ] **Step 4: Start the dev server and verify manually**

```bash
python app.py
```

Open `http://localhost:8050`. Hover over a station dot. The PNG thumbnail should appear near the cursor. If no PNGs exist locally yet, hover will show nothing (graceful — `exists()` returns False → `show=False`).

- [ ] **Step 5: Commit**

```bash
git add app.py
git commit -m "feat: add PNG hover tooltip — Flask route, dcc.Tooltip, hover callback"
```

---

## Task 5: `requirements.txt` and `.gitignore`

**Files:**
- Modify: `requirements.txt`
- Modify: `.gitignore`

- [ ] **Step 1: Add kaleido to requirements.txt** — add after the `diskcache` line:

```
kaleido>=1.0.0
```

- [ ] **Step 2: Add png_cache to .gitignore** — add after the `data/plot_cache/` line:

```
# PNG hover cache (pre-rendered thumbnails; environment-specific, never commit)
data/png_cache/
```

- [ ] **Step 3: Commit**

```bash
git add requirements.txt .gitignore
git commit -m "chore: add kaleido to requirements, gitignore data/png_cache/"
```

---

## Task 6: Deploy and generate initial PNG cache

- [ ] **Step 1: Push all commits**

```bash
git push
```

- [ ] **Step 2: Pull and install requirements in prod**

```bash
cd /home/streamflowdash/htdocs/streamflow-dashboard.3rdplaces.io
sudo -u streamflowdash git pull
sudo -u streamflowdash .venv/bin/pip install -r requirements.txt -q
```

- [ ] **Step 3: Restart the service**

```bash
sudo systemctl restart streamflow-dashboard.service
```

- [ ] **Step 4: Generate all PNG thumbnails in prod** (kaleido is single-threaded for safety; 4 workers is fine):

```bash
cd /home/streamflowdash/htdocs/streamflow-dashboard.3rdplaces.io
sudo -u streamflowdash .venv/bin/python manage_cache.py rebuild_pngs --workers 4
```

Expected: ~550 PNGs generated. Check a sample:

```bash
ls -lh data/png_cache/ | head -5
ls data/png_cache/ | wc -l
```

- [ ] **Step 5: Verify the Flask route is live**

```bash
curl -I https://streamflow-dashboard.3rdplaces.io/plot-png/12465000
```

Expected: `HTTP/2 200` with `content-type: image/png`.

- [ ] **Step 6: Verify tooltip in browser**

Open `https://streamflow-dashboard.3rdplaces.io`. Hover over a colored station dot. The water year PNG should appear as a tooltip near the cursor within ~50ms.

---

## Task 7: Schedule nightly PNG regeneration

- [ ] **Step 1: Add a cron job for the `streamflowdash` user** to regenerate PNGs at 3:00 AM daily (after plot JSON cache regeneration which runs at 2:00 AM — verify that schedule first):

```bash
sudo crontab -u streamflowdash -l
```

- [ ] **Step 2: Add the PNG rebuild cron entry**

```bash
sudo crontab -u streamflowdash -e
```

Add this line:

```
0 3 * * * cd /home/streamflowdash/htdocs/streamflow-dashboard.3rdplaces.io && .venv/bin/python manage_cache.py rebuild_pngs --force >> /home/streamflowdash/logs/png_cache.log 2>&1
```

- [ ] **Step 3: Create the log directory if it doesn't exist**

```bash
sudo -u streamflowdash mkdir -p /home/streamflowdash/logs
```

- [ ] **Step 4: Verify cron is registered**

```bash
sudo crontab -u streamflowdash -l
```

Expected: the PNG rebuild line is present alongside any existing entries.

---

## Self-Review Checklist

- **Spec coverage:**
  - ✅ Schedule PNG creation — Task 3 (manage_cache rebuild_pngs) + Task 7 (cron)
  - ✅ Static PNG files per station — Task 2 (png_cache_manager) + Task 3 (generator)
  - ✅ ±1.5 month (45 day) x-window — `_rebuild_png_one` in Task 3
  - ✅ y-axis clipped to data max in window × 1.10 — `_find_y_max_in_window` + `y_ceiling` in Task 3
  - ✅ Tooltip on map hover, near the point — `dcc.Tooltip` + bbox in Task 4
  - ✅ No separate container/panel — `dcc.Tooltip` renders inline near cursor
  - ✅ Use dash.plotly.com/dash-core-components/tooltip API — Task 4 uses `dcc.Tooltip` with `show`, `bbox`, `direction`
  - ✅ Click still renders interactive Plotly JSON figure — unchanged, no existing code modified
  - ✅ Debug overlay removed — Task 1
  - ✅ kaleido installed + in requirements — Task 5

- **Type consistency:** `site_id` is a `str` throughout. `get_path()` returns `Path`. `exists()` returns `bool`. `save()` returns `bool`. All consistent across tasks.

- **No placeholders:** All code blocks are complete and executable.
