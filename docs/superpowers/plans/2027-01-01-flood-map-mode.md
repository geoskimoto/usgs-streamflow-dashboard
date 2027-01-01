# Flood map mode (flood levels, step 1)

Scope: `docs/FLOOD_LEVELS_SCOPE.md` §6 and §8. This step adds a second way to color the map: by
National Weather Service flood category. Steps 2 (levels on the plots) and 3 (hover images) are separate.

Checking level: Critical (people may read it as safety information). Tests first by a separate agent,
then one independent review round.

## Decisions

| Topic | Decision |
|---|---|
| Default | The map still opens on flow vs normal. Flood mode opens on **forecast peak** (user's choice). |
| Gauges with no flood level | Small and faint, with a "Hide" checkbox, off by default (user's choice). |
| Where NOAA is read | **In the dashboard's data layer, not DataOps as the scope said**: one background request every 15 min. The DataOps code can't be edited from this account. The client is one small file, so it can move later. |
| Area | lon -125 to -105, lat 31 to 52. The scope's PNW box would have missed 5,041 dashboard gauges (CA, UT, CO, AZ, NV, northern BC) and mislabelled them "no flood level". |
| Whose category | NOAA's own, never computed here, and never from Mamba or ResidCast. |

## Data

`GET https://api.water.noaa.gov/nwps/v1/gauges?bbox...` returns about 2,800 gauges (2.9 MB, about 10 s, no key)
but not their USGS ids. Those come from a committed file, `config/nwps_gauges.json`, built by
`scripts/build_nwps_gauge_map.py` from the per-gauge detail call:

```json
{"12149000": {"lid": "CRNW1", "has_flood_level": true}}
```

Measured on 2027-01-01: for 524 NOAA-supplied ids the NOAA and USGS coordinates agree within 0.1 km at the
90th percentile, and the worst is 1.62 km. 17 crosswalk rows are 2.3 to 70 km apart and are different
places. Hence the 2 km limit.

## Interfaces

`usgs_dashboard/utils/flood_status.py` — pure, no network, no Dash:

```python
FLOOD_CLASSES = ('no_level', 'no_data', 'none', 'action', 'minor', 'moderate', 'major')  # drawing order
FLOODING = ('minor', 'moderate', 'major')
MAX_MATCH_KM = 2.0

def match_gauges(nwps_gauges, details, stations, crosswalk) -> dict
    # nwps_gauges: list of {'lid','latitude','longitude',...}
    # details: {lid: NWPS detail JSON}; stations: {usgs_id: (lat, lon)}; crosswalk: {lid: usgs_id}
    # -> {usgs_id: {'lid': str, 'has_flood_level': bool}}

def classify(own_category, other_category, has_flood_level) -> str   # one of FLOOD_CLASSES

def build_flood_status(nwps_gauges, gauge_map, fetched_at, now) -> dict
    # nwps_gauges: list or None; fetched_at: tz-aware UTC datetime or None
    # -> {'state': 'waiting'|'fresh'|'late'|'expired', 'fetched_at': ISO str or None,
    #     'sites': {usgs_id: {'now': cls, 'forecast': cls}}}

def site_class(status, site_id, view) -> str      # view: 'forecast' | 'now'; unknown site -> 'no_level'
def count_flooding(status, view, site_ids=None) -> int
def status_note(status, site_ids=None) -> str     # plain text for the filter rail
```

`usgs_dashboard/data/nwps_client.py`: `fetch_gauges(timeout=60) -> list`; raises on an HTTP error, a
non-JSON body, or an empty gauge list.

`USGSDataManager`: `get_flood_status(now=None) -> dict` (never blocks, never raises),
`refresh_flood_status() -> bool` (one fetch; `False` on failure, keeping the previous data),
`start_flood_background_refresh(interval_seconds=900, retry_seconds=120)`. It calls
`nwps_client.fetch_gauges` through the module and holds the gauge map in `self._flood_gauge_map`.

`ModernMapComponent.create_gauge_map(..., color_mode='percentile', flood_status=None, flood_view='forecast')`.
`map_component.FLOOD_CLASS_CONFIG`: `{cls: {'label', 'color', 'opacity', 'size'}}`.

App ids: `map-color-mode` (`'percentile'` | `'flood'`), `flood-view` (`'forecast'` | `'now'`),
`flood-hide-no-level` (checklist, value `['hide']` when on), `flood-controls` (wrapper, hidden in
percentile mode), `flood-status-note`, `flood-status-store`.

## Requirements

Matching
- **M1** NOAA's own `usgsId` is used when it is a dashboard station within 2 km; otherwise the crosswalk id, under the same test; otherwise the gauge is left out.
- **M2** When several NOAA gauges match one USGS id, the one the crosswalk maps to that id wins (12149000 → CRNW1, 12396500 → BCAW1, 14151000 → FABO3, 12358500 → WGCM8). Without one: a gauge with a flood level first, then the nearest, then the lowest `lid`.
- **M3** `has_flood_level` is true when any of action/minor/moderate/major has a real `stage` or `flow` (NOAA writes -9999 for none).

Classes
- **C1** `no_flooding` and `low_threshold` (low water) → `none`; `action`, `minor`, `moderate`, `major` → themselves.
- **C2** `not_defined` → `no_level`.
- **C3** `obs_not_current`, `fcst_not_current`, `out_of_service`, missing or unrecognised → `no_data`, **unless** the other view is `not_defined` or `has_flood_level` is false; then `no_level`.
- **C4** A real category from NOAA (C1) always wins over `has_flood_level`.
- **C5** No failure, gap or unknown value may ever produce `none`.

Age
- **A1** State is `fresh` up to 1 h after the fetch, `late` over 1 h, `expired` over 3 h, `waiting` with no fetch yet.
- **A2** In `waiting` and `expired`, every mapped gauge is `no_data` (or `no_level` when `has_flood_level` is false), in both views.
- **A3** A mapped gauge missing from NOAA's reply is `no_data` (or `no_level` by the same rule).
- **A4** A failed refresh keeps the last good data and its original fetch time, and is retried after 2 min.

Map
- **P1** With `color_mode='percentile'` the figure is identical to the one produced before this change.
- **P2** In flood mode each non-empty class is one legend entry, `"{label} ({n})"`. Traces are drawn least to most severe so flooding is on top; the legend lists most severe first (`legendrank`).
- **P3** Marker size is fixed per class and rises from `none` to `major`; `no_level` is the smallest and faintest.
- **P4** No NWRFC white-dot overlay in flood mode: it would make a faint gauge look like "no current data".
- **P5** `no_data` and `no_level` differ from each other and from `none` in more than hue (hollow, small and faint, ringed).
- **P6** Hover `customdata` keeps indices 0 to 8. In flood mode 9 is the class label, 10 is `"Forecast peak"` or `"Now"`, and 11 is the other view, for example `"Now: No flooding"`. In the forecast view `no_data` reads "No current forecast"; in the now view, "No current reading".

App
- **U1** The switch defaults to percentile; the view to forecast; the hide box to off. Flood controls show only in flood mode.
- **U2** Hiding removes only `no_level` gauges. `no_data` gauges stay.
- **U3** In flood mode the date picker and its two step buttons are disabled, and re-enabled on return.
- **U4** Changing the color mode, view or hide box, or a flood data update, does not move or zoom the map.
- **U5** The note gives the number of gauges forecast to flood and flooding now, the time NOAA was read (Pacific), a warning when `late`, and a plain message when `expired` or `waiting`.
- **U6** The disclaimer is always visible in flood mode: "Flood levels and status from the National Weather Service. Not for emergency decisions. Check official warnings."
- **U7** In percentile mode the flood store is not updated, so the map isn't redrawn for it.

## Steps

1. Tests by a separate agent from this document.
2. `flood_status.py`, `nwps_client.py`, the build script and the generated `config/nwps_gauges.json`.
3. `data_manager` refresh, then the map component, then the app controls and CSS.
4. Update `DISPLAY_BEHAVIOR_SPEC.md` and `CLAUDE.md`.
5. Full suite, browser check in light and dark, one independent review.

## Not in this step

Flood levels on the plots, flood stage values on the hover card, "near flood" alerts, and any automatic
switch to flood mode.
