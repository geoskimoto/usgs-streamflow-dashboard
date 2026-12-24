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
  and the tab says so.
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
  visibly empty rather than zero. NSE, KGE and R² are not reported; the tab says
  why and links to the verification app.

Plot overlay
- **R18** A "Recent performance" control, default off, adds for each available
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
`MIN_SKILL_DATES = 10`, `MIN_CALIBRATION_DATES = 30`, `QUANTILE_COLUMNS =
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
  unreadable file means no gauge is listed.
- Only `"ok"` results are cached, per (site_id, agency), for 3600 s
  (`time.monotonic`), so a second call inside the hour makes no HTTP request.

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
