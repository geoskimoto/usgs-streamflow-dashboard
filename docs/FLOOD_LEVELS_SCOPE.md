# Scoping: flood levels on the plots and a flood color mode on the map

Measured 2027-01-01. Scoping only: nothing was built or changed.
**[M]** = measured here. **[D]** = a design proposal to agree or change.

## 1. Short answer

Feasible, and smaller than it looked. Levels are set in stage (feet), but NOAA also publishes each
gauge's **rating curve**, the table that turns stage into flow.

- **Levels can be drawn on the flow plots.** 227 of the 1,045 active gauges have a minor flood level
  we can express in flow, including 191 of the 291 NWRFC forecast gauges.
- **The conversion is reliable.** It reproduced NOAA's own current flow within 5% at 239 of 241 gauges, and
  its forecast flow within 2% at all 205.
- **The map mode is the easier half.** NOAA already publishes a flood category for every gauge, both current
  and forecast. One 1.2 MB request taking about 5 seconds covers the Northwest.
- **Most gauges will be gray in flood mode.** Flood levels exist only where NOAA has set them.
- **One real hazard:** Mamba and ResidCast forecast *daily averages*, and floods are judged on *peaks*. A
  daily line below the flood level does not mean no flood (section 4).

## 2. What NOAA provides

All from the API DataOps already uses, no key. [M]

| Data | Where | Changes |
|---|---|---|
| Action, minor, moderate, major levels, in stage and sometimes flow | `/gauges/{id}` → `flood.categories` | Rarely |
| Stage-to-flow rating curve | `/gauges/{id}/ratings` | When re-measured |
| Current category, stage and flow | `/gauges` list → `status.observed` | Each reading |
| Forecast category, at the forecast's highest point | `/gauges` list → `status.forecast` | Each forecast |
| Past crests and written impact statements ("water covers Highway 203") | `/gauges/{id}` | Rarely |

- The forecast status was the highest stage in the forecast at 38 of 40 gauges checked, so it means
  "the worst expected", not "the last day".
- A missing level comes as `-9999`. It must be read as "none", never as a number.
- Speed: details for 1,170 gauges took 17 s, and 358 rating curves took 5 s.

## 3. Coverage

| Dashboard gauges | Total | Matched to a NOAA gauge | Any flood level | **Minor level usable in flow** |
|---|---|---|---|---|
| Active | 1,045 | 480 | 255 | **227** |
| With an NWRFC forecast | 291 | 269 | 201 | **191** |
| With a Mamba forecast | 494 | 245 | 128 | **116** |

All [M], matched by USGS number. The LID crosswalk may add a few.

Of the 870 NWRFC-area gauges NOAA lists, 358 have a stage level and only 203 have any level in flow. The rating curve fills most
of the gap: 321 of the 358 have one.

| Level | Has a stage | Rating reaches it |
|---|---|---|
| Action | 316 | 303 (96%) |
| Minor | 284 | 273 (96%) |
| Moderate | 195 | 183 (94%) |
| Major | 190 | 153 (81%) |

Counted over the 321 gauges with a curve. Where the curve stops short of a level, show the stage in text and draw no line. **Never extend the curve**: the top
end is where it is least certain.

**Elsewhere in the US**, 11 to 20 of 25 sampled gauges per center had a level (roughly 45-80%), so coverage
should be better outside the Northwest. Most are stage only, so the same conversion is needed there.

**Canada:** NOAA has none. BC and other provinces were not investigated.

## 4. Two traps

**1. Use NOAA's stage level with today's rating, not NOAA's published flow level.**
Where both exist, they agree within 10% for 417 of 471 levels. The other 54 differ more, some by several
times (APRO3, RRVI1, CWMO3). The same curves match current flows, so the likely cause is old published flow values. The stage is the
official number. Use published flow only where a gauge has no stage level. [D]

**2. Daily averages hide peaks.**
Comparing 5,535 past crests at 240 gauges with the highest daily average within a day of each [M]:

| | Highest daily average, as a share of the true peak |
|---|---|
| Typical (median) | 87% |
| One in ten crests | 62% or less |
| Below 80% of the peak | 34% of crests |

(68 pairs that were clearly mismatched were excluded.) So a river can flood while the Mamba or ResidCast line
stays well below the level. Rules: [D]
- The flood status shown for a gauge comes from NOAA, never from Mamba or ResidCast.
- The plot says "Flood levels apply to peak flow. Daily-average lines can sit below a flood peak."
- Nothing says "no flooding expected" on the strength of a daily line.
- Later, a peak-to-daily ratio per gauge could turn a daily forecast into a chance of reaching a level.
  That is a modelling task needing its own validation.

## 5. Flood levels on the plots

**Hydrograph** [D]
- Horizontal lines for action, minor, moderate and major, labelled directly: "Minor flood · 54.0 ft · 32,400 cfs"
  (format only).
- **Draw a line only when flow comes near it.** At low flow, a flood line would flatten the whole hydrograph.
  Proposal: show levels up to the next one above the highest line in view, and only once that line passes half the
  action level. Otherwise give one line of text: "Action level 12,000 cfs, 3.9x current flow".
- A "Show flood levels" switch, on by default.
- Do not add a second axis in feet. Show the stage in the hover text, from the rating curve.
- Colors: NOAA's yellow, orange, red and purple clash with ours, since orange is ResidCast and purple is NWRFC.
  Use one neutral or red-brown family with text labels, checked for color blindness.
- Lines are drawn at display time, not stored in the plot cache, because ratings change.

**Hover images:** the nearest level only, when the forecast comes within half of it. Small images get crowded.

**Gauge panel:** current stage, category and the next level up; the forecast peak and its category; NOAA's impact
statement for that level; a link to NOAA's page.

**Gauges with no level:** say "No NOAA flood level set for this gauge". Never leave it blank.

## 6. Flood colors on the map

A switch above the legend: **Color by: Flow vs normal | Flood status**. In flood mode, a second choice:
**Forecast peak (default) | Now**. A "Hide gauges with no flood level" checkbox sits beside it, off by default. Decided 2027-01-01.

| Class | From NOAA | Look |
|---|---|---|
| No flooding | `no_flooding` | Pale blue-gray |
| Near flood stage | `action` | Light yellow |
| Minor | `minor` | Orange |
| Moderate | `moderate` | Red |
| Major | `major` | Darkest, largest marker |
| No current data | `obs_not_current`, `fcst_not_current`, `out_of_service` | Hollow gray |
| No flood level set | `not_defined`, or not a NOAA gauge | Small, faint gray |

- **The last two must look different from "no flooding".** Gray means unknown, not safe.
- Colors get darker and markers larger with severity, so the map also works for color-blind readers.
- Snapshot during this check, Northwest box: 15 gauges forecast to reach action, 1 minor, 3 moderate; 278 no
  flooding; 116 with no level set.
- `low_threshold` also appears in other regions and needs a class or a merge.
- Show when NOAA's data was last read. If it is more than an hour old, say so; after about 3 hours stop
  coloring by it. Old flood colors are worse than none.
- The date picker applies to percentiles only. Disable it in flood mode, since there is no history unless we save it.

**"Approaching flood" earlier than NOAA's action stage:** optional. Distance to the action level can be computed wherever a
level is usable in flow. It must be labelled as ours, not NOAA's.

## 7. Where each part goes

| Part | Where | Size |
|---|---|---|
| A. Store levels, ratings and the NOAA-USGS match; refresh daily | DataOps (new tables) | Medium |
| B. Store current and forecast category; refresh every 15 min | DataOps | Small |
| C. API routes for both | DataOps | Small |
| D. Stage-to-flow conversion, missing and out-of-range handling | One shared, tested function | Small |
| E. Lines, text and panel | `viz_manager.py`, `app.py` | Medium |
| F. Map switch, legend, classes | `map_component.py`, `app.py`, `filter_panel.py` | Medium |
| G. Hover images | `manage_cache.py` | Small |
| H. Update display rules | `DISPLAY_BEHAVIOR_SPEC.md` | Small |

Storage is small: levels are a few numbers per gauge, and one rating table per gauge. Saving each category
reading would give flood history that NOAA does not appear to offer here, and is cheap.

The NOAA list request covers the whole US in one 13 MB call, so **this needs no redesign for the CONUS
expansion** (`CONUS_CANADA_EXPANSION_SCOPE.md`).

## 8. Recommended order

| Step | What | Done when |
|---|---|---|
| **1. Map mode** | B, C (category only), F, H | Map matches NOAA's own category at every matched gauge, and goes gray when data is old |
| **2. Plot levels** | A, D, E | Converted levels checked by hand at 10 gauges, with the largest disagreements from section 4 included |
| **3. Hover images** | G | Images stay readable at their small size |
| **4. Optional** | Our "approaching" measure; peak estimates from daily forecasts | Each validated on past floods |

The map comes first because NOAA has already done the calculation, so it gives the most for the least.

**Testing:** this is safety-related information, so treat it with the "Critical" level of checking: tests written first
by a separate agent, then one independent review. That is stricter than a normal display feature.

## 9. Wording on the site

Show on the map legend and plot: "Flood levels and status from the National Weather Service. Not for emergency
decisions. Check official warnings." Link each gauge to its NOAA page.

## 10. Decisions

Decided by the owner, 2027-01-01:
1. Flood mode opens on **forecast peak**, with "Now" as the other choice.
2. Gauges with no flood level are **faint**, with an option to **hide** them. "No current data" gauges stay
   visible when that option is on, because they do have a flood level.

Still open, with the suggestion to use unless changed:
3. Should the map open in flood mode automatically when a gauge is forecast to flood? Suggested: no, but show a count.
4. Is refreshing every 15 minutes often enough? Suggested: yes.

## 11. Not checked

Provincial Canadian flood levels; how often ratings change; NOAA's rate limits for 15-minute polling; whether
NOAA keeps past categories; percentile-based or statistical flood flows (2-year, 10-year) for gauges without levels.

## 12. How it was measured

- All 870 NWRFC-area gauges, plus 25 random gauges from each of the other 12 centers (seed 2).
- Ratings for the 358 NWRFC-area gauges with a stage level, read by straight-line interpolation with no extension.
- Rating check: NOAA's reported stage put through the curve, compared with NOAA's reported flow.
- Peaks: NOAA crests since 1990 above 100 cfs, against daily means in `resid-cast/cache/observations`. Pairs with a
  ratio outside 0.1-1.3 were dropped as mismatched.
