# One color per forecast model + hover PNGs with every forecast

Status: approved by the owner 2026-12-31 (colors everywhere; all four readability changes).
Level: Ordinary (tests first by a separate agent, targeted runs, full suite once at the end).

## Requirements

### C. Colors: one hue per model, everywhere

| Model key | Light + PNG | Dark |
|---|---|---|
| `nwrfc` | `#7B2D8E` | `#B86AD4` |
| `resid_cast` | `#E69F00` | `#C98500` |
| `ecmwf_mamba` | `#009E73` | `#12A57A` |

- **C1** `plot_theme.VERIFICATION_COLORS` / `verification_colors(dark)` hold exactly these values.
  `--verif-*` in `assets/theme.css` (both themes) match them.
- **C2** On the light figure the newest run is drawn in the model's color: NWRFC
  (`_add_forecast_overlay`), ResidCast `selection/composite` (`_add_resid_cast_overlay`), and the
  Mamba q50 line (`_add_ensemble_overlay`). Mamba's fan bands are the same green with the existing
  alphas; its mean stays long-dashed in a different shade of green from q50.
  Older runs stay lighter tints of the same hue, distinct from the newest.
- **C3** `add_recent_performance_overlay` draws each model's recent-mean line, markers and band in that
  same model color. This **reverses R22** of the 2026-12-24 plan ("must not reuse a forecast
  color"): sharing the color is now the point, and dash + markers tell the two apart (forecast solid,
  recent mean `dash='dot'`, `mode='lines+markers'`). `VERIFICATION_FALLBACK_COLORS` is removed.
- **C4** `apply_theme(fig, dark=True)` turns the light model color into the dark one on line and marker
  of forecast and recent-mean traces. Only traces identified by `meta['model']` (one of the three keys)
  change; other traces that happen to use the same hex do not. `dark=False` changes nothing.
  The newest-run forecast traces and the Mamba q50 therefore carry `meta={'model': <key>}`.

### P. Hover PNG content (`manage_cache._rebuild_png_one`)

- **P1** Every latest forecast the station has: newest NWRFC run, newest ResidCast run, Mamba **median
  only** (no quantile bands, no mean). Any subset may be missing; the rest still draw. The blended
  forecast is not drawn (inert at every station).
- **P2** New `_add_dated_resid_cast_forecast(fig, vm, dm, site_id) -> bool`, same contract as the
  NWRFC function: fetches `dm.get_resid_cast_forecasts(site_id, num_runs=5, display_unit='cfs')`, selects with
  `png_cache_manager.select_newest_run`, draws with `vm._add_resid_cast_overlay`, stamps
  `meta[FORECAST_META_KEY] = {'issue_date': ISO, 'source': 'ResidCast'}`, adds its dated key entry.
  A fetch failure, no run, or no trace returns False and leaves `fig` untouched; never raises.
- **P3** New `_add_recent_means(fig, vm, dm, site_id) -> list[str]`: calls
  `dm.get_recent_verification(site_id)`, draws through `vm.add_recent_performance_overlay` on a scratch figure and keeps
  only the `kind == 'line'` traces (never the min-max band). Returns the model keys drawn, `[]` when
  the feature is off, there is no data, or anything fails. Never raises. These traces are not
  stamped as forecasts: they sit on past dates and the guard does not apply.
- **P4** `forecast_drawn` in the return tuple still reports NWRFC only.
- **P5** The publish guard in `png_cache_manager.save` is unchanged.

### R. Hover PNG readability

- **R1 y-axis** Upper limit = 1.10 x the largest value inside the x-window among: the current water
  year line, the real-time line, the drawn forecasts and recent means. Percentile bands and the
  long-term mean/median do **not** count and may run off the top. Lower limit 0. A very small stream
  stays readable: the floor on the upper limit is 1 cfs, not 100. If none of those series has a value
  in the window, fall back to the maximum over all traces.
- **R2 x-window** 16 days back to 15 days ahead of today, clipped to the water year.
- **R3 key** Replaces the boxed labels. One unboxed annotation per model drawn, above the plot area (paper
  y >= 1) so it never covers data: a colored line sample then the text in dark ink, not the series
  color: `NWRFC · 2026-12-30`, `ResidCast · 2026-12-30`, `ECMWF-Mamba median · 2026-12-30`. Dates are ISO because the
  publish guard matches on them. When any recent mean is drawn, one more entry containing
  `recent mean` explains the dotted style. A model with a recent mean but no latest forecast gets its own entry,
  `<model> · recent mean only`. Entries never share a position, and slots fill in order, so a
  Mamba-only station has no gaps. The top margin makes room.
- **R4 dates** Tick labels are calendar dates (`Dec 31`), every 5 days, today always one of them; never
  day-of-water-year numbers. The axis title is `Date`.

### S. Station selection (added 2026-12-31: "all stations with forecasts, not just NWRFC")

- **S1** `rebuild_plots` and `rebuild_pngs` accept `--all-forecasts` (`args.all_forecasts`, default False), mutually exclusive with
  `--nwrfc` and `--site`. It selects every dashboard station with a forecast from **any** source:
  `dm.get_forecast_station_ids() | dm.get_product_a_station_ids()`, intersected with the ids of
  `dm.load_regional_gauges()`. A Mamba-only station (Canadian ids such as `08NA002` included) is selected. Never
  the raw NWRFC crosswalk, which lists ~900 stations that have no forecast.
- **S2** `_build_station_list` implements it from `getattr(args, "all_forecasts", False)`; both commands pass it through.
  One source returning an empty set does not drop the other's stations, and logs a warning naming the empty source.
- **S3** Existing flags keep their meaning: `--nwrfc` is still `config/resid_cast_stations.json`, `--forecast` still the crosswalk
  union, and neither calls `get_product_a_station_ids`. No flag on `rebuild_pngs` still means every JSON-cached station.
- **S4** A Mamba-only station publishes a PNG with Mamba alone (already P1).

Measured on 2026-12-31: 648 stations, up from 249 with `--nwrfc`; 353 of them Mamba-only.

## Unchanged
Image size (462x268), JSON plot cache contents, the interactive plot's traces and defaults, scoring.

## Steps
1. Tests from this document (test-writer agent). 2. Colors (C1-C4). 3. PNG content and layout.
4. Docs: `CLAUDE.md`, `DISPLAY_BEHAVIOR_SPEC.md`. 5. Real renders checked by eye; full suite.

## Known costs and limits
- Recent means add about 1-4 s per station to the nightly `rebuild_pngs` (measured on 5 gauges).
- They appear only where `USE_RECENT_VERIFICATION` is on in the environment running the rebuild.
- `get_recent_verification` is called from several worker threads; its cache cleanup must iterate over a copy.
- Backlog: in the first two weeks of October recent dates belong to the previous water year, so the recent-mean line can jump
  across the axis (already true on the main plot). The inert blended palette is purple, close to NWRFC;
  pick another hue before switching the blend back on.

### S (continued). ResidCast always comes with NWRFC (owner, 2026-12-31)

ResidCast corrects the NWRFC forecast, so no station may have one without the other.

- **S5** `data/nwrfc_usgs_crosswalk.json` agrees with `config/resid_cast_stations.json`: for every config station
  with models, the crosswalk maps its `nwrfc_id` to that same USGS id. Six codes were assigned to a neighbouring
  gauge and are corrected: HAHW1 12105900, BELM8 12353000, DGGI1 13052200, HALI1 13139510, MFPI1 13237920,
  MCZO3 14163900 (checked against NWRFC's own station names). The gauges they were on no longer resolve to them:
  12340500 resolves to ABOM8, 13055000 to TEAI1, 13246000 to BNKI1, 14162500 to VIDO3, 12106700 to GPUW1, in both
  `db_adapter._get_nwrfc_code` and `RecentVerificationClient.nwrfc_id_for_site`.
- **S6** The hover PNG skips a ResidCast run whose last forecast day is before today: no trace, no key entry, returns False.
  (12149000 has one from 2026-09-22 and no NWRFC runs; the line is outside the window but the key would still list it.)
- **S5b** For every config station with models, both resolvers return exactly the config's `nwrfc_id`. Seven more stations shared
  their gauge with a code NWRFC names as a different place, and the winner depended on file order. Those codes are
  removed from the crosswalk (their true gauge is not established, and no gauge is better than a wrong one): ARLW1 (12167000),
  CTAW1 (12026400), CSDI1 (13247500), CENW1 (12025000), MYKO3 (14018500), HLKW1 (12484500), RSBO3 (14312000).
- Consequence for tests: 12340500 has a single code (ABOM8), so it is no longer an example of an ambiguous gauge in
  `tests/test_recent_verification_client.py`; 12395500 still is.
- **S5c** (owner, 2026-12-31) CLFW1, "Naches River near Cliffdell", is removed from the crosswalk: it was on 12488500 (American
  River). Both resolvers return AMRW1 for 12488500, which has no runs today, so that gauge shows no NWRFC forecast.
  12395500 is then the remaining ambiguous-gauge example in `tests/test_recent_verification_client.py`.
- Not fixed: 12161000 has two plausible codes (GFLW1, SSFW1).

### N. Stations with a forecast but no flow data this water year (owner, 2026-12-31)

142 of the 645 forecast stations have no observation since October 1, so `rebuild_plots` cannot build their base plot and they
got no PNG. They must get one, with no special note on the image.

- **N1** `_rebuild_png_one`: when there is no JSON plot cache entry and `dm.get_current_year_data(site_id)` returns an **empty
  DataFrame**, the base is built in memory with `vm.create_water_year_base(...)` from `dm.get_flow_statistics(site_id)` (historical
  bands, mean, median) and the forecasts are drawn as usual. Status `rebuilt`. A station without history gets forecasts alone.
- **N2** That base is **never saved** to the plot cache: the app serves a cached plot on click, and it would replace the
  period-of-record view these gauges fall back to.
- **N3** If no forecast is drawn on it, nothing is published: status `no_json`, `save` not called.
- **N4** Unchanged: a station whose JSON entry is missing although it has current data (any non-empty or non-DataFrame result) is still
  `no_json`, with no forecast fetched. A JSON entry, when present, is always used.
- **N5** `_rebuild_plot_one` returns status `no_data` (not `error`) for a station without current data, logged below WARNING.
  `cmd_rebuild_plots` counts and prints it separately and it does not make the command exit 1; real errors still do.
