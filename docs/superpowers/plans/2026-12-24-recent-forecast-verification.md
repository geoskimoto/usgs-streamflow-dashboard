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

Definitions used below. A **pair** is one (model, issue date, valid date,
forecast cfs, observed cfs). **Lead day** = valid date − issue date in calendar
days, with the issue date taken as the Pacific calendar day; it is recomputed
here for every source, never read from a source's own lead field. The **common
leads** are 1–8.

Pairs
- **R1** For a gauge, pairs are built for each available model among NWRFC,
  ResidCast and ECMWF-Mamba, for valid dates in the last 14 complete days.
- **R2** Only leads 1–8 are used. Lead 0 and leads above 8 never enter any line,
  band or score.
- **R3** The current local day and any day without a daily-mean observation are
  excluded. A forecast with no observation yet is never scored.
- **R4** ECMWF-Mamba uses its **mean** series for every line and score in this
  feature. q50 is not substituted. Quantiles are used only for coverage (R14).
- **R5** A superseded Mamba run is never used; only the current run per issue date.
- **R6** A ResidCast run whose `correction` is not `corrected` contributes no
  ResidCast pairs for that issue date (it is raw NWRFC, not a correction).
- **R7** Forecast and observed values are compared in cfs; display follows the
  existing cfs/cms toggle through the existing unit helpers.

Comparison sample
- **R8** Any score that compares models is computed on the **matched sample**:
  the (valid date, lead) cells for which every compared model has a pair. A model
  missing a run does not get an easier or harder set than the others.
- **R9** Every score is shown with its n. A score with n below a configured
  minimum (default 5) is shown as "insufficient data", not as a number.
- **R10** Scores are computed from pairs. No score is ever computed from the
  flattened line of R16.

Scores (tab)
- **R11** Per model and per lead 1–8: bias (mean of forecast − observed, cfs),
  percent bias, MAE and RMSE.
- **R12** Per model and lead bucket (1–3, 4–8): the R11 metrics plus MAE skill
  against persistence (last observation available before the issue date, held
  flat) and MAE skill against NWRFC. Skill = 1 − MAE_model / MAE_reference.
- **R13** An error grid per model: issue date × lead, value = signed percent
  error, on a diverging colour scale centred on zero, with unscored cells
  visibly empty rather than zero.
- **R14** For ECMWF-Mamba only: the share of observations inside q25–q75 and
  inside q05–q95, per lead bucket, with n and the nominal 50% / 90% beside them.
- **R15** NSE, KGE and R² are **not** reported in this feature. The tab says
  why (sample too small) and links to the verification app for them.

Plot overlay
- **R16** A "Recent performance" control, default off, adds for each available
  model a line over the last 14 complete days: for each valid date, the mean of
  that model's forecasts at leads 1–8.
- **R17** With the overlay on, the selected model also shows a band: for each
  valid date, the min and max of its forecasts at leads 1–8. One band at a time.
- **R18** A valid date with fewer than 8 leads available still draws, and its
  hover text states how many leads it is built from.
- **R19** Overlay traces are drawn at render time by the forecast-layer path and
  are never written to the plot cache or a hover PNG.
- **R20** Overlay colours come from theme tokens and stay distinct from the
  existing forecast traces in light and dark themes.

Tab and failure
- **R21** The detail panel has two tabs, "Period of record" and "Forecast
  verification". Nothing for the verification tab is fetched until it is opened.
  Existing period-of-record behaviour and component ids are unchanged.
- **R22** A gauge with only one model shows that model's scores and states that
  no comparison is available. A gauge with none shows a plain "no forecasts are
  verified for this gauge" message.
- **R23** If a forecast service is unreachable, the tab still renders the models
  that did load and names the one that did not. If observations are unavailable
  the tab shows a single friendly message and no scores.
- **R24** A gauge on the known stage-as-discharge list (ARCHITECTURE.md §6.19)
  shows a warning that NWRFC and ResidCast values there are unreliable.
- **R25** Results for a gauge are cached for at most one hour and the tab shows
  the newest issue date each model's scores include.

## 4. Design

Everything is on demand, read-only, and inside the dashboard.

Data sources (all existing, all over HTTP, none modified):

| Model | Source | Notes |
|---|---|---|
| NWRFC | verification API `GET /api/v1/daily/stations/{id}/timeseries/?run_date=` | Daily values per run, 14 days of runs retained. Run list from `/daily/runs/`. |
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
archives deepen; R8, R9 and R18 make that visible rather than misleading.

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

- **Unit** (`tests/test_forecast_verification.py`): R1–R15 on hand-built pairs
  with known answers, including a case where the flattened line has zero error
  while per-lead MAE does not (pins R10).
- **Property** (hypothesis): matched-sample scores are invariant to adding a
  cell only one model has; bias of a forecast equal to observed is zero; scaling
  both series scales MAE and leaves percent bias unchanged; n never exceeds
  leads × days.
- **Adapter** (`tests/test_verification_adapter.py`): mocked HTTP, timeouts,
  401, malformed bodies.
- **Integration**: `get_recent_verification` with all three sources mocked,
  one source failing, observations failing (R22, R23, R25).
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
  Mitigated by n on every number, no "winner" label, and R15.
- **Risk: day boundaries.** Three conventions share one column upstream. A
  one-day misalignment would look like a lead-dependent bias. Step 0 review.
- **Risk: thin early history.** Mamba has about ten issue dates today, so long
  leads have few pairs until early January.
- **Risk: station overlap.** Three-way comparison exists only where a gauge has
  all three; many gauges will show two models or one.
