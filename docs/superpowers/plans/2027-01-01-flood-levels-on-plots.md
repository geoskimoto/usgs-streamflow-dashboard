# Flood levels on the plots (flood levels, step 2)

Scope: `docs/FLOOD_LEVELS_SCOPE.md` §4, §5. Follows `2027-01-01-flood-map-mode.md` (step 1, live).
Checking level: Critical. Tests first by a separate agent, then one independent review round.

## Decisions

| Topic | Decision |
|---|---|
| Where levels come from | NOAA's gauge detail and rating curve, fetched when a gauge is selected and kept in memory for a day. Measured 2027-01-01: 718 gauges, median 0.04 s, slowest 0.4 s. The scope's DataOps tables are not needed. |
| Stage to flow | NOAA's stage level through NOAA's current rating curve, straight-line interpolation, never extended. Published flow only where a level has no stage. |
| Sources that disagree | If the curve and the published flow differ by more than a factor of 2, draw no line. Example: MOEA3 action is 4 cfs by the curve and 2,329 cfs as published. |
| When a line is drawn | Every level at or below the tallest thing on the plot, plus the next one up if it is within 1.5 times that height. The scope proposed 2 times; 1.5 keeps the hydrograph readable. |
| Labels | Short, on the line: "Minor flood 16.5 ft". Flows and the rest are in the panel. |
| Stage axis or stage in hover | Not in this step. |

Check of the curves (549 gauges with a current reading): current stage through the curve is within about
a third of NOAA's current flow at all but one (ARVA3, at 12 cfs).

## Interfaces

`usgs_dashboard/utils/flood_levels.py` (pure, no network, no Plotly):

```python
LEVELS = ('action', 'minor', 'moderate', 'major')
LEVEL_LABELS = {'action': 'Near flood stage', 'minor': 'Minor flood', 'moderate': 'Moderate flood', 'major': 'Major flood'}

def stage_to_flow(stage_ft, rating) -> float | None
    # rating: list of {'stage': ft, 'flow': cfs}; None outside the curve
def build_levels(detail, rating) -> list
    # -> [{'level', 'stage_ft': float|None, 'flow_cfs': float|None, 'note': None|'no_rating'|'outside_rating'|'sources_disagree'}]
    #    in LEVELS order, only levels NOAA defines
def levels_to_draw(levels, top_cfs) -> list      # the subset of `levels` to draw, in order
def impact_for(impacts, stage_ft) -> dict | None # {'stage_ft', 'statement'}
```

`nwps_client.fetch_levels(lid, timeout=6) -> {'detail': dict, 'rating': list}`: both requests at the same
time; raises if the detail fails or isn't JSON. `rating` is `[]` only for a 404 or an empty table. Any other
rating failure raises, so a network fault isn't kept for a day as "no curve".

`USGSDataManager.get_flood_levels(site_id, now=None) -> dict`, never raises:

```python
{'state': 'ok' | 'no_level' | 'unavailable', 'lid': str|None, 'levels': [...], 'impacts': [...],
 'now': {'class': cls, 'stage_ft': float|None, 'time': ISO|None},
 'forecast': {'class': cls, 'stage_ft': float|None, 'time': ISO|None}}
```

`VisualizationManager.add_flood_levels(fig, info, unit='cfs') -> fig`, never raises.
`components/flood_panel.py`: `build_flood_panel(info, unit='cfs')` returns a Dash component with id `flood-levels-panel`.
`plot_theme.FLOOD_LEVEL_COLORS = {'light': ..., 'dark': ...}`.

## Requirements

Conversion
- **L1** Exact table stages return their flow; between two, straight-line interpolation. Below the first or above the last: `None`. An empty table: `None`. The table may arrive unsorted; rows with a missing or negative flow or stage (-9999) are ignored.
- **L2** A level with a stage and a flow from the curve uses the curve. With a stage outside the curve: `flow_cfs` None, note `outside_rating`. With a stage and no curve: None, `no_rating`. In neither case is the published flow used.
- **L3** A level with no stage but a published flow above 0 uses the published flow, note None.
- **L4** A level with both, where one is more than 2 times the other (published flow above 0): `flow_cfs` None, note `sources_disagree`.
- **L5** A level with neither (-9999 or missing) is left out. Units other than ft and cfs in the detail or the rating are treated as missing values, never converted by guess.
- **L6** A level whose flow is not above that of a less severe level, when their stages say it should be, is dropped from drawing for both. Two levels with the same stage are one line, labelled as the more severe.

Drawing
- **D1** `levels_to_draw`: levels with a flow at or below `top_cfs`, plus the lowest one above it if at most `1.5 * top_cfs`. Nothing when `top_cfs` is missing, NaN or not above 0.
- **D2** `top` is the largest value of any trace on the figure, in the figure's unit.
- **D3** Each line is a horizontal shape across the plot, with an annotation "`{label} {stage} ft`" ("`{label}`" alone without a stage). Both are named `flood-level-{level}`. They are not traces: hover, the legend and the map legend are unaffected.
- **D4** Lines are at the converted height when the unit is m³/s. Stage labels stay in feet.
- **D5** Lines are drawn at display time in both the normal and the long-history plots, and are never in the plot cache or the hover images.
- **D6** The Forecast button's upper limit is raised to show the next drawn level if that is at most 1.5 times the limit it had; otherwise it is unchanged.
- **D7** Labels of neighbouring levels do not overlap each other at the panel's width (checked in a browser); they alternate sides.
- **D8** `apply_theme(dark=True)` swaps line and label color to the dark one. The colors are not any forecast model's color.
- **D9** With no info, `no_level`, `unavailable` or nothing to draw, the figure is unchanged.

Panel (under the plot)
- **N1** Lists every level with its stage and its flow in the display unit. Instead of a flow: "above NOAA's rating curve" or "outside" wording for `outside_rating`, "no rating curve" for `no_rating`, "NOAA's stage and flow values disagree" for `sources_disagree`.
- **N2** Shows now and the forecast peak: stage, class label (same words as the map) and time (Pacific). Missing ones say "No current reading" or "No current forecast".
- **N3** Shows NOAA's impact statement: the one with the highest stage at or below the higher of now and the forecast peak; if none, the lowest one, introduced as what happens at that stage.
- **N7** When NOAA gives a stage but no flow for the forecast peak (`secondary` missing), the panel says the NWRFC line can miss that peak. Found on the Skokomish (SRPW1): a 17.98 ft moderate flood was forecast while the line on the plot stopped near 5,800 cfs. Interface: `USGSDataManager.flood_peak_flow_missing(site_id, now=None) -> bool`, never raises, passed to `build_flood_panel(info, unit='cfs', peak_flow_missing=False)`. `get_flood_levels` itself is unchanged. Also, an impact statement for a stage above both now and the forecast peak starts "If the river reaches N ft:" instead of "At N ft:".
- **N4** Links to `https://water.noaa.gov/gauges/{lid}` (new tab, `rel="noopener noreferrer"`), and shows "Flood levels apply to peak flow. Daily-average lines can sit below a flood peak." and `FLOOD_DISCLAIMER`.
- **N5** `no_level`: "No flood level known for this gauge." `unavailable`: "NOAA's flood levels couldn't be loaded. Try again in a few minutes." Never blank, and never worded as "no flooding".
- **N6** NOAA text is shown as plain text, never as HTML or Markdown.

Data
- **G1** Gauges without a known NOAA level (`config/nwps_gauges.json`) return `no_level` without a request.
- **G2** Levels are kept 24 h. After that, if NOAA fails, the old ones are used for up to 7 days, then `unavailable`.
- **G3** After a failure NOAA isn't asked again for that gauge for 2 minutes.
- **G4** Now and forecast come from the 15-minute list (step 1) under the same age rules. When it is `waiting` or `expired`, both are `no_data` with no stage or time. NOAA's placeholders (-999, -9999, year 0001) are None.
- **G5** A failure or a slow answer never stops the plot from being drawn.

App
- **A1** A checkbox "Show flood levels" beside the plot options (id `flood-levels-option`, value `['show']`, on by default). It is its own control, so `plot-options-checklist` and its pinned default are unchanged. It controls the lines only; the panel always shows. `update_multi_plots` takes it as a last argument, `flood_levels_option=None`, where None means on.
- **A2** Works on `/station/<id>`, which has no filter rail, through the default.

## Added after the independent review (2027-01-01)

The review found that 20 gauges where NOAA sets floods by flow (19, plus MUDN2, which mixes both) list their
impact statements by cfs in a field named `stage`, and give flow as `primary` and stage as `secondary`.

- **R1** `flood_levels.impacts_with_units(detail) -> list`: each NOAA impact, with its value's unit worked out. The unit is that of the nearest published level, by ratio (`abs(log(value / level))`), among the levels' stages and flows above 0 (units as in L5). Equal distance, or no published flow: feet. Feet items are returned unchanged (`{'stage', 'statement', ...}`). Items in cfs become `{'flow': cfs, 'statement': ...}` with no `stage` key. The value and order are kept. Items that aren't dicts, or whose value is missing or not above 0, are returned unchanged. Never raises for odd input; missing impacts give `[]`. Checked on all 718 gauges: 2,647 values, 87 in cfs, none wrong.
- **R2** `get_flood_levels` returns `impacts` from R1.
- **R3** `flood_levels.impact_to_show(impacts, stage_ft, flow_cfs) -> {'stage_ft', 'statement'} | {'flow_cfs', 'statement'} | None`. With cfs items and a known `flow_cfs`: the highest cfs item at or below the flow, else the lowest cfs item. Otherwise, with feet items: as `impact_for`. Otherwise (only cfs items, no flow): the lowest cfs item. None without usable items. `impact_for` is unchanged.
- **R4** The panel uses R3 with the higher of now and the forecast peak (stage and flow each on their own, ignoring `no_data` readings), and writes a cfs item as a flow in the display unit: "At 12,000 cfs: ..." once reached, "If the river reaches 12,000 cfs: ..." otherwise. A cfs value is never followed by "ft".
- **R5** Readings take the stage from whichever of `primary` and `secondary` has unit `ft`, and the flow from whichever has `kcfs` (times 1000) or `cfs`. A reading has a `flow_cfs` key only when NOAA gives a flow; otherwise the key is absent and the reading is as before. Placeholders and other units are missing values.
- **R6** The panel shows a reading's flow after its stage, in the display unit: "Forecast peak: 115.6 ft, 6,217 cfs, Near flood stage, ...". Without `flow_cfs` the line is as before. Not shown for `no_data`.
- **R7** `flood_peak_flow_missing` is True only when the forecast has a stage and no flow, by unit as in R5 (not by position).
- **R8** `fetch_levels(lid, timeout=6, deadline=3)`: returns or raises `requests.Timeout` within `deadline` seconds in total, even if NOAA hangs or sends its answer a byte at a time; it doesn't wait for the abandoned requests. `timeout` still goes to both requests. The site has one worker, so this wait holds up every visitor.

## Steps

1. Tests. 2. `flood_levels.py`, client, data manager. 3. Lines, panel, option, theme colors.
4. Hand check at 10 gauges, including the largest disagreements; browser check in both themes.
5. Docs, one independent review.

## Not in this step

Hover images (step 3), stage in hover, and estimating flood peaks from daily forecasts.

## Backlog from the review (low, not fixed)

- When a gauge's level details can't be loaded, the panel doesn't show the flood class it already knows (the map does).
- Two overlapping first requests for a gauge: a late failure can replace good levels for up to 2 minutes.
- Labels can overlap when the plot is far taller than the levels (MYNO3 with a 60,000 cfs axis).
- ALMA3 (Alamo Lake): NOAA's curve looks like storage labelled as cfs.
- Levels added by NOAA after `config/nwps_gauges.json` was built show as "No flood level known" until it is rebuilt.
