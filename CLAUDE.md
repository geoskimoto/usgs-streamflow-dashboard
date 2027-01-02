# USGS Streamflow Dashboard — Project CLAUDE.md

## What This Is
A Plotly Dash dashboard visualizing USGS streamflow data for the Pacific Northwest and western US. It fetches station data and discharge observations from a private REST API (StreamflowOps/DataOps) and renders interactive maps and water-year overlay plots.

- **Live URL:** `dashboard.streamflows.org`
- **Local dev:** `python app.py` → `http://localhost:8050`
- **Primary language:** Python 3.12
- **Framework:** Plotly Dash + Dash Bootstrap Components

---

## Architecture at a Glance

```
app.py  (Dash app, callbacks, layout)
manage_cache.py  (CLI for rebuilding/clearing the stats cache)
assets/
  ├─ theme.css        ← design tokens (light/dark), Bootstrap variable mapping, top bar, rail, panel, hover card
  ├─ spinner.css      ← hydrology wave loading spinner (colors from theme tokens)
  ├─ map_legend.js    ← click-to-toggle for the rail map legend
  ├─ hover_zoom.js    ← owns #map-hover-panel position/visibility
  └─ usgs_dashboard/
       ├─ data/data_manager.py          ← USGSDataManager (public API to callbacks)
       │     ├─ stats_cache_manager.py  ← parquet cache for per-day-of-WY statistics
       │     └─ dataops_adapter/        ← abstract data source (API / cache / PostgreSQL)
       │           └─ dataops_client/   ← HTTP client for StreamflowOps REST API
       ├─ components/
       │     ├─ map_component.py    ← Plotly scatter_map with percentile coloring
       │     ├─ viz_manager.py      ← orchestrates water-year plots
       │     └─ filter_panel.py     ← filter rail UI (flat sections)
       └─ utils/
             ├─ water_year_calculator.py  ← SINGLE SOURCE OF TRUTH for water-year logic
             ├─ water_year_datetime.py    ← Plotly-aware water-year datetime helpers
             ├─ plot_theme.py             ← Plotly light/dark templates (mirrors theme.css tokens)
             ├─ water_year_volume.py      ← pure cfs-days/kaf volume math, gap summary, cumulative bands
             └─ config.py                ← constants, colors, state list, etc.
data/
  └─ stats_cache/  ← parquet files: <site_id>_WY<year>.parquet (gitignored)
```

Key standalone file:
- `streamflow_analyzer.py` — large (31 k LOC) self-contained analysis library; used by viz_manager but with a fallback path.

---

## Data Flow (High Level)

1. On load, `app.py → USGSDataManager.load_regional_gauges()` calls the DataOps adapter.
2. The adapter hits the StreamflowOps REST API (or local cache / PostgreSQL depending on env).
3. Stations are enriched with CSV metadata and returned as a DataFrame.
4. Background thread refreshes percentile bands every 30 min. A 1s startup interval (max 10 fires) ensures colors appear within ~1s of page load rather than waiting for the 30s poll cycle.
5. Clicking a station triggers the **fast plot path** by default:
   - `get_current_year_data()` fetches only the current water year (~200 rows).
   - `get_flow_statistics()` loads pre-computed per-day-of-WY stats from `data/stats_cache/` (parquet). On cache miss, fetches full history, computes stats, and writes the cache.
   - `viz_manager.create_fast_water_year_plot()` renders current year + percentile bands + forecasts with no historical year trace loop.
6. The **Water Year Volume** card (observed only) renders after the period-of-record button: `data_manager.get_water_year_volume()` (5-min per-site cache, cfs-days) -> `viz_manager.create_water_year_volume_plot()`. Cumulative/Daily and kaf/cfs-days are card-local toggles, independent of cfs/cms. See `DISPLAY_BEHAVIOR_SPEC.md` and `docs/superpowers/plans/2026-11-20-water-year-volume-plot.md`.
7. "Last 30 Years" / "Full Period of Record" buttons trigger the full history path: `get_streamflow_data()` → `create_streamflow_plot()` with `history_mode='30yr'` or `'all'`.

---

## UI Layout and Theming (map-first redesign)

Layout: sticky top bar (brand, flow-date picker, filters toggle, theme toggle, About) → filter rail
(left, collapsible) → map stage (fit-to-window) with a collapsible **detail panel** on the right (gauge info,
history buttons, water-year plot, period-of-record analysis). Below 1200px the panel stacks under the map.
Design reference: `Documentation/design/map-first-mock.html`; plan and decisions: `Documentation/MAP_FIRST_REDESIGN_PLAN.md`.

- **Theming:** light is the default; dark is `body.dark-mode`, toggled by the clientside callback behind `#dark-mode-btn`,
  which also writes `dark-mode-store` (read by the map and plot callbacks). Colors come from tokens in `assets/theme.css`;
  never hard-code a color in a component. Figure colors live in `utils/plot_theme.py` — change both files together.
- **Icons:** CSS-mask helper `_icon()` / `.ui-icon-*`. Do not name a class `.icon` (collides with Plotly's modebar `svg.icon`).
- **Map legend:** drawn in the rail by a clientside callback from the figure's traces; the Plotly legend is off.
  Map shows 5 flow-vs-normal classes (see `DISPLAY_BEHAVIOR_SPEC.md` §2).
- **Flood mode:** "Color gauges by: Flood status" shows NOAA's own flood category (`DISPLAY_BEHAVIOR_SPEC.md` §2; plan
  `docs/superpowers/plans/2027-01-01-flood-map-mode.md`). `data/nwps_client.py` (one public request, 15 min, background thread) →
  `data_manager.get_flood_status()` → `utils/flood_status.py` (pure) → `map_component`. Missing or old data must never become
  "No flooding". `config/nwps_gauges.json` ties USGS ids to NOAA gauges; rebuild it with `scripts/build_nwps_gauge_map.py`
  (under a minute with a details cache) when stations are added. It accepts a pair only within 2 km.
- **Flood levels on plots:** `data_manager.get_flood_levels()` reads one gauge's levels and rating curve when it is selected
  (about 0.1 s, 3 s at most, kept 24 h in memory) → `utils/flood_levels.py` (pure) → `viz_manager.add_flood_levels()` and
  `components/flood_panel.py`. Call `add_flood_levels` last: it reads the figure's height. Figures restored from the plot cache
  can hold packed arrays (`{'bdata', 'dtype'}`), not lists. Plan: `docs/superpowers/plans/2027-01-01-flood-levels-on-plots.md`.
- **Hover card:** deliberately a light card in both themes (the pre-rendered hover PNGs use the light plot theme). Do not add a
  callback that writes `#map-hover-panel`'s `style` (see `hover_zoom.js`).
- **Callback ids are stable:** the redesign moved components without renaming them. `tests/test_layout_ids.py` guards the
  required ids and that every callback target exists in the layout.
- **Public notice and About:** `components/about.py` builds the fixed notice bar and the About dialog (sources, licences, problem
  reports); the wording lives in `utils/config.py`. There is no Admin page any more. Plots with ResidCast or ECMWF-Mamba carry an
  "experimental" line. Plan: `docs/superpowers/plans/2027-01-02-public-dashboard.md`.
- **The gauge list stays on the server:** `gauges-store` holds only `{'count': n}`. Callbacks that need the records start with
  `gauges_data = gauge_list(gauges_data)`. Never put the list back in a store: each visit then uploads about 42 MB.
- **Ended forecasts are not drawn:** `USGSDataManager.current_runs()` drops runs whose last date has passed (Pacific day), in the
  plots and in the hover images. Tests need relative dates or a fixed clock, or their forecasts end.
- **More than one process:** the service is meant to run 3 gunicorn workers, without threads (the map and plot objects hold the current
  gauge) and without `--preload` (it would stop the background refresh). Nothing may rely on memory shared between requests.
- **Local visual checks:** the app sits behind SSO, so run it locally with the auth check stubbed (do not commit that stub).

---

## Station URLs

- `/?site=<site_id>` — map view with that gauge selected (map clicks rewrite the address bar to this via `history.replaceState`, so the URL is always shareable).
- `/station/<site_id>` — station page: same detail panel, full width; map and filter rail hidden by the `body.station-page` class (set by a clientside callback; CSS in `assets/theme.css`). Unknown ids show a "not found" alert.
- Helpers live in `usgs_dashboard/utils/station_url.py`; `app.py` has `build_gauge_selection`, `url_selection_outputs` and the `select_gauge_from_url` callback. A refreshed gauge list never overrides a click — the URL only wins when the URL itself changed or nothing is selected yet.
- The station page reuses the map view's component ids (so all plot callbacks work unchanged); the map still loads underneath, hidden.

---

## Environment Variables

All secrets go in `.env` (see `.env.example`). Key vars:

| Variable | Purpose |
|---|---|
| `USE_DATAOPS_API` | `true` = REST API, `false` = direct PostgreSQL |
| `DATAOPS_API_URL` | StreamflowOps base URL |
| `DATAOPS_API_TOKEN` | Bearer token for API auth |
| `DATAOPS_CACHE_ENABLED` | Enable local disk cache |
| `DATAOPS_CACHE_TTL` | Cache TTL in seconds (default 300) |
| `DB_HOST/PORT/NAME/USER/PASSWORD` | Direct PostgreSQL credentials |
| `DEBUG_MODE` | Enable Dash debug mode |

Never hardcode these. Never commit `.env`.

---

## Deployment

| Path | Purpose |
|---|---|
| `/home/geoskimoto/projects/usgs-streamflow-dashboard/` | Dev working directory (this repo) |
| `/home/streamflowdash/htdocs/dashboard.streamflows.org/` | Live deployed app |

The deployed app runs under the `streamflowdash` system user via systemd + gunicorn, proxied through nginx. It uses `.venv/` (not `venv/`) as its virtualenv.

**Deploy — push to main, then pull in prod:**

```bash
# 1. Commit and push from dev as usual
git push

# 2. Pull in the deployed directory
cd /home/streamflowdash/htdocs/dashboard.streamflows.org
sudo -u streamflowdash git pull

# 3. Restart the service
sudo systemctl restart streamflow-dashboard.service
```

**If new Python dependencies were added**, install them after pulling:
```bash
sudo -u streamflowdash /home/streamflowdash/htdocs/dashboard.streamflows.org/.venv/bin/pip install -r /home/streamflowdash/htdocs/dashboard.streamflows.org/requirements.txt -q
```

**To tail logs after deploy:**
```bash
journalctl -u streamflow-dashboard.service -f
```

**SSH deploy key:** `streamflowdash` authenticates to GitHub via an Ed25519 deploy key at `/home/streamflowdash/.ssh/id_ed25519`. The corresponding public key is registered as a read-only deploy key on this repo (`Settings → Deploy keys`). Never delete this key without adding a replacement first.

**Known layout quirks:**
- Deployed venv is `.venv/` — the `venv/` directory in htdocs is unused.
- `data/stats_cache/` is gitignored and builds independently on the server — never commit or force-overwrite it.
- The deployed `.env` has production credentials and is gitignored — it will never be touched by `git pull`.

**Render.com** (alt deployment — see `render.yaml`):
```bash
gunicorn --bind 0.0.0.0:$PORT --workers 1 --timeout 120 app:server
```

Static files are served via nginx — do not route them through gunicorn.

---

## Testing

```bash
pytest                              # All mocked tests
RUN_INTEGRATION_TESTS=1 pytest      # Include live API tests
pytest -v -s tests/test_data_manager.py   # Specific file
```

- Tests are **mocked by default**. Live API tests require `RUN_INTEGRATION_TESTS=1`.
- `tests/archive/` contains ~55 legacy tests — excluded from collection.
- **Never modify application code to make a failing test pass.** Report failures and stop.

---

## Key Conventions

- **Water year = Oct 1 – Sep 30.** Always use `water_year_calculator.py` — never reimplement inline.
- **Flow units:** discharge is in CFS. Label all axes. Do not mix unit systems silently.
- **Time zones:** USGS data is local time. DataOps API may return UTC. Verify and convert explicitly.
- **Station data types:** distinguish instantaneous vs daily-mean values. They are not interchangeable.
- **Callbacks stay lean.** All data logic belongs in `data_manager.py` or the adapter, not in `app.py` callbacks.
- **Single source of truth:** if a utility exists in `utils/`, use it — do not reimplement in `app.py` or a component.
- **Fallback plots:** `viz_manager` tries `streamflow_analyzer` first, then falls back to `water_year_datetime`. Do not remove the fallback.
- **Stats cache:** `data/stats_cache/<site_id>_WY<year>.parquet` holds per-day-of-WY percentile bands + mean/median. Valid for the entire current water year; auto-rebuilds at Oct 1. Use `manage_cache.py rebuild_stats` to pre-warm. Never commit or rsync this directory — let it build on each environment independently.
- **Plot cache holds the hydrograph only — never a forecast.** `data/plot_cache/` entries are valid until Oct 1, so anything baked into one keeps being served for months. `viz_manager.create_water_year_base()` builds what is cached (percentile bands, long-term mean/median, current-WY trace, real-time trace, month-day axis); `viz_manager.add_forecast_layers()` draws every forecast overlay — Product A, NWRFC, ResidCast, EA-LSTM, blended — plus the "Today" rule and the range buttons on **every** render, including on a cache hit. The range buttons belong there because `_add_range_controls` derives the Forecast window's y-range from the forecast traces. `plot_cache_manager` stamps `figure_content="historical_only"`; an entry without it was written before this split and is treated as a miss. A cached forecast is ARCHITECTURE.md §6.6 one layer up, and the NWRFC/ResidCast traces carry no issue date at all, so a stale one cannot even be recognised.

- **One color per forecast model, everywhere.** `plot_theme.VERIFICATION_COLORS`: NWRFC purple `#7B2D8E`, ResidCast orange `#E69F00`, ECMWF-Mamba green `#009E73` (dark theme `#B86AD4` / `#C98500` / `#12A57A`), mirrored by `--verif-*` in `assets/theme.css`. Solid = latest forecast, dotted with markers = recent mean. `apply_theme(dark=True)` swaps the colors on traces tagged `meta['model']`. Never give a model a second hue; colorblind separation was checked for this set.

- **A hover PNG may carry a forecast only if its issue date is drawn on the image.** An image cannot be re-overlaid at render time, so its forecasts *are* baked in. `manage_cache` draws the newest NWRFC run, the newest ResidCast run and the ECMWF-Mamba **median** (no bands, no mean), each added together with its dated key entry, plus each model's recent mean (`_add_recent_means`; needs `USE_RECENT_VERIFICATION` on where the rebuild runs). `png_cache_manager.save()` **refuses to write** a figure holding a forecast trace (`meta["thumbnail_forecast"]`) whose ISO issue date is not in a visible annotation. That guard, not caller discipline, is what makes a baked-in forecast safe. "Newest available run" (`select_newest_run()`), not "issued today": DataOps' NWRFC pull runs at 02:30 PST, hours before NWRFC issues that Pacific day's forecasts.

- **Forecast schedule (UTC), two rounds a day:** NWRFC pull 10:00 and 19:00 (DataOps pull configuration 2), ResidCast 12:30 and 19:10 (`resid-cast-forecast.timer`), `rebuild_plots` 13:30 and 20:15, `rebuild_pngs` 13:45 and 20:30 (`streamflowdash` crontab). The order matters: each job reads what the one before it wrote. `set_forecast_schedule.sh` sets all four. Morning images carry same-day Mamba and the previous day's NWRFC; same-day NWRFC arrives with the midday round. Plan: `docs/superpowers/plans/2026-12-31-twice-daily-forecast-schedule.md`.

- **Scheduled PNG set:** `rebuild_plots --all-forecasts --force`, then `rebuild_pngs --all-forecasts --force` (~650 stations: NWRFC, ResidCast or Mamba, Mamba-only and Canadian included). `--nwrfc` is only the ~250 stations in `config/resid_cast_stations.json` and leaves Mamba-only stations without a PNG. About 140 of these gauges have no flow data this water year: `rebuild_plots` reports them as `no_data`, and `rebuild_pngs` draws them from the historical bands without writing a plot-cache entry.

- **Hover PNG axes follow the forecasts, not the history.** The y-limit comes from the observed, forecast and recent-mean lines (`_sets_png_y_range`); percentile bands may run off the top. Window: 16 days back, 15 ahead, labelled with calendar dates. Plan: `docs/superpowers/plans/2026-12-31-png-all-forecasts-and-model-colors.md`.

- **Forecast issue dates are Pacific, the stored timestamps are UTC.** `forecast_runs.run_date` is a UTC `timestamptz` and NWRFC's afternoon batch is issued 22:00–01:45 UTC, i.e. the *previous* Pacific day. Use `png_cache_manager.pacific_issue_date()`; slicing ten characters off the UTC string mislabels every afternoon run by a day. A bare `YYYY-MM-DD` is already a calendar date and is not converted.

---

## Technical Debt to Be Aware Of

- Three separate water-year plot implementations exist (`streamflow_analyzer`, `water_year_datetime`, `viz_manager`). Consolidation is a future goal — don't add a fourth.
- `streamflow_analyzer.py` has its own USGS data-fetch path. The dashboard does not use it for fetching — data always flows through `data_manager`. Only the visualization classes are used.
- The SQLite/database schema documented in `Documentation/DATABASE_SCHEMA.md` is legacy and not used in the current adapter-based architecture.
- Percentile map coloring is **fully implemented end-to-end** (`PERCENTILE_IMPLEMENTATION_PLAN.md`). Background thread → `_percentile_cache` → 30s poll interval + 1s startup interval → `percentile-bands-store` → map callback → band-colored traces. Data lives in `daily_flow_percentiles` DB table (4,867 stations, updated daily). Historical date picker path also wired and working.

---

## Recent Forecast Verification (experimental, `USE_RECENT_VERIFICATION`)

Plan, requirements and interfaces: `docs/superpowers/plans/2026-12-24-recent-forecast-verification.md`.
Off by default; with the flag off the layout and callbacks are exactly as before.

- **What it is:** a per-gauge, last-14-days comparison of NWRFC, ResidCast and ECMWF-Mamba against
  daily-mean observations. A lazily loaded "Forecast verification" tab (scorecard, per-lead bars,
  observed-vs-forecast scatter,
  issue-date × lead error grid, Mamba band coverage) and a "Show recent forecast performance" plot
  option (per-model mean-over-leads line plus one min–max band).
- **Data flow:** `resid_cast/recent_verification_client.py` fetches raw payloads (verification API
  `/daily/*` for NWRFC, resid-cast `/forecasts/?limit=40`, precip-runoff-cast `/issues/`) →
  `utils/forecast_verification.py` (pure: normalise, pair, score) →
  `data_manager.get_recent_verification()` (hourly cache, per-source failure handling) →
  `components/verification_panel.py` and `viz_manager.add_recent_performance_overlay()`.
- **Lead is each source's own lead number.** ECMWF-Mamba's lead 1 is valid on its issue date; NWRFC's
  and ResidCast's the day after. `LEAD_OFFSET` encodes this; a single "valid − issue" rule would pair
  Mamba against an NWRFC run issued about a day later. Only leads 1–8 are used (1–7 in practice).
- **Scores come from (run, lead) pairs on the matched sample, never from the flattened line.** The
  overlay line averages over leads and has a smaller error than any forecast actually issued.
- **NSE/KGE are per-lead options, not the headline.** Two weeks at one gauge is a small sample, so
  they carry a caveat and an axis floor at −2. The maths is `utils/shared_metrics.py`, a verbatim
  copy of resid-cast's `evaluation/metrics.py` with a parity test — never edit it here. R² is not shown.
- **The metric dropdown and the scatter's linear/log switch are clientside.** The panel stores every
  figure and the browser swaps them, using pattern-matching ids because the panel is not in the
  static layout.
- **Skill** needs 10 valid dates and carries a 3-day block-bootstrap interval that is
  still too narrow at this sample size — the tab says so. Do not add a "best model" label.
- **Stage-as-discharge cutoff:** `config/stage_as_discharge_gauges.json` drops NWRFC and ResidCast
  forecasts issued before 2026-12-18 (ARCHITECTURE.md §6.19) at every NWRFC gauge. Safe to switch
  off (`apply_to_all: false`) after about 2027-01-02.
- **The error grid uses a date y-axis on purpose.** plotly.js fails to draw these heatmaps on an
  ordered category axis, and no Python-side test can see that — check figure changes in a browser.
- **Not done:** the plot option lives in the filter rail, so it is unreachable on `/station/<id>`
  pages; no network-wide scoreboard; the blended forecast has no run history to verify.
- **Local run:** the dev `.env` points `RESID_CAST_API_URL` at the SSO-walled host, which answers
  with a sign-in page; use `http://127.0.0.1:8001` to see ResidCast scores locally.

## ResidCast Forecast Integration

The dashboard displays bias-corrected forecasts from the resid-cast service alongside raw NWRFC/CHPS forecasts for stations that have trained model artifacts.

### Station config: `config/resid_cast_stations.json`

Maps USGS gage ID → `{nwrfc_id, models[], ealstm_available}`. **Do not edit by hand.** Regenerate it from the resid-cast repo whenever stations or models change:

```bash
cd /home/geoskimoto/projects/resid-cast
.venv/bin/python scripts/build_dashboard_config.py
# Writes to ../usgs-streamflow-dashboard/config/resid_cast_stations.json
```

Current coverage: **239 stations total** (all NWRFC stations visible in dashboard).

| Station type | Count | `ealstm_available` | Model list |
|---|---|---|---|
| 13 original quality stations | 13 | some | `xgboost/raw`, `muthre/standalone`, `lstm/raw/general`, `xgboost/raw/general` |
| 47 expanded stations | 47 | some | `muthre/standalone`, `lstm/raw/general`, `xgboost/raw/general` |
| CAMELS-overlap PNW basins | 37 | **false since 2026-12-16** | EA-LSTM retired — see below |

`ealstm_available` is now `false` for **every** station and must stay that way;
the EA-LSTM product it gated was decommissioned on 2026-12-09 and its endpoint
answers 410. The flag itself is retained only because
`resid_cast/blended_forecast_adapter.py` still reads it — see the warning under
the blended-forecast data flow.

### Data flow on gauge selection — residual correction

1. `app.py` callback → `data_manager.get_resid_cast_forecasts(site_id, num_runs=5)`
2. `ResidCastAdapter` dispatches to `ResidCastApiClient` (API mode) or `ResidCastDbClient` (direct DB mode) based on `RESID_CAST_USE_API` env var
3. Client hits `GET /api/v1/stations/{nwrfc_id}/forecasts/?limit=10` on the resid-cast FastAPI service (port 8001); the adapter keeps the newest run per issue date, because two runs a day usually share one
4. Results passed to `viz_manager._add_resid_cast_overlay()` — dashed traces, color-coded by model

### ~~Data flow on gauge selection — EA-LSTM precip-runoff~~ (RETIRED 2026-12-16)

**Removed, not disabled.** `resid_cast/precip_runoff_adapter.py`,
`viz_manager._add_precip_overlay()`, the `app.py` callback call and the
`precip_runoff_data` parameter chain are all gone; the adapter and its three
test modules are staged in `delete_me/`.

The EA-LSTM product was decommissioned 2026-12-09 (ARCHITECTURE.md §6.4). Both
of its live code paths skipped the target denormalisation its own evaluation
module documents, so it wrote *normalised* model output into a column labelled
cfs: **100,504 of 106,218 stored predictions are negative**, minimum
−2280.59 cfs, and no run has succeeded since 2026-09-11.
`precip-runoff-cast` now answers **410 Gone** on the route this read.

Two notes for anyone reading history here:

* Production rendered nothing (zero `ealstm_available: true`), but **dev had 37
  stations still flagged and was drawing the negative traces**, because
  `config/resid_cast_stations.json` is excluded from `deploy.sh`. All 37 are
  now `false` in this repo. `tests/test_ealstm_overlay_retired.py` asserts the
  count stays zero.
* (Since 2026-12-31 ResidCast is orange, Mamba green. The inert blend is still
  purple/magenta, too close to NWRFC — recolor it before switching it back on.)

### Environment variables

| Variable | Purpose |
|---|---|
| `RESID_CAST_USE_API` | `true` = call FastAPI on port 8001; `false` = query SQLite/Postgres directly |
| `RESID_CAST_API_URL` | Base URL of the resid-cast residual correction API (default: `http://localhost:8001`) |
| `RESID_CAST_API_TOKEN` | Bearer token matching `FORECAST_API_TOKEN` in resid-cast `.env` |
| `RESID_CAST_DB_URL` | SQLAlchemy URL for direct DB access when `RESID_CAST_USE_API=false` |
| `PRECIP_CAST_API_URL` | Base URL of the precip-runoff-cast EA-LSTM API (default: `http://localhost:8002`); production: `https://pr-cast.3rdplaces.io` |
| `USE_BLENDED_FORECAST` | `true` = enable the blended forecast trace via model-blender |
| `BLENDED_FORECAST_API_URL` | Base URL of the model-blender API (default: `http://localhost:8011`) |
| `BLENDED_FORECAST_API_TOKEN` | Bearer token matching `BLENDER_API_TOKEN` in model-blender's `.env` |

`PrecipRunoffAdapter` reads `PRECIP_CAST_API_URL` first, falls back to `RESID_CAST_API_URL` for backward compatibility. Uses `RESID_CAST_API_TOKEN` for Bearer auth.

### Data flow on gauge selection — blended forecast (model-blender)

model-blender is a separate internal service that picks, per lead day, which upstream forecast (StreamflowOps NWRFC baseline for lead days 0-7, precip-runoff-cast EA-LSTM for lead days 8-13) to trust, and serves the result as one continuous forecast — see `/home/geoskimoto/projects/model-blender/DESIGN.md` for the full design.

1. `app.py` callback → `data_manager.get_blended_forecasts(site_id, num_runs=5)` (routed through `data_manager`, unlike `PrecipRunoffAdapter`'s module-level singleton, per this package's "single entry point for callbacks" rule)
2. `BlendedForecastAdapter` (`resid_cast/blended_forecast_adapter.py`) checks the `ealstm_available` flag; returns `[]` if false or no `BLENDED_FORECAST_API_URL`

   > ⚠️ **This adapter is currently inert, and the flag is why.** It shares
   > `ealstm_available` with the retired EA-LSTM adapter — the flag originally
   > meant "one of the 37 CAMELS basins", which was model-blender's binding
   > constraint for lead days 8–13 too. All 37 flags are now `false`, so
   > `station_usgs_ids()` returns an empty set and `get_forecasts()` returns
   > `[]` for every station. **Production has been in this state since
   > 2026-12-09**; as of 2026-12-16 dev matches it.
   >
   > Re-flagging stations to switch the blend back on would also be read by
   > nothing else — the EA-LSTM adapter that shared the flag is gone — but
   > giving the blend its own flag is the right fix, so that "the blend is on"
   > and "EA-LSTM was once available here" stop being the same bit. Not done
   > here: it changes blend behaviour, which is outside an EA-LSTM retirement.
   > Note that model-blender itself now *rejects* precip-runoff-cast runs
   > (negative + stale guards, and 410 once the route retires), so the blend
   > would serve NWRFC-only lead days until a replacement long-lead source
   > lands.
3. Calls `GET {BLENDED_FORECAST_API_URL}/api/v1/blended-forecasts/{nwrfc_id}/` with Bearer token — no `limit`/pagination param; the endpoint always returns the single current blend, not historical runs
4. Reshapes the flat per-lead-day response (`{valid_date, lead_day, value_cfs, source, model_artifact}` rows) into the same `{run_date, model_label, model_key, source, data}` shape the other two adapters use, so `viz_manager` needs no special-casing. `run_date` is back-computed from the lowest-lead_day row (`valid_date - lead_day` days), since model-blender's response has no top-level as-of field. Always 0 or 1 entries.
5. Results passed to `viz_manager._add_blended_overlay()` — dash-dot purple/magenta traces (`["#8E44AD","#A569BD",...]`), distinct from ResidCast's dashed teal/green/blue and precip-runoff's dotted amber/orange

### Data flow on gauge selection — ECMWF-Mamba Ensemble (precip-runoff-cast read API)

**Naming (task B9): the user-facing name is "ECMWF-Mamba Ensemble"; the internal
vocabulary is unchanged.** `variant_key` is still `caravan_mamba_ens`, the routes
are still `/api/v1/ensemble-forecasts/`, the database vocabulary is untouched,
and internal identifiers (`product_a_badge`, `apply_product_a_filter`,
`get_product_a_station_ids`, `fig.layout.meta['product_a']`, the
`product-a-filter` id) deliberately keep theirs. The display name lives in one
place, `usgs_dashboard.utils.config.ENSEMBLE_MODEL_NAME`, so a half-rename — a
UI naming one thing two ways — cannot happen quietly.

The product is precip-runoff-cast's ensemble store: a 14-day, 512-basin quantile
forecast served from `/api/v1/ensemble-forecasts/` on port 8002. It **replaced**
the EA-LSTM map layer (512 basins vs 37, and production had zero
`ealstm_available: true`, so that toggle emptied the map). The EA-LSTM *plot*
overlay is unaffected.

1. `app.py` callback → `data_manager.get_ensemble_forecasts(site_id, display_unit)`
2. `EnsembleForecastAdapter` (`resid_cast/ensemble_forecast_adapter.py`) resolves
   the gauge to a `basin_key` through the API's basin registry — `basin_key` is
   `{dataset}_{agency_code}` and 5 of 512 are `camels_`, so it is **never** built
   by string concatenation. `GET /basins/` is paginated (count 512, limit 500);
   the adapter pages on `count`.
3. Calls `GET /basins/{basin_key}/latest/?units=cfs`. **Always `?units=cfs`** —
   the server converts with that run's own `area_km2_used`, which is a per-run
   snapshot. Converting client-side against the current registry area would
   silently rewrite historical runs. No arithmetic on flow values here, ever.
4. Returns `{run_date, model_label="ECMWF-Mamba Ensemble", model_key, source, data}`
   with `q05 q25 q50 q75 q95` alongside `discharge_cfs` (which is `mean_cfs`,
   **not** `q50` — they are different series), plus the `run`, `freshness`,
   `quantile_basis` and `n_members_means` blocks verbatim.
5. `viz_manager._add_ensemble_overlay()` draws a **quantile fan**: two nested
   `fill="tonexty"` bands (q05–q95, q25–q75) in green, plus q50 and mean
   lines. The five quantiles are a Vincent average over 8 model checkpoints,
   **not an ensemble** — never draw them as individual traces and never derive a
   spread, standard deviation or member count from them. `valid_date` is a local
   calendar day (Pacific 07Z–07Z, Mountain 06Z–06Z); plot it as that day, do not
   re-localise it.
6. The overlay is called **unconditionally**, including with `[]`, and records its
   state on `fig.layout.meta['product_a']`. `app.product_a_badge()` reads that, so
   a figure served from `plot_cache_manager` cannot be badged fresher than the
   traces it carries. No run → "No ECMWF-Mamba Ensemble forecast available for
   this basin",
   stated rather than left blank. Since B7 the fan is redrawn on every render
   (`add_forecast_layers`), so the traces are today's and the badge follows them.

Map layer: `data_manager.get_product_a_station_ids()` →
`EnsembleForecastAdapter.forecast_site_ids()` → the bulk
`GET /latest/?units=cfs&summary=true` (all 512 basins, 97 KB, **one** request,
cached 15 min). Backs the `product-a-filter` toggle. An empty id set narrows the
map to nothing, never to everything.

Unit conversion for this path goes through `data_manager.convert_ensemble_runs()`,
not `convert_forecast_runs()` — the latter selects columns by name
(`discharge`/`flow`/`cfs`) and would leave `q05..q95` in cfs on an m³/s axis.

| Variable | Purpose |
|---|---|
| `ENSEMBLE_CAST_API_URL` | Base URL of the Product A read API. Falls back to `PRECIP_CAST_API_URL`, then `RESID_CAST_API_URL`. **Set one of the first two explicitly** — the last fallback points at a different service. |
| `ENSEMBLE_CAST_API_TOKEN` | Bearer token; falls back to `RESID_CAST_API_TOKEN`. |

### Updating after a resid-cast station expansion

1. Run `python scripts/build_dashboard_config.py` in the resid-cast repo
2. Commit the updated `config/resid_cast_stations.json` to the dashboard repo
3. **Do not set `ealstm_available: true`.** The EA-LSTM product is retired and
   the flag must stay `false` everywhere; `tests/test_ealstm_overlay_retired.py`
   fails if any station is flagged. (`build_dashboard_config.py` regenerates
   this file — check its output for resurrected flags before committing.)
4. Deploy the dashboard (rsync or manual copy)
5. No code changes required — the adapters discover stations from the JSON config at startup

---

## Config Files

- `config/system_settings.json` — global dashboard settings (map style, colors, performance)
- `config/resid_cast_stations.json` — ResidCast station config; 60 stations; generated by `resid-cast/scripts/build_dashboard_config.py`
- `usgs_dashboard/utils/config.py` — Python constants (`TARGET_STATES`, `GAUGE_COLORS`, map center, etc.)
- `pytest.ini` — test discovery settings (excludes `tests/archive/`)

---

## Documentation

All design docs live in `Documentation/`:
- `ARCHITECTURE.md` — system design
- `DATABASE_SCHEMA.md` — legacy SQLite schema (for reference only)
- `DEPLOYMENT.md` — deployment steps
- `QUICK_START.md` — onboarding
- **`DISPLAY_BEHAVIOR_SPEC.md` — canonical definition of station classification (Active/Inactive/Unknown), filter logic, map coloring, and plot display behavior. All code changes affecting these systems must be validated against this spec.**

Planning specs at root:
- `PERCENTILE_IMPLEMENTATION_PLAN.md`
- `STREAMFLOWOPS_PERCENTILE_ENDPOINT_SPEC.md`
