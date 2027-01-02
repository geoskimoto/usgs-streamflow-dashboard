# Dashboard Display Behavior Specification

> **Purpose:** This document defines the _intended_ behavior for station classification, map display, filter logic, and plot rendering. All future code changes must be validated against these definitions. When a change causes behavior that contradicts this spec, that is a regression — not a feature.

---

## 1. Station Classification (Active / Inactive / Unknown)

### Definitions

| Status | Criteria | Color on Map |
|---|---|---|
| **Active** | Has discharge observations within the last **6 months** (180 days) | Green / percentile color |
| **Inactive** | No discharge observations in the last 6 months but has historical data | Dark gray (`#404040`, opacity 0.40) |
| **Unknown** | Activity status could not be determined (API/adapter failure, empty response) | Mid gray (`#808080`, opacity 0.60) |

### Rules

1. **Active is opt-in, not the default.** A station is Active only if its ID appears in the set returned by `get_active_station_numbers(months_back=6)`. Failure to determine activity must never result in a station being shown as Active.
2. **Unknown is the safe fallback.** If `get_active_station_numbers()` returns an empty set or raises an exception, all stations fall back to **Unknown** — never to Active or Inactive. Showing Unknown as green would be a bug.
3. **Inactive ≠ broken.** An inactive station still has valid historical data and a full period of record. Its data must remain accessible when clicked.
4. **The 6-month threshold is canonical.** Do not change it without explicitly updating this document and the `_classify_station_activity()` docstring.

### Expected Map Population After Load

On a normal page load with a healthy API:
- The majority of USGS stations actively reporting data should appear as **Active** (green or percentile-colored).
- Stations that have been discontinued or are on hiatus should appear as **Inactive** (dark gray).
- **Unknown stations should be a small minority** — they represent API failure, not the default state.
- If most stations on the map are gray (Unknown or Inactive), that is a signal of a classification bug or API connectivity issue, not correct behavior.

---

## 2. Map Display

### Percentile Band Coloring

Active stations with a current percentile value are colored by their discharge percentile relative to the same day-of-water-year historically.

The API reports 10 fine bands (`p0_4` … `p99_100`). The map **shows 5 classes** (the usual "much below … much above normal" reading); bands in the same class share one color, one legend entry and one map trace. Colors are colorblind-safe (orange → green → blue). Band keys and `PERCENTILE_GROUP_CONFIG` are unchanged, so the API contract is unaffected. *(Changed from the original 10-color table in the map-first redesign, 2026-10; approved by the project owner.)*

| Class (legend label) | Percentile Range | API band keys | Color | Meaning |
|---|---|---|---|---|
| Much below normal | < 10th | `p0_4`, `p5_10` | `#D55E00` Vermilion | Drought range |
| Below normal | 10th–25th | `p11_25` | `#E69F00` Orange | Low |
| Normal | 25th–75th | `p26_50`, `p51_75` | `#4C9A7B` Teal green | Typical |
| Above normal | 75th–90th | `p76_85`, `p86_90`, `p76_100` (legacy alias) | `#56B4E9` Sky blue | High |
| Much above normal | > 90th | `p91_95`, `p96_98`, `p99_100` | `#0A4F9C` Deep blue | Flood range |

The legend is rendered in the filter rail (`#map-legend`, built from the figure's traces; clicking an entry shows or hides it on the map), not inside the Plotly figure.

### Non-Percentile Marker States

| Map Group | When Applied | Color | Opacity | Size Factor |
|---|---|---|---|---|
| `active_no_band` | Active station, no percentile data yet (e.g., new station, insufficient history) | `#32CD32` Lime Green | 0.70 | 0.90× |
| `no_data` | Unknown status — could not determine activity | `#808080` Mid Gray | 0.60 | 0.90× |
| `inactive` | Confirmed inactive (>6 months without data) | `#404040` Dark Gray | 0.40 | 0.80× |

### Marker Layers (rendered in this order)

1. Band-colored station circles (largest, bottom layer)
2. White inner dots (0.5× size) on all non-inactive/non-no_data stations
3. Diamond NWRFC overlay on stations with active forecast products
4. Orange highlight ring + inner circle for the currently selected station

### Flood Status Coloring (optional mode)

"Color gauges by" in the filter rail switches the map from flow vs normal (the default) to the National
Weather Service flood category. The category is always NOAA's own, never computed here and never taken
from ResidCast or ECMWF-Mamba. Classes: `utils/flood_status.py`; colors: `FLOOD_CLASS_CONFIG`.

| Class (legend label) | NOAA category | Color | Size |
|---|---|---|---|
| Major flooding | `major` | `#5C0A3A` | 24 |
| Moderate flooding | `moderate` | `#C4161C` | 20 |
| Minor flooding | `minor` | `#E8731A` | 17 |
| Near flood stage | `action` | `#F2C230` | 14 |
| No flooding | `no_flooding`, `low_threshold` | `#7FA8C4` | 11 |
| No current data | `obs_not_current`, `fcst_not_current`, `out_of_service`, missing, unknown | `#6B7075` hollow ring | 10 |
| No flood level known | `not_defined`, or not matched to a NOAA gauge | `#8A8F94` faint dot | 6 |

- **Missing data must never look like "No flooding".** Any failure, gap or unknown value is gray.
- Size means severity here, not drainage area. There are no white inner dots and no NWRFC overlay, because a white center means "no current data".
- Two views: **Forecast peak** (default) and **Now**. The hover card always gives both.
- A gauge flooding now but without a forecast shows its current class in the forecast view, labelled "Now".
- "Hide gauges with no flood level" removes only that class, and never a flooding gauge.
- **Gauges flooding now or forecast to flood pass the Station Status filter.** DataOps marks every California gauge Inactive (no recent data), which hid two forecast major floods. All other filters still apply.
- The selected gauge is ringed and keeps its flood color; the orange highlight is for percentile mode only.
- NOAA is read every 15 minutes. Over 1 hour old, the note says so; over 3 hours, colors turn off. The browser checks this too, in case it can't reach the server.
- The flow-date controls are disabled in this mode.
- The counts in the note cover every gauge, including those hidden by filters.

---

## 3. Filter Behavior

Filters are **cumulative (AND logic)**. Each active filter narrows the set; no filter widens it.

### Filter Panel Controls

| Filter | Column / Source | Default | Behavior |
|---|---|---|---|
| **Search** | `station_number`, `name`, NWRFC ID | (empty) | Case-insensitive substring match across all three fields |
| **Station Status** | `station_status` | `all` | `all` = no filter; `active` = Active only; `inactive` = Inactive only |
| **State / Province** | `state` | All (OR, WA, ID, MT, NV, CA, UT, AZ, CO, BC) | Checklist; only stations in checked states shown |
| **Drainage Area** | `drainage_area` (sq mi) | 0–90,000 | Range slider; stations outside range hidden |
| **River Basin** | `basin` | (none) | Multi-select dropdown; empty = no filter |
| **HUC Code** | `huc_code` | (none) | Multi-select dropdown; empty = no filter |
| **NWRFC Forecast** | `data_manager.get_forecast_station_ids()` | off | When on: show only stations with an active NWRFC forecast product |
| **ResidCast ML** | `data_manager.get_resid_cast_station_ids()` | off | When on: show only stations with a trained ResidCast model |

### Filter Application Order

Search → State → Station Status → Drainage Area → Basin → HUC → NWRFC → ResidCast

### Critical: "Active" Filter vs. Station Status Field

The **Station Status filter** (`active` / `inactive` / `all`) shows or hides stations based on the `station_status` column value. It is independent of percentile coloring. A station can be **Active** (in the status sense) but shown in a percentile color, not green. Do not conflate map color with activity status.

---

## 4. Plot Display — On Station Click

### Plot Selection Logic (on gauge click)

```
If station_status == 'Inactive':
    → Show full period of record (all available discharge data)
    → Plot type: full history via create_streamflow_plot(history_mode='all')
    → No percentile bands shown (may lack sufficient daily-of-WY overlap)
    → Forecast overlays: disabled

Else (Active or Unknown):
    → Show current water year via create_fast_water_year_plot()
    → Percentile bands from stats cache (parquet)
    → Forecast overlays: enabled if station has NWRFC / ResidCast config
```

### Fast Water Year Plot (Default for Active/Unknown Stations)

**What it shows:**

| Trace | Color | Description |
|---|---|---|
| Current water year discharge | Blue, width 3 | Oct 1 of current WY → today |
| 3rd–97th percentile band | Light blue, opacity 0.24 | Outermost shaded fill |
| 10th–90th percentile band | Light blue, opacity 0.42 | Middle fill |
| 25th–75th percentile band | Cornflower, opacity 0.56 | Inner fill |
| Long-term mean | Gray dashed, width 2.5 | Per-day-of-WY mean |
| Long-term median | Black solid, width 2.5 | Per-day-of-WY median |
| Real-time (last 48 hr) | Red, width 2.5 | 15-minute resolution overlay |
| Today marker | Red vertical dashed line | Annotated "Today" |
| NWRFC forecast runs | Purple (`#7B2D8E`), older runs lighter | Conditional on station config |
| ResidCast ML forecasts | Orange (`#E69F00`), older runs lighter | Conditional on station config |
| EA-LSTM precip-runoff | Amber (`#E67E22` family, dotted) | Conditional on `ealstm_available` flag |
| ECMWF-Mamba Ensemble quantile fan | Green (`#009E73` median / `#00664B` mean); two nested `tonexty` bands at opacity 0.16 (q05–q95) and 0.34 (q25–q75), plus q50 solid and mean long-dashed | A **band**, never individual traces — the five quantiles are a Vincent average over 8 model checkpoints, not an ensemble, and no spread or member count is derived from them. Every legend entry carries "issued YYYY-MM-DD", plus "N days old" when the service reports the run stale; stale runs render muted. A run with no issue date, a missing quantile column or any negative value is not drawn at all. With no run, the card states "No ECMWF-Mamba Ensemble forecast available for this basin". |

**What it does NOT show:** Individual historical year traces (that is the full history view).

**Data sources:**
- Current year: `get_current_year_data(site_id)` → Oct 1 → today (~200 rows)
- Statistics (bands, mean, median): `get_flow_statistics(site_id)` → parquet stats cache
- Real-time: `get_realtime_data(site_id)` → last 48 hr at 15-min resolution

### Ended Forecasts (all plots and hover images)

- A forecast run is drawn only while its last date is today or later, by Pacific calendar day. Runs with no usable dates are not drawn.
- This applies to NWRFC, ResidCast, ECMWF-Mamba and the blend. If no run is left, the plot shows no line for that model.
- Plots with a ResidCast or ECMWF-Mamba forecast carry a line saying that it is experimental.

### Flood Levels (all water year plots)

- Lines for NOAA's near flood, minor, moderate and major levels, drawn last on every render and never cached (`viz_manager.add_flood_levels`). "Show flood levels" switches the lines; the panel under the plot always shows.
- NOAA sets floods by flow at about 20 gauges, and there calls the flow "stage" in its impact statements. Units are worked out per value (`impacts_with_units`), never assumed: a cfs value must not be shown as feet. Readings are taken by unit, not position.
- NOAA gets 3 seconds in total when a gauge is selected, then the panel says the levels couldn't be loaded.
- Drawn: every level the plotted data reaches, plus the next one up if it is within 1.5 times the tallest value. The panel lists them all.
- The flow comes from NOAA's stage level through its current rating curve, never extended. There is no line when the level is outside the curve, when there is no curve, or when the curve and NOAA's published flow differ by more than a factor of 2. The panel says which.
- NOAA can forecast a peak stage without a flow. The NWRFC line then misses the peak, and the panel warns about it.
- Daily-average lines can sit below a flood peak, and the panel says so. Flood status is always NOAA's, never read off a line.

### Full History Plot ("Last 30 Years" / "Full Period of Record" Buttons)

Triggered by user clicking a history button, or automatically for Inactive stations.

| Button | `history_mode` | Data range |
|---|---|---|
| Last 30 Years | `'30yr'` | Current date minus 30 water years |
| Full Period of Record | `'all'` | All available discharge observations |

These plots include individual annual traces or a continuous time-series line (not percentile bands by default).

---

### Water Year Volume Card (Period-of-Record, Observed Only)

Shown with Annual Summary and Flow Duration Curve after "Load period-of-record analysis"; hidden and cleared on a new station selection. Plan: `docs/superpowers/plans/2026-11-20-water-year-volume-plot.md` (R1-R25).

- **Modes:** Cumulative (volume since Oct 1, bands = percentiles of cumulative curves across historical water years) and Daily (volume per day, bands = the existing per-day flow stats).
- **Units:** kaf or cfs-days, chosen on the card. Independent of the cfs/cms toggle, which does not re-render this card. Canonical unit is cfs-days (daily mean cfs x 1 day); kaf = cfs-days x 1.983471 / 1000. cms-native stations are converted to cfs first.
- **Gaps:** a missing day adds no volume and is never interpolated. The current year with missing days shows "N missing days - cumulative volume is a lower bound". A historical year with >5% missing days is excluded from the bands (logged); bands need >=10 qualifying years, otherwise the plot says "Not enough complete years for percentile bands".
- **Observed trace** runs from Oct 1 to the last observed day only. No forecasts.

## 5. Intended Behavior: Current Water Year Data

### When current water year data should appear

- **Active stations:** Always attempt to show current water year data on click. If `get_current_year_data()` returns an empty DataFrame, show a user-friendly "No current year data available" message — do not silently fall back to a blank or broken plot.
- **Unknown stations:** Attempt current water year display. If data returns empty, show same message.
- **Inactive stations:** Do NOT attempt current water year. Show full period of record directly.

### What "no current water year data" looks like vs. broken

| Scenario | Expected behavior |
|---|---|
| Station Active, API healthy, data exists | Blue current-year trace shown from Oct 1 to today |
| Station Active, data exists only back to Nov | Trace starts at first available date within WY |
| Station Active, no data yet this WY (e.g., brand-new station) | Empty plot area with "No data for current water year" label |
| Station Inactive | Redirect to full period of record automatically |
| API failure | Error message shown; do not show empty axes as if data were returned |

---

## 6. Regressions to Watch For

The following behaviors indicate a regression and must be treated as bugs:

1. **Most stations showing as gray (Unknown or Inactive) when the API is healthy.** Correct state: most active reporting stations should be green or percentile-colored.
2. **Active stations not showing current water year data on click.** If `get_current_year_data()` is returning empty for active stations, the fetch logic or activity classification is broken.
3. **Stations defaulting to Inactive when classification fails.** Unknown is the correct fallback — not Inactive.
4. **Inactive stations not showing any plot at all.** They should auto-load full period of record.
5. **"active" filter showing zero results.** If `get_active_station_numbers()` is returning empty, it is likely an API or query issue, not a data issue.
6. **Percentile bands missing from fast water year plot for active stations.** Check stats cache parquet files and `get_flow_statistics()` return.

---

## 7. Debugging Checklist (Station Activity Issues)

When most stations appear inactive or Unknown:

1. Check `get_active_station_numbers(months_back=6)` — does it return IDs? If empty, the adapter or API is failing silently.
2. Check `_classify_station_activity()` log output — it logs the active set size.
3. Verify API connectivity: `USE_DATAOPS_API` env var and `DATAOPS_API_URL`/`DATAOPS_API_TOKEN`.
4. Check the 1-hour activity cache (`_active_stations_cache`) — a stale empty cache will hold all stations as Unknown for up to an hour.
5. Confirm the `months_back=6` query window is using the correct date arithmetic (timezone-aware, not naive datetime comparison).
