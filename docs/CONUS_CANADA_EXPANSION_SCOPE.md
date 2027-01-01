# Scoping: expanding to the rest of CONUS and Canada

Measured 2026-12-31 / 2027-01-01. Scoping only: nothing was built or changed.
**[M]** = measured here or in an existing project record. **[E]** = estimate, with the arithmetic shown.
Counts are snapshots; re-check them before relying on them.

## 1. Short answer

It is feasible, and the forecast model is not the obstacle.

- **Mamba already knows most of the basins.** It was trained on 15,319 basins, 12,192 of them in North
  America. About **4,800** of those have a gauge reporting today and the record needed to output flow,
  against 512 forecast now. No retraining is needed to *produce* forecasts there. Their skill outside
  the Northwest has never been checked.
- **Model time is small.** Of the daily ~45 minutes, about 100 seconds is the model. The rest is
  mostly fetching and preparing weather.
- **Storage is solvable with a different layout.** Done the way it is now, the database would grow from
  26 GB to roughly 95-120 GB, and the server has 43 GB free. Keeping full history in compressed files and
  only recent years in the database (section 5, chosen 2027-01-01) brings that to about 15 GB, plus yearly growth.
- **Images and observation pulls are the slow parts.** At today's speed an image round would take about
  3 hours, and the Canadian pull about 3 hours. Both need a different method, not just a bigger server.
- **Other centers' forecasts are easy to pull but patchy.** Only 2,363 of 8,022 forecast-capable points
  had a live forecast on January 1, and most run 3-7 days, not NWRFC's 10.

**The plan is two phases, decided by the owner 2027-01-01: CONUS first, then Canada** (section 9).

**One thing is worth doing early:** NOAA serves only the current forecast, so history from other centers
can never be recovered later. Starting a small archive now costs about 2 GB a year and is what any
future scoring or ResidCast expansion would depend on.

## 2. How many stations

| | Today | CONUS + Canada | Growth |
|---|---|---|---|
| USGS daily discharge, reporting in the last 30 days | 765 active (2,890 configured) | 8,277 | ~11x |
| Environment Canada real-time stations | 297 active (307 configured) | 2,627 (some may be level-only) | ~9x |
| River forecast points, live on Jan 1 | 359 NWRFC (369 configured) | 2,363 across all 13 centers | ~6.5x |
| River forecast points, could have a forecast | 617 NWRFC | 8,022 | ~13x |
| Mamba basins | 512 | ~4,800 | ~9x |

All counts [M] except Mamba's ~4,800 [E]: 3,861 US and 1,117 Canadian gauges are both known to the model
and reporting (4,978). Nearly all have a record starting before October 2017, used here as a stand-in for
the required 2001-2018 record. Checked against the current product, that test was right for 327 of 339
Northwest US gauges and 49 of 49 in BC.

## 3. Forecasts from other centers

One NOAA API serves every center, in the same format DataOps already reads. [M]

| Center | Live Jan 1 | With flow | Could have one | Typical length | Time step |
|---|---|---|---|---|---|
| NWRFC (Northwest) | 359 | 311 | 617 | 9.7 days | 6 h |
| CBRFC (Colorado) | 311 | 309 | 381 | 6.8 | 1 h |
| CNRFC (California-Nevada) | 287 | 275 | 382 | 4.6 | 1 h |
| LMRFC (Lower Mississippi) | 275 | 204 | 567 | 4.9 | 6 h |
| OHRFC (Ohio) | 234 | 177 | 883 | 4.9 | 6 h |
| MARFC (Middle Atlantic) | 230 | 162 | 723 | 2.9 | 6 h |
| SERFC (Southeast) | 217 | 185 | 951 | 4.9 | 6 h |
| NERFC (Northeast) | 215 | 158 | 350 | 2.8 | 6 h |
| WGRFC (West Gulf) | 80 | 55 | 554 | 4.9 | 3 h |
| ABRFC (Arkansas-Red) | 46 | 44 | 338 | 5.0 | 6 h |
| NCRFC (North Central) | 42 | 41 | 1,014 | 7.0 | 6 h |
| APRFC (Alaska-Pacific) | 42 | 0 | 217 | 4.1 | 1 h |
| MBRFC (Missouri Basin) | 25 | 24 | 1,035 | 4.9 | 6 h |
| **Total** | **2,363** | **1,945** | **8,022** | | |

"Live" is a winter snapshot from one day. Length and time step are medians of 5-8 sampled points per
center. A further 10 capable points have no center listed, so the rows add up to 8,012.

What this means:

- **Many points forecast only part of the year or around high water.** The low NCRFC and MBRFC counts
  fit that, but it was not confirmed. Coverage should be counted again in spring.
- **About 18% are stage only.** They must be labelled as stage, never converted silently. The
  defect to avoid repeating, found in December 2026, is ARCHITECTURE.md section 6.19 (stage stored as discharge at 30 gauges);
  select on the unit, never on position.
- **Issue times differ.** Sampled times ran from about 12:00 to 22:00 UTC, so one midday pull would not
  serve every center. CNRFC's sampled forecasts were all issued at 21:00.
- **Each point needs its USGS match.** The Northwest crosswalk has needed repeated hand correction; a
  national one needs an automatic check and a list of unresolved points.
- **Canada has no equivalent here.** Provinces run their own forecast offices. They were not
  investigated, so in Canada Mamba may be the only forecast.

**Pull time:** 369 points take 28 s [M]. At that rate 2,363 take ~3 minutes and all 8,022 ~10 [E].
NOAA's list call returns all 13,079 gauges with their forecast status in one 13 MB request [M], so only
live points need fetching.

## 4. Observed data

| Pull | Today [M] | Expanded at today's speed [E] | What to do |
|---|---|---|---|
| USGS daily (twice a day) | 12.9 min | 37 min to 2.3 h | Many gauges per request, and a shorter look-back |
| Environment Canada (once a day) | 21 min | ~3.0 h | Bulk files instead of one station at a time |

The USGS range depends on whether time follows configured stations (2,890 to 8,277) or active ones
(765 to 8,277); this was not separated. Canada is 2,627/307 x 21 min.

- **USGS limits:** the newer USGS API allows 50 requests an hour without a key (project record). A free key
  is needed at this scale. The older service shuts down 2027-02-22, so build only on the new one.
- **Canadian history:** the real-time service keeps about 30 days. Older approved data comes from
  the HYDAT database, which ends about a year back, so a gap between the two is likely at new stations.
- **Backfill:** the US record alone is about 158 million daily values [M]. It should be loaded from
  bulk downloads, once, over several days, straight into the history files (section 5).

## 5. Storage

**Chosen approach (owner, 2027-01-01):** full history in compressed files, recent years in the database.

1. **History: one compressed Parquet file per station**, holding the full daily record. Old values rarely
   change and the dashboard reads one station at a time, which suits files.
2. **Database: the last 3 years of observations**, where values are still being revised and where the map
   and scoring read across stations.
3. **Percentiles: store each station's thresholds, not a row per station per day.** The day's color is
   worked out from them. Daily rows are kept for the same 3 years, so the map's date picker stays fast.
4. **Refresh the full history about once a year** to pick up late corrections by USGS and Environment
   Canada.

| | Today [M] | Same layout, CONUS + Canada [E] | Chosen layout, CONUS [E] | Chosen layout, + Canada [E] |
|---|---|---|---|---|
| Observations in the database | 13 GB | ~70 GB | ~3.5 GB | ~4.5 GB |
| Daily percentiles in the database | 10 GB | ~23 GB | ~2.5 GB | ~3 GB |
| River forecasts so far | 3.1 GB | 3.1 GB | 3.1 GB | 3.1 GB |
| History files | none | none | ~1.5 GB | ~2 GB |
| Plots, thresholds, PNGs | under 0.1 GB | ~1 GB | ~1 GB | ~1 GB |
| **Total** | **26 GB** | **~95-120 GB** | **~12 GB** | **~14 GB** |
| Growth a year | | +10-15 GB | +6-10 GB | +7-11 GB |

How the numbers were made:
- **Files:** 8.5 bytes per daily value [M], from compressing 250 real station records (7.3 million values).
  CONUS has about 158 million values, so ~1.3 GB, plus the stations already held. Only date and flow were included;
  keeping quality codes adds a little.
- **Database:** ~370 bytes per observation and ~265 per percentile row, indexes included [M], times 3 years of days.
- **Growth** is almost all forecasts: 2-6 GB a year from river centers and 4-5 GB from Mamba. Observations and
  percentiles stop growing, because days older than 3 years leave the database.

**What this changes**
- **A larger disk is no longer a precondition for CONUS.** The pilot should confirm the sizes.
- **DataOps must read history from two places.** Its API should hide this, so the dashboard, ResidCast and
  Mamba keep asking one question and get one series. This is the main work.
- **Values older than 3 years leave the database only after** their file has been written, read back and compared
  row by row. Nothing is deleted before that check passes.
- **Coloring the map for a date more than 3 years ago becomes slower**, since it must read many files.
  Options: accept it, or limit the picker.
- **Space is not returned by deleting rows alone.** The tables must be rebuilt once, which needs free
  space for the copy and a short pause in writes.
- **Moving today's stations first** would free about 21 GB [E] and prove the design before any new station is added.

**Backups:** the database is not backed up today (ARCHITECTURE.md section 6.1, an accepted exposure). The
history files are small enough to copy off the server easily. The forecast archive deserves it most, because NOAA
forecasts cannot be downloaded again.

## 6. Mamba

| Step | Today | For ~4,800 basins | Scales with basins? |
|---|---|---|---|
| Model, 8 versions | ~100 s [M] | ~16 min [E] on the same card | Yes |
| ECMWF download | ~10 min, 3.3 GB [M] | Same | No: the files are already global |
| Recent weather, basin averages, packing | the rest of ~45 min | Not measured | Partly |
| **Whole run** | **~45 min [M]** | **about 1-2 h [E], low confidence** | |

The card is a 6 GB RTX 2060 in the GPU desktop. The run starts at 10:30 UTC, so 2 hours would finish
about 12:30 (4:30 am PST), which still fits the 8 am goal. **The first step should be to time each stage
of one daily run**, because the largest block has never been broken down.

Real work, in order of importance:

1. **Check its skill elsewhere.** It was validated and calibrated only on Northwest and BC basins.
   Southeastern rain-driven rivers, desert washes and Prairie rivers behave differently. Existing results
   already show more dependence on the weather forecast in rain-driven basins. The test must use years
   after training (WY2019 on) and report by region. Regions that fail should not be shown.
2. **Redo the calibration.** The final quantile adjustment was fitted on 401 Northwest and BC basins.
3. **Extend the weather inputs.** The ECMWF step crops to the Northwest. The product used to fill the
   last few days (URMA) covers CONUS and only part of Canada, so northern stations need a
   substitute. Basin averages and time zones are needed for every new basin.
4. **Mark regulated rivers.** The model does not represent dam operations.
5. **Remove the single point of failure.** One desktop at one house would serve a continental product. It
   already ran about 9 hours late on December 27, apparently after a power outage. A rented GPU is an option, and storage of
   results does not depend on where the model runs.

**Beyond ~4,800:** another 4,416 reporting US gauges are not known to the model, 3,699 of them with a
long enough record. Each needs a basin outline and 23 attributes. Treat that as a later phase. Ungauged
basins are a separate problem (HANDOFF-nwrfc-domain-extension.md).

## 7. Plots, images and the website

| | Today [M] | ~6,500 stations at today's speed [E] |
|---|---|---|
| Plots | 334 s for 645 | ~55 min |
| PNGs | 1.27 s each, 3 workers | ~2.3 h |
| **One round** | **~20 min [E]** | **~3.2 h, twice a day** |

6,500 is a guess at the union of Mamba basins and live forecast points; the overlap was not measured.
The PNG rate comes from 142 stations without current flow, so the real one may differ.

Options, best first:
1. **Make the image when someone first hovers, then keep it** until a new forecast arrives. Most
   stations are never looked at on a given day. About a second's wait on first hover.
2. **Rebuild only stations whose forecast changed**, with popular ones made ahead of time.
3. **A lighter drawing library** for the PNGs. Likely several times faster; not tested.

The website needs changes too:
- The map would hold about 11,000 points, against under 5,000 now. It probably needs grouping or
  loading by region. Not tested.
- The region is hard-coded: `TARGET_STATES`, the map center and the Northwest station file in
  `usgs_dashboard/utils/config.py` and `data_manager.py`.
- Text and logic say "NWRFC" and "Pacific date" throughout. Issue dates need each station's own time zone.

## 8. What is not included: ResidCast

ResidCast learns from archived NWRFC forecasts. No such archive exists here for the other centers,
so it stays in the Northwest until one is collected. It takes 40-47 minutes for 251 stations now.

## 9. Plan: CONUS first, then Canada

| | Today | After phase 1 (CONUS) | After phase 2 (+ Canada) |
|---|---|---|---|
| US gauges reporting | 765 | 8,277 | 8,277 |
| Canadian stations | 297 | 297 | 2,627 |
| Live forecast points (Jan 1) | 359 | 2,321 | 2,321 |
| Mamba basins | 512 | ~3,800 [E] | ~4,800 [E] |
| Storage, chosen layout (section 5) | 26 GB | ~12 GB [E] | ~14 GB [E] |
| Mamba model time, same card | ~100 s | ~12 min [E] | ~16 min [E] |
| Image round at today's speed | ~20 min | ~2.5-3 h [E] | ~3-3.5 h [E] |

Phase 1 keeps the 69 BC basins already running; Alaska's 42 live points are left out. **Phase 1 carries most of the cost:** the storage change, images on demand, the map and the
skill check all have to be solved for CONUS. Canada then adds stations to a system that already works,
plus three problems of its own.

### Phase 1: CONUS

| Step | What | Gate to continue |
|---|---|---|
| **1a. Archive now** | Save every live forecast from all centers, twice a day. No display. | None: history is lost each day it waits |
| **1b. Find out** | Time each Mamba stage. Score Mamba by region on past data (section 12). Recount live forecasts in spring. | Skill is acceptable in at least some regions |
| **1c. New storage layout** | Move today's stations to history files plus 3 years in the database; compute percentiles from thresholds | Files match the database row for row; dashboard, ResidCast and Mamba inputs unchanged |
| **1d. Pilot** | California-Nevada or Colorado, end to end: observations, forecasts, Mamba, map, images on demand | Runs for a month without hand work |
| **1e. Infrastructure** | Bulk pulls, backups of the files and forecast archive, more disk only if the pilot shows a need | Pilot data fits with room to spare |
| **1f. Roll out** | Region by region | Each region passes its own skill check |

**Why California-Nevada or Colorado first:** their forecasts are nearly all flow (275 of 287 and 309 of
311), dashboard states already include CA, NV, UT, AZ and CO, and the hydrology is the closest step from
the Northwest. Heavy regulation is the main drawback.

### Phase 2: Canada

| Step | What | Gate to continue |
|---|---|---|
| **2a. Observations** | Bulk pull instead of one station at a time; join HYDAT history to the real-time feed | Full pull in under ~30 minutes |
| **2b. Recent weather for the north** | URMA's rain grid stops at about 57 N, and its other fields stop further south in places. Choose a substitute and test it. | No clear loss of skill on BC basins, where both can be compared |
| **2c. Mamba** | ~1,050 more basins, scored by region. River ice needs its own check: winter flows are often estimated. | Each region passes |
| **2d. Official forecasts** | Look into the provincial forecast offices. NOAA has none for Canada. | Optional; Mamba can stand alone |

To keep phase 2 cheap, phase 1 should avoid US-only assumptions: agency codes, time zones, units and
drainage areas should be handled per station from the start.

## 10. Decisions for later

1. Who is this for, and how many people? One user and a public national site need different servers.
2. Is the goal every gauge, or only places with a forecast? Forecast-only is perhaps 6,500 stations rather than ~10,900 (the same guess as section 7).
3. ~~Full period of record, or 1980 onward?~~ Decided 2027-01-01: full record, in files (section 5).
4. Stay on the home GPU, or pay for a rented one?
5. Should regions with weak Mamba skill be hidden, or shown with a warning?

## 11. Not measured

Server and GPU prices; map speed with 11,000 points; each Mamba stage; provincial Canadian forecasts;
overlap between forecast points and Mamba basins; seasonal forecast coverage; licence terms for public
redistribution of each source, GloFAS's included.

## 12. ECMWF

"ECMWF forecasts" can mean two different things. Both reach all of CONUS and Canada.

**Weather forecasts: already in use.** They drive Mamba. Each day's files are global and are cropped to the
Northwest after download, so expanding needs no extra download. Only the crop and basin averages change.

- **The past is archived publicly**, so nothing needs saving now. This project has already downloaded daily
  runs back to 2024-03-06 from a public mirror. [M]
- **That archive is what makes the regional skill check (step 1b) possible.** But only Northwest and BC basin
  averages were kept, so the runs must be downloaded again. All 962 took about 7 days at 7.3 GB each; every third one
  took about 2.3 days and is probably enough [M, project record]. The URMA history needs the same check.
- **Do it once:** average over CONUS and Canadian basins in the same pass, so phase 2 needs no second
  download.

**River forecasts (GloFAS): not in use.** ECMWF runs this global flood model for Copernicus. From its dataset page, read 2027-01-01:

- About 5 km grid, daily flow, 15 days ahead, 51 members, one run a day. Version 5.0 began 2026-12-09.
- Forecast archive from 2023-07-26, so this also needs no saving now.
- Open-Meteo offers it per location through a simple API (free without a key for non-commercial use), but
  its page still describes version 4.

It would be a useful fourth model: an independent comparison for Mamba, and the only other forecast found so far for most of
Canada. Limits: each gauge must be matched to the right grid river by drainage area, small
basins are poorly resolved at 5 km, and it is not corrected to local gauges here, so raw flows can be biased.
Those last two are general expectations, not tested. Its licence, accuracy and release time were not confirmed.

**Suggestion:** score GloFAS beside Mamba in step 1b, and display it only if it earns a place.

## 13. Sources

- NOAA: `api.water.noaa.gov/nwps/v1/gauges` (all gauges, status) and `/gauges/{id}/stageflow/forecast`.
- USGS: `waterservices.usgs.gov/nwis/site`, daily mean discharge (00060, 00003), by state.
- Environment Canada: `api.weather.gc.ca/collections/hydrometric-stations`, active and real-time.
- GloFAS: `ewds.climate.copernicus.eu/datasets/cems-glofas-forecast`, `open-meteo.com/en/docs/flood-api`.
- Mamba: `precip-runoff-models/tracks/caravan_ensemble/` `FINDINGS.md`, `ops/RUNBOOK.md`, `configs/`.
- Stack: `~/projects/ARCHITECTURE.md`, `HANDOFF-nwrfc-domain-extension.md`, `BACKLOG-2026-12-16.md`.
- File size per value: 250 files in `resid-cast/cache/observations`, rewritten in memory with zstd.
- Sizes and times: `streamflow_db` and `resid_cast` tables, `data_pull_logs`, rebuild output of 2026-12-31.
