# Recent forecast verification on the dashboard

**Written 2026-12-24. Status: plan for review — nothing implemented.**
Branch: `experiment/forecast-verification` (off `main`, local only).
Classification: moderate feature in an existing app. Experimental; may be discarded.

---

## 1. Goal and non-goals

**Goal.** Let a user see, per gauge and in near real time, how the ResidCast and
ECMWF-Mamba forecasts have performed against NWRFC and against observations over
the last ~14 days, without waiting for any run's full horizon to elapse. Two
surfaces: an optional overlay on the water-year plot, and a lazy-loaded
"Forecast verification" tab beside the period-of-record analysis.

**Non-goals.**
- Not a replacement for verify.streamflows.org or the resid-cast eval app. No
  long-window skill (NSE/KGE over seasons), no historical archive scoring.
- No new database, table, timer or cron in this phase.
- No change to resid-cast, precip-runoff-cast, model-blender or the
  verification service. They are production trees where an edit goes live on the
  next restart, which is the wrong place for an experiment.
- The blended forecast is out: model-blender keeps only its current run, so
  there is no history to verify.

## 2. Scale assumptions

Confirmed by the owner 2026-12-24: internal users behind SSO, a
handful at a time, one gauge per click. Per-gauge work is ~20–40 small localhost
HTTP calls, cached. Nothing here is sized for public traffic.

## 3. Requirements

Revised 2026-12-24 after the hydrology review (step 0). The first draft defined
lead as valid date − issue date for every source; live data showed that would
pair Mamba's run against an NWRFC run issued about a day later.

Definitions. A **pair** is one (model, issue date, valid date, lead, forecast
cfs, observed cfs). **Lead** is each source's own lead number, which must equal
valid date − issue date + offset, with offset 0 for NWRFC and ResidCast and 1 for
ECMWF-Mamba (its lead 1 is valid on its issue date). The **common leads** are
1–8. Dates are each source's own gage-local calendar dates; nothing is
reconverted to Pacific. A **cell** is one (valid date, lead).

Pairs
- **R1** For a gauge, pairs are built for each available model among NWRFC,
  ResidCast and ECMWF-Mamba, for valid dates in the last 14 complete days.
- **R2** Only leads 1–8 are used. Lead 0 and leads above 8 never enter any line,
  band or score.
- **R3** A run whose stated lead does not equal valid date − issue date + the
  source's offset is rejected whole and the rejection is logged.
- **R4** The current local day and any day without a daily-mean observation are
  excluded. A forecast with no observation yet is never scored.
- **R5** ECMWF-Mamba uses its **mean** series for every line and score. q50 is
  not substituted. Quantiles are used only for coverage (R16).
- **R6** Only the current Mamba run per issue date is used, and a current run
  whose `issued_at` local date differs from its issue date (a late re-issue)
  contributes no pairs.
- **R7** A ResidCast run whose `correction` is not `corrected` contributes no
  ResidCast pairs for that issue date.
- **R8** For a gauge on the stage-as-discharge list (ARCHITECTURE.md §6.19),
  NWRFC and ResidCast pairs with an issue date before 2026-12-18 are excluded,
  and the tab says so. Decided by the owner 2026-12-24: because the list of
  affected gauges is not available, the cutoff is applied to **every** gauge
  that has an NWRFC id (`apply_to_all`), until the window has aged past it.
- **R9** Forecast and observed values are compared in cfs; display follows the
  existing cfs/cms toggle through the existing unit helpers.

Comparison sample
- **R10** Any score that compares models is computed on the **matched sample**:
  the cells for which every compared model has a pair.
- **R11** Every score is shown with its number of pairs and number of distinct
  valid dates. A score with fewer than 5 pairs reads "insufficient data".
- **R12** Scores are computed from pairs. No score is ever computed from the
  flattened line of R18.

Scores (tab)
- **R13** Per model and per lead 1–8: bias (mean of forecast − observed, cfs),
  percent bias = 100·Σ(f−o)/Σo (positive = over-forecast, stated in the UI,
  "n/a" when Σo ≤ 0), MAE and RMSE.
- **R14** Per model and lead bucket (1–3, 4–8), leads weighted equally: MAE is
  the mean of per-lead MAE, RMSE the root of the mean of per-lead MSE, bias the
  mean of per-lead bias. The leads actually included are listed.
- **R15** Per model and lead bucket, MAE skill against persistence and against
  NWRFC: skill = 1 − MAE_model / MAE_reference, from the R14 means.
  - Persistence for a cell is the observation on (the lead-1 valid date of that
    run − 2 days), held flat, identical for every model. If that observation is
    missing the cell is dropped from skill for all models; no other day is
    substituted.
  - Skill reads "insufficient data" with fewer than 10 distinct valid dates or
    when the reference MAE is 0.
  - Skill carries a 90% interval from a seeded bootstrap that resamples valid
    dates, keeping all leads and models of a date together. If the interval
    spans 0 the display reads "not distinguishable".
- **R16** For ECMWF-Mamba only, per lead bucket: "k of n pairs over d valid
  dates" inside q25–q75 and inside q05–q95, with the nominal 50% / 90%, plus the
  shares below q05 and above q95. No pass/fail colour; captioned "too few dates
  to judge calibration" below 30 valid dates.
- **R17** An error grid per model: issue date × lead, value = signed percent
  error. Diverging scale centred on zero and clamped at ±100%; hover shows the
  true percent and the cfs error. Cells with no pair, or with observed ≤ 0, are
  visibly empty rather than zero. (NSE and KGE were left out of the first
  version; amended 2026-12-27, see §4e. R² is still not reported.)

Plot overlay
- **R18** A "Recent performance" control, **on by default when verification is
  enabled** (amended 2026-12-26 at the user's request; was default off), adds for each available
  model a line over the last 14 complete days: for each valid date, the mean of
  that model's forecasts over the leads that **every drawn model** has for that
  date.
- **R19** With the overlay on, the selected model also shows a band: for each
  valid date, the min and max of its forecasts at leads 1–8. One band at a time.
- **R20** Hover text on the line states how many leads each point is built from.
- **R21** Overlay traces are drawn at render time by the forecast-layer path and
  are never written to the plot cache or a hover PNG.
- **R22** Overlay colours come from theme tokens and stay distinct from the
  existing forecast traces in light and dark themes.

Tab and failure
- **R23** The detail panel has two tabs, "Period of record" and "Forecast
  verification". Nothing for the verification tab is fetched until it is opened.
  Existing period-of-record behaviour and component ids are unchanged.
- **R24** A gauge with only one model shows that model's scores and states that
  no comparison is available. A gauge with none shows a plain "no forecasts are
  verified for this gauge" message.
- **R25** If a forecast service is unreachable, the tab still renders the models
  that did load and names the one that did not. If observations are unavailable
  the tab shows a single friendly message and no scores.
- **R26** Results for a gauge are cached for at most one hour. The tab shows the
  newest issue date each model's scores include, labels observations as
  provisional, and states that Mamba's lead 1 is issued during its valid day.

## 4. Design

Everything is on demand, read-only, and inside the dashboard.

Data sources (all existing, all over HTTP, none modified):

| Model | Source | Notes |
|---|---|---|
| NWRFC | verification API `GET /api/v1/daily/stations/{id}/timeseries/?run_date=` | Daily values per run, 14 runs retained, leads 1–7 in practice. Run list from `/daily/runs/`. |
| ResidCast | resid-cast API `GET /api/v1/stations/{id}/forecasts/?limit=20` | Cap is 20 runs. Each prediction also carries `nwrfc_value_cfs`. |
| ECMWF-Mamba | precip-runoff-cast `GET /basins/{key}/issues/` then `/issues/{date}/?units=cfs` | One call per issue date; mean and five quantiles. |
| Observed | `data_manager` daily means already used for the plot | One observation source for all models. |

New modules:
- `usgs_dashboard/utils/forecast_verification.py` — pure functions, no I/O:
  build pairs, matched sample, per-lead and per-bucket scores, persistence
  reference, coverage, flattened mean and envelope. This is the whole
  specification surface for unit and property tests.
- `resid_cast/verification_adapter.py` — thin client for the verification API's
  `/daily/*` routes, same shape and failure style as the existing adapters.
- `data_manager.get_recent_verification(site_id)` — fetches the three sources and
  observations, calls the pure module, caches for one hour, returns one dict used
  by both the overlay and the tab.
- `viz_manager`: `_add_recent_performance_overlay()` called from
  `add_forecast_layers()`, and `create_verification_figures()` for the tab.
- `app.py`: tabs wrapper in the detail panel, one lazy callback for the tab, one
  toggle input for the overlay. Callbacks stay thin.

Reused: `ResidCastApiClient`, `EnsembleForecastAdapter` (gains an issues method),
`pacific_issue_date()`, the unit conversion helpers, `plot_theme.py` tokens,
`water_year_calculator.py`. No fourth water-year plot implementation.

Deliberate departure from ARCHITECTURE.md §1, which puts evaluation in its own
app: the scoring maths lives in the dashboard for the length of the experiment.
The metrics here are bias, MAE and RMSE only, so the "never reimplement NSE/KGE"
contract is not touched. If the feature is kept, the pairing and scoring move
into the verification service behind one endpoint (section 11, Q4).

History depth: 14 valid days at lead 8 needs 22 issue dates. NWRFC has 14 runs,
ResidCast 20, Mamba starts 2026-12-14. Early cells will be empty and fill in as
archives deepen; R10, R11 and R20 make that visible rather than misleading.

### 4a. Pure module interface (`usgs_dashboard/utils/forecast_verification.py`)

No I/O, no Dash, no plotting. Dates are `datetime.date`. Model keys are
`"nwrfc"`, `"resid_cast"`, `"ecmwf_mamba"`.

Constants: `COMMON_LEADS = (1, …, 8)`, `LEAD_OFFSET = {"nwrfc": 0, "resid_cast": 0,
"ecmwf_mamba": 1}`, `LEAD_BUCKETS = ((1, 3), (4, 8))`, `MIN_PAIRS = 5`,
`MIN_SKILL_DATES = 10`, `BOOTSTRAP_BLOCK_DAYS = 3`, `MIN_CALIBRATION_DATES = 30`, `QUANTILE_COLUMNS =
("q05_cfs", "q25_cfs", "q50_cfs", "q75_cfs", "q95_cfs")`.

A **run** is `{"issue_date": date, "rows": [{"lead": int, "valid_date": date,
"forecast_cfs": float, …optional quantile columns}]}`.

Normalisers (wire payload → list of runs, newest first; shapes as recorded in
`tests/fixtures/recent_verif_*.json`):
- `normalize_nwrfc(timeseries_bodies: list[dict]) -> list[run]` — bodies of the
  verification API `/daily/stations/{id}/timeseries/` (parallel arrays
  `run_date, lead_date, lead_day, observed_cfs, forecast_cfs`). Bodies without
  those arrays (error bodies) are skipped.
- `normalize_resid_cast(payload: list[dict]) -> list[run]` — R7. `issue_date` is
  the date of the forecast's `issued_at`; value is `corrected_value_cfs` of the
  first forecast variant.
- `normalize_mamba(bodies: list[dict]) -> list[run]` — R5, R6. Value is
  `mean_cfs`; quantiles carried through. Local date of `issued_at` is taken after
  subtracting `run.window_start_utc_hour` hours from the UTC timestamp.

Pairs and samples:
- `build_pairs(model, runs, observed, *, today, window_days=14,
  exclude_issue_before=None) -> DataFrame` — R1–R4, R8. `observed` is a
  `pd.Series` of cfs indexed by `date`. Columns: `model, issue_date, valid_date,
  lead, forecast_cfs, observed_cfs` plus quantile columns when present. Valid
  dates are `today − window_days … today − 1`. Rejected runs are logged at
  WARNING on logger `usgs_dashboard.utils.forecast_verification`.
- `matched_sample(pairs_by_model: dict[str, DataFrame]) -> dict[str, DataFrame]`
  — R10; an empty or missing model is ignored rather than emptying the others.

Scores:
- `lead_scores(pairs) -> DataFrame` indexed by lead with `n_pairs, n_dates,
  bias_cfs, pbias_pct, mae_cfs, rmse_cfs, sufficient`. Metric columns are NaN
  where `sufficient` is False (R11, R13).
- `bucket_scores(pairs, buckets=LEAD_BUCKETS) -> DataFrame` indexed by bucket
  label `"1-3"`, `"4-8"` with `leads` (tuple of leads included), `n_pairs,
  n_dates, bias_cfs, mae_cfs, rmse_cfs, sufficient` (R14). A lead with no pairs
  is left out of the mean and out of `leads`.
- `persistence_values(pairs, observed) -> Series` aligned to `pairs`: observed on
  `issue_date + (1 − LEAD_OFFSET[model]) − 2 days`, NaN when missing (R15).
- `skill_scores(pairs_by_model, observed, reference, *, buckets=LEAD_BUCKETS,
  n_boot=1000, seed=0) -> DataFrame` with `reference` either `"persistence"` or
  `"nwrfc"`; rows per (model, bucket) with `skill, ci_low, ci_high, n_pairs,
  n_dates, status` where status is one of `"ok"`, `"not_distinguishable"`,
  `"insufficient"` (R15). Input is matched internally; with `"nwrfc"` the nwrfc
  model has no row.
- `coverage(pairs, buckets=LEAD_BUCKETS) -> DataFrame` indexed by bucket with
  `n_pairs, n_dates, k_50, k_90, share_below_q05, share_above_q95,
  enough_dates` (R16).
- `error_grid(pairs) -> DataFrame` with `issue_date, lead, pct_error, error_cfs`;
  `pct_error` NaN where observed ≤ 0 (R17). Clamping is a display concern.

Overlay:
- `flattened_lines(pairs_by_model) -> dict[str, DataFrame]` with `valid_date,
  mean_cfs, n_leads`, using for each valid date only leads every supplied model
  has (R18, R20).
- `envelope(pairs) -> DataFrame` with `valid_date, min_cfs, max_cfs, n_leads` (R19).

### 4b. Data-layer interface

**`fv.summarize(pairs_by_model, observed, *, n_boot=1000, seed=0) -> dict`** (pure,
added to `forecast_verification.py`). Keys:
`models` (list of model keys that have pairs, in the order nwrfc, resid_cast,
ecmwf_mamba), `matched` (`matched_sample` of the input), `lead_scores` and
`bucket_scores` (dict model → frame, computed on the **matched** pairs),
`skill_persistence` and `skill_nwrfc` (`skill_scores` frames), `coverage`
(`coverage` of ecmwf_mamba's own, unmatched pairs; `None` when it has none),
`error_grid` (dict model → `error_grid` of that model's own, unmatched pairs),
`lines` (`flattened_lines` of the input), `envelopes` (dict model → `envelope` of
its own pairs), `n_matched_cells` (int). Models without pairs appear in no
per-model dict.

**`resid_cast/recent_verification_client.py`**
- `class SourceUnavailable(Exception)` — message never contains a URL or token.
- `class RecentVerificationClient`, configured only from the environment:
  `USE_RECENT_VERIFICATION` (default false), `VERIFICATION_API_URL`,
  `VERIFICATION_API_TOKEN`, `RESID_CAST_API_URL`, `RESID_CAST_API_TOKEN`,
  `ENSEMBLE_CAST_API_URL` (falling back to `PRECIP_CAST_API_URL`, then
  `RESID_CAST_API_URL`), `ENSEMBLE_CAST_API_TOKEN` (falling back to
  `RESID_CAST_API_TOKEN`). All HTTP goes through `self._session.get(url,
  params=…, headers=…, timeout=…)` (a `requests.Session`), with the bearer token
  passed per request in `headers`.
  - `enabled() -> bool`: the flag is true and `VERIFICATION_API_URL` is set.
  - `nwrfc_id_for_site(site_id) -> str | None`: inverse lookup in
    `data/nwrfc_usgs_crosswalk.json` (NWRFC id → USGS id).
  - `fetch_nwrfc(nwrfc_id) -> list[dict]`: `GET {VERIFICATION}/api/v1/daily/runs/`,
    then `GET …/api/v1/daily/stations/{nwrfc_id}/timeseries/?run_date=YYYY-MM-DD`
    for each run. A 404 for one run date is skipped.
  - `fetch_resid_cast(nwrfc_id) -> list[dict]`:
    `GET {RESID_CAST}/api/v1/stations/{nwrfc_id}/forecasts/?limit=20`.
  - `fetch_mamba(basin_key) -> list[dict]`:
    `GET {ENSEMBLE}/api/v1/ensemble-forecasts/basins/{key}/issues/?limit=30`, then
    `GET …/issues/{issue_date}/?units=cfs` for each listed issue date.
  - For every fetch: a 404 on the first request returns `[]`; a connection error,
    timeout, 401/403 or 5xx on the first request raises `SourceUnavailable`; an
    unconfigured base URL raises `SourceUnavailable`. A failure on a follow-up
    request (one run date / issue date) skips that item, unless every follow-up
    fails, which raises `SourceUnavailable`.

**`USGSDataManager.get_recent_verification(site_id, agency="USGS", today=None) -> dict`**
Never raises. Uses `self._recent_verification` (a `RecentVerificationClient`, or
`None`), `self._ensemble_forecast.basin_key_for_site(site_id, agency=agency)`
for the Mamba basin, and `self.get_current_year_data(site_id, "cfs")` for
observations (columns `datetime`, `discharge`). Result keys:
- `status`: `"disabled"` (client is `None` or not enabled; nothing is fetched),
  `"no_observations"` (observations empty or failed; nothing is scored), or `"ok"`.
- When `"ok"`: `site_id`, `today` (date; default the current
  America/Los_Angeles date), `fetched_at` (aware UTC datetime), `observed`
  (Series of cfs indexed by date), `pairs` (dict of all three model keys →
  pairs frame, built with `fv.build_pairs`), `summary` (`fv.summarize` result),
  `stage_gauge` (bool), and `models`: dict of all three model keys →
  `{"status", "newest_issue", "n_pairs"}` with status `"ok"` (has pairs),
  `"no_data"` (source answered but no scoreable pairs), `"not_applicable"`
  (no NWRFC id / no Mamba basin for this gauge; that source is not called) or
  `"unavailable"` (`SourceUnavailable`); `newest_issue` is the newest issue date
  among that model's pairs or `None`.
- One source being unavailable never prevents the others from being returned.
- Stage gauges: `config/stage_as_discharge_gauges.json` holds
  `{"cutoff_issue_date": "2026-12-18", "nwrfc_ids": […]}`. For a listed gauge,
  `stage_gauge` is true and nwrfc and resid_cast pairs are built with
  `exclude_issue_before` = the cutoff; ecmwf_mamba is unaffected. A missing or
  unreadable file means no gauge is listed. If the file has `"apply_to_all":
  true`, every gauge with an NWRFC id is treated as listed (gauges without one
  are not: they have no nwrfc or resid_cast pairs to exclude). The shipped file
  sets `apply_to_all` true with an empty `nwrfc_ids`.
- Only `"ok"` results are cached, per (site_id, agency), for 3600 s
  (`time.monotonic`), so a second call inside the hour makes no HTTP request.

### 4c. UI interface

Display names (constant `VERIFICATION_MODEL_NAMES` in `usgs_dashboard/utils/config.py`):
`{"nwrfc": "NWRFC", "resid_cast": "ResidCast", "ecmwf_mamba": ENSEMBLE_MODEL_NAME}`.
"result" below is the dict from `get_recent_verification`.

**`usgs_dashboard/components/verification_panel.py`** (no data fetching)
- `scorecard_rows(summary) -> list[dict]`: one row per (model with pairs, bucket),
  keys `model` (display name), `leads` (e.g. `"1-3"`), `n` (`"12 pairs / 6 dates"`),
  `bias_cfs`, `mae_cfs`, `rmse_cfs` (numbers, or `None` when insufficient),
  `skill_persistence`, `skill_nwrfc` (text). Skill text is `"insufficient data"`,
  `"not distinguishable"` (followed by the interval), or the skill to two decimals
  followed by the 90% interval, e.g. `"0.31 (0.12 to 0.47)"`. The NWRFC row's
  `skill_nwrfc` is `"—"`.
- `lead_bars_figure(summary, unit="cfs", dark_mode=False) -> go.Figure`: two
  stacked panels sharing the lead axis, MAE on top and bias below, one bar trace
  per model per panel named with the display name; x title "Lead (days)"; y titles
  carry the unit ("MAE (cfs)", "Bias (cfs)"); insufficient leads are not drawn;
  values convert to cms when `unit="cms"`.
- `error_grid_figure(summary, dark_mode=False) -> go.Figure`: one `Heatmap` per
  model with pairs, x = lead, y = issue date, z = percent error clamped to
  ±100 with `zmin=-100, zmax=100, zmid=0` and a diverging colourscale; the
  unclamped percent and the cfs error are in `customdata` and shown by the
  hovertemplate; cells without a value are `None`/NaN, never 0.
- `coverage_rows(summary) -> list[dict]`: per bucket, keys `leads`, `inside_50`
  (`"7 of 12 pairs over 6 dates"`), `inside_90`, `below_q05`, `above_q95`
  (percent text), `nominal` (`"50% / 90%"`); `[]` when there is no coverage.
- `build_verification_panel(result, unit="cfs", dark_mode=False) -> list` of Dash
  components:
  - `status == "disabled"` → `[]`.
  - `status == "no_observations"` → exactly one alert whose text is "Observed flows
    could not be loaded, so forecasts cannot be scored right now. Please try again
    shortly."
  - `ok` and no model has pairs → an alert containing "No forecasts are verified
    for this gauge", and no graphs.
  - `ok` otherwise: a scorecard table (`id="verification-scorecard"`), the lead
    bars (`dcc.Graph id="verification-lead-bars"`), the error grid
    (`id="verification-error-grid"`), and for Mamba a coverage table
    (`id="verification-coverage"`) captioned "too few dates to judge calibration"
    when no bucket has `enough_dates`.
  - Always, when `ok` with pairs: the matched-sample size; per model the newest
    issue date scored (R26); "Observations are provisional"; the sentence "NSE, KGE
    and R² are not shown: the sample is too small" with a link to
    `https://verify.streamflows.org`; the bias sign convention ("positive =
    over-forecast").
  - Exactly one model with pairs → text containing "no comparison is available".
  - A model with status `unavailable` → "<display name> scores are unavailable
    right now — the forecast service did not respond." and the other models still
    render (R25).
  - Mamba has pairs → text containing "lead 1 is issued during its valid day".
  - `stage_gauge` true → a warning containing "2026-12-18" (R8).
  - Never raises on an `ok` result whose summary frames are empty.

**`VisualizationManager.add_recent_performance_overlay(fig, result, band_model=None, unit="cfs") -> go.Figure`**
- `result` is `None` or its status is not `"ok"` → the figure is returned unchanged.
- Otherwise one line trace per model in `summary["lines"]` that has rows, with
  `meta = {"recent_performance": True, "model": <key>, "kind": "line"}`, x = day
  of water year of the valid date (from `water_year_calculator`), y = `mean_cfs`
  in the display unit, name starting with the display name and containing
  "recent mean", and a hovertemplate/customdata stating the number of leads (R20).
- The band is drawn only for `band_model` (default: the first of ecmwf_mamba,
  resid_cast, nwrfc that has an envelope) as traces with `meta["kind"] == "band"`
  from `summary["envelopes"]` (R19). At most one model has band traces.
- Line colours differ between models and none equals a colour already used by a
  trace on the figure (R22). Never raises; on error the figure is returned
  without overlay traces.
- `add_forecast_layers(…, recent_verification=None, band_model=None)` calls it
  when `recent_verification` is given; without it the output is exactly as before.
  `create_water_year_base` never contains a trace with `meta["recent_performance"]` (R21).

**`app.py`**
- `analysis_section(verification_enabled: bool) -> list`: the detail-panel block
  that today holds the period-of-record prompt, its loading container and the
  water-year-volume card. With `False` it returns exactly today's components
  (ids `annual-summary-prompt-row`, `load-annual-summary-btn`,
  `annual-summary-container`, `wyv-section`, `wyv-graph`, … unchanged) and no
  tabs. With `True` it returns a `dbc.Tabs(id="detail-analysis-tabs",
  active_tab="tab-por")` whose first tab (`tab_id="tab-por"`, label "Period of
  record") holds those same components and whose second (`tab_id=
  "tab-verification"`, label "Forecast verification") holds
  `html.Div(id="verification-container")` inside a `dcc.Loading`.
- `plot-options-checklist` gains the option value `"recent_performance"` (label
  "Show recent forecast performance"), only when verification is enabled, and
  then **selected by default** in both sidebars: the default `value` is
  `["enable_zoom", "show_toolbar", "recent_performance"]`. With verification
  disabled the default stays `["enable_zoom", "show_toolbar"]` (R18, amended
  2026-12-26).
- Callback `render_verification(active_tab, selected_gauge, flow_unit, dark_mode)`
  → `verification-container.children`: raises `PreventUpdate` unless
  `active_tab == "tab-verification"` and a gauge is selected (so nothing is
  fetched before the tab is opened, R23); otherwise returns
  `build_verification_panel(data_manager.get_recent_verification(gauge), …)`.
- `update_multi_plots` fetches `get_recent_verification` only when
  `"recent_performance"` is in the plot options, and passes it to
  `add_forecast_layers`.

### 4d. Amendments after the independent mutation evaluation (2026-12-24)

The evaluator scored the pure module at 474/575 mutants killed and found the
points below. They amend R14, R15 and section 4a; where they conflict with the
earlier text, this section wins.

- **A1 One pair per cell.** `build_pairs` returns at most one pair per
  (valid date, lead). Duplicate rows inside a run, or two runs with the same
  issue date, keep the first encountered (runs arrive newest first). Without
  this, duplicate NWRFC bodies made `skill_scores` raise.
- **A2 Per-lead minimum inside buckets (R14).** A lead enters a bucket mean only
  if it has at least `MIN_PAIRS` pairs; a lead with fewer is left out of the mean
  and out of `leads`. The bucket is `sufficient` only if at least one lead
  entered; `n_pairs` and `n_dates` count only the leads that entered. (Before, a
  single bad lead-8 pair carried one fifth of the 4–8 bucket.)
- **A3 Same rule for skill (R15).** In `skill_scores`, after the matched sample
  and the persistence drop, a lead enters a bucket only with at least `MIN_PAIRS`
  cells; `n_pairs`/`n_dates` count the leads that entered; no lead entering means
  `insufficient`.
- **A4 Block bootstrap (R15).** Errors on consecutive days are correlated, and
  resampling single dates labelled a true skill of 0 as "ok" 20–45% of the time
  in the evaluator's simulation. The bootstrap now resamples **circular blocks
  of `BOOTSTRAP_BLOCK_DAYS = 3` consecutive valid dates** (consecutive in the
  sorted list of the bucket's distinct valid dates, wrapping at the end): each
  replicate draws ceil(n_dates / 3) block starts and keeps the first n_dates
  dates. All leads and models of a date still travel together. An interval that
  touches 0 at either end, including [0, 0], reads `not_distinguishable`.
- **A5 Wording (UI).** Wherever a skill interval is shown the panel also says
  "Intervals are indicative; with about two weeks of data they tend to be too
  narrow."
- **A6 Mamba re-issue edge cases (R6).** A run with no `issued_at` is dropped (it
  cannot be shown not to be a late re-issue). A timestamp without a UTC offset is
  read as UTC; one with an offset is converted to UTC first. The window hour is
  the run's `window_start_utc_hour`, else the basin's, else 0. The
  `include_superseded` body shape (a top-level `runs` list of `{run, leads}`
  entries, or entries carrying the run fields directly beside `leads`) is
  accepted and only its current run is used.
- **A7 Coverage bounds (R16).** An observation exactly on a quantile counts as
  inside the interval.
- **A8 Missing forecast values.** A row whose forecast is null or NaN is skipped
  by the normalisers and by `build_pairs`; it does not reject the run.

### 4e. NSE/KGE by lead and the scatter (approved by the user 2026-12-27)

Where these conflict with R17, §4c or the text of §4, these apply.

- **B1 Shared metric definition.** `usgs_dashboard/utils/shared_metrics.py` holds
  `nse(observed, predicted)` and `kge(observed, predicted)` copied **verbatim** from
  resid-cast's `evaluation/metrics.py` (the project-wide definition). A copy, not a
  path import, because the dashboard is deployed under another user. A parity test
  compares the function source with the resid-cast checkout and skips when that
  checkout is absent.
- **B2 Lead scores.** `lead_scores` gains float columns `nse` and `kge`, per lead,
  on the pairs it is given. NaN when the lead has fewer than `MIN_PAIRS` pairs or
  the metric is undefined (e.g. constant observations). Existing columns are
  unchanged. `bucket_scores` and `skill_scores` do not gain them.
- **B3 Sample size on the axis.** In every per-lead bar figure the lead axis tick
  for a lead reads `"<lead><br>n=<pairs>"` for each lead 1–8 with at least one
  matched pair, including a lead with too few pairs to draw, so a missing bar is
  explained. (n is the same for every model: the sample is matched.) Bar x values
  stay the numeric leads. Applies to `lead_bars_figure` too.
- **B4 `lead_metric_figure(summary, metric, unit="cfs", dark_mode=False)`**, `metric`
  in `"rmse"`, `"nse"`, `"kge"`; `ValueError` otherwise. One panel, one bar trace
  per model named with the display name, `meta={"model", "metric"}` with metric
  `"RMSE"`/`"NSE"`/`"KGE"`. y title `"RMSE (<unit>)"`, `"NSE"`, `"KGE"`; x title
  "Lead (days)". RMSE converts with the unit, NSE/KGE do not. Undefined or
  insufficient leads are not drawn. NSE/KGE y range: top 1; bottom is the smallest
  drawn value less a small margin, but never below −2 (and never above −0.1), so
  one blown lead cannot flatten the rest. Trace y and hover keep the true value.
- **B5 `scatter_figures(summary, unit="cfs", dark_mode=False, log=False) -> dict`**
  `{model key: go.Figure}` in model order, for models with matched pairs; `{}` when
  there are none. x = observed, y = forecast, from `summary["matched"]` only. One
  marker trace per lead present, named `"Lead <n>"`, `meta={"model", "lead"}`,
  coloured from a sequential colourblind-safe scale so that a lead has the same
  colour in every model's figure whichever leads are present; plus one dashed line
  trace named `"1:1"`. x and y ranges are equal, and identical across the models,
  and contain every point. Axis titles "Observed (<unit>)" and "Forecast (<unit>)".
  Figure title is the display name. Legend horizontal, below the plot. Hover shows
  issue date, valid date, lead, observed and forecast. With `log=True` both axes are
  `type="log"` and pairs with a non-positive value are left out.
- **B6 Panel.** The lead-bars card is headed "Error by lead day (matched sample)"
  and holds: a `dcc.Dropdown` id `{"type": "verification-metric", "index": "lead"}`,
  options in order `mae_bias` ("MAE and bias"), `rmse` ("RMSE"), `nse` ("NSE"),
  `kge` ("KGE"), default `mae_bias`, not clearable, persisted for the session; a
  `dcc.Store` id `{"type": "verification-metric-figures", "index": "lead"}` with one
  figure per option value; and the graph, whose id becomes
  `{"type": "verification-lead-bars", "index": "lead"}` (was the string
  `"verification-lead-bars"`), initially the `mae_bias` figure.
- **B7 Scatter card** after the lead bars, headed "Observed vs forecast (matched
  sample)": a `dbc.RadioItems` id `{"type": "verification-scatter-scale", "index":
  "all"}` with `linear` ("Linear") and `log` ("Log"), default `linear`; a `dcc.Store`
  id `{"type": "verification-scatter-figures", "index": "all"}` with data
  `{"linear": [figures], "log": [figures]}` in model order; and one graph per model,
  id `{"type": "verification-scatter", "index": <model key>}`, each in its own
  column: full width on phones, side by side on large screens. With no matched
  pairs: the text "No matched forecast pairs yet." and no scatter controls.
- **B8 Switching is client-side.** Two clientside callbacks, registered only when
  verification is enabled, pick the stored figure; neither calls the server.
- **B9 Wording.** The sentence "NSE, KGE and R² are not shown…" is removed. The
  lead-bars card says that NSE and KGE compare against the observed mean of these
  two weeks, that one event or a run of steady flow can dominate them at this
  sample size, and that bars reaching the bottom edge go below −2. The link to the
  verification app stays. No model is labelled best.
- **B10 After independent review (2026-12-27).** Constant observations (or, for KGE,
  a constant forecast) are caught by value in `lead_scores`, because a rounded mean
  leaves a non-zero variance and a score near −1e30. Lead colours are strictly
  monotonic in lightness in both modes. The card says that a constant-flow lead is
  undefined and that the observed mean scores about −0.41 on KGE by convention.

## 5. Integration impact

- **Neighbours:** read-only consumer of three services. No code change in any.
- **New env vars** (`.env.example`): `USE_RECENT_VERIFICATION` (default false),
  `VERIFICATION_API_URL`, `VERIFICATION_API_TOKEN`. The token is the shared
  bearer token noted in ARCHITECTURE.md §6.10; this adds a fifth reader.
- **Config:** the §6.19 gauge list as a small JSON in `config/`, not hard-coded.
- **No** migration, timer, cron, nginx or systemd change.
- **Load on neighbours:** up to ~35 localhost calls per first open of a gauge's
  tab, then cached for an hour.

## 6. Security and data

No user data involved. Tokens come from the environment only and are never
logged. Requests go to localhost services. Nothing is written outside the
process's in-memory cache.

## 7. Failure behaviour

- One forecast service down: "ResidCast scores are unavailable right now — the
  forecast service did not respond. Other models are shown below."
- Observations unavailable: "Observed flows could not be loaded, so forecasts
  cannot be scored right now. Please try again shortly."
- Feature flag off or verification API unconfigured: the tab is not shown.
- The overlay failing never blocks the hydrograph; it is omitted and logged.

## 8. Test plan

Tests are written first by the `test-writer` agent from section 3, before any
implementation, and are not edited by the implementer.

- **Unit** (`tests/test_forecast_verification.py`): R1–R17 on hand-built pairs
  with known answers, including a case where the flattened line has zero error
  while per-lead MAE does not (pins R12).
- **Property** (hypothesis): matched-sample scores are invariant to adding a
  cell only one model has; bias of a forecast equal to observed is zero; scaling
  both series scales MAE and leaves percent bias unchanged; n never exceeds
  leads × days.
- **Adapter** (`tests/test_verification_adapter.py`): mocked HTTP, timeouts,
  401, malformed bodies.
- **Integration**: `get_recent_verification` with all three sources mocked,
  one source failing, observations failing (R24, R25, R26).
- **Viz/layout**: overlay off by default, traces absent from the cached base
  figure (extends `test_plot_cache_render_time_forecasts.py` expectations in a
  new file), tab ids present, existing ids unchanged (`test_layout_ids.py`).
- **Hydrology checks**, reviewed by `hydro-data-scientist` before step 3:
  the lead-day definition across the three sources' day boundaries
  (ARCHITECTURE.md §5), daily-mean versus instantaneous values, the persistence
  reference using only data available at issue time (no leakage), mean versus
  q50, provisional observations.
- **Mutation**: `mutation-evaluator` on `forecast_verification.py` after
  implementation, reporting plausible versus correct separately.

## 9. Steps

Each step is one or more commits and ends with its validation.

0. `docs:` this plan. Hydrology review of the lead-day and persistence
   definitions. Confirm on live data that the three endpoints return what the
   table in section 4 says (read-only curl; record payload shapes as fixtures).
1. `test:` test-writer produces the unit and property tests for the pure module.
2. `feat:` `forecast_verification.py` — pairs, matched sample, scores.
   Validation: step 1 tests pass; mutation evaluation.
3. `test:` then `feat:` verification adapter and the Mamba issues method.
4. `test:` then `feat:` `data_manager.get_recent_verification` with caching and
   partial-failure handling.
5. `test:` then `feat:` tabs in the detail panel and the verification tab:
   scorecard, per-lead bars, error grid, Mamba coverage. Validation: local run
   with auth stubbed, screenshots in light and dark.
6. `test:` then `feat:` plot overlay — mean lines and one envelope.
   Validation: plot-cache tests still pass; visual check.
7. `docs:` CLAUDE.md section, `.env.example`, ARCHITECTURE.md edge table.
8. Decision point: keep, move into the verification service, or drop.

## 10. Rollout and rollback

Stays on `experiment/forecast-verification`; nothing is pushed or deployed until
asked. If deployed, it ships with `USE_RECENT_VERIFICATION=false` and is turned
on in the deployed `.env`. Rollback is setting the flag to false and restarting
`streamflow-dashboard.service`; there is no data to undo. No scheduled job.

## 11. Risks and open questions

- **Q1 Audience.** Answered 2026-12-24: internal only. A public audience
  would need precomputed results.
- **Q2 Window and leads.** Default: 14 valid days, leads 1–8, buckets 1–3 and 4–8.
- **Q3 Network-wide scoreboard (deferred by the owner 2026-12-24).** Pooling all overlapping gauges (about 129 for a
  three-way comparison) is the only view that can support "best lately", but it
  is thousands of calls and cannot be on demand. Default: defer; if wanted, build
  it as a nightly parquet from the dashboard's existing 01:00 UTC rebuild job.
- **Q4 Long-term home.** Default: if kept, move pairing and scoring into the
  verification service, which first needs the §6.12 and §6.13 fixes.
- **Q5 Which ResidCast variant.** Stations can carry several models. Default:
  the one the service's selection mode serves; others ignored.
- **Risk: small samples.** Fourteen days at one gauge is one weather regime.
  Mitigated by n on every number, no "winner" label, and no NSE/KGE at this sample size.
- **Risk: day boundaries.** Three conventions share one column upstream. A
  one-day misalignment would look like a lead-dependent bias. Step 0 review.
- **Risk: thin early history.** Mamba has about ten issue dates today, so long
  leads have few pairs until early January.
- **Risk: station overlap.** Three-way comparison exists only where a gauge has
  all three; many gauges will show two models or one.
