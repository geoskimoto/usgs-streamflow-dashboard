# Make the dashboard public

Checking level: Critical (access control and deployment). Tests first by a separate agent, then one independent review round.

## Goal and non-goals

Anyone can open `dashboard.streamflows.org` without an account. Visitors can tell what is experimental, what is
official and where the data comes from, and several people can use the site at once.

Not in this plan: the other apps and the shared sign-in library stay exactly as they are. No accounts, analytics,
or new features. The forecast services behind the dashboard stay private (their tokens are used only on the server).

## Scale

About a dozen visitors a day; a link shared during a flood could bring a few dozen at once. If the site is down, nobody
loses anything but convenience. If it is wrong or misread during a flood, that matters, hence the notices.

## What was found

- The sign-in covers pages only. `/_dash-*`, `/assets/` and `/api/` are exempt in the shared library by design, so the data is already reachable without an account. Nothing found there is personal or secret.
- One server process handles one request at a time. It uses about 330 MB; about 10 GB is free on a 4-core box.
- The map and plot objects keep the "current gauge" on themselves, and `load_gauge_data` writes a global. Threads inside one process could mix visitors' data. Separate processes can't.
- Two error messages show raw Python errors to the visitor, which can include internal addresses.
- The Admin page shows status and links only. Its callbacks refer to parts that are mostly not on the page.
- Licences: [ECMWF open data](https://www.ecmwf.int/en/forecasts/datasets/open-data) is CC-BY-4.0, and the [Environment Canada licence](https://eccc-msc.github.io/open-data/en/licence/) (v2.1.1) allows publishing. Both need credit. USGS and NOAA data are US government works; credit is customary.

## Decisions

| Topic | Decision |
|---|---|
| Parallel requests | 3 gunicorn processes (`--workers 3`), no threads, no `--preload` (it would stop the background refresh threads). About 1 GB. |
| Abuse limit | nginx, per address: 10 requests a second with a burst of 200, then 429. Measured: a page load sends about 75 requests, and a quick reload peaks at 72 waiting; a burst of 60 would have refused up to 12 of them. |
| Experimental label | On the plot itself, so that a screenshot carries it, plus a line in the hover card. |
| Notice and credits | One line always visible at the bottom, and an "About" button (in the Admin button's place) with the full text. |
| Order | Everything else goes live first, behind the sign-in. Removing the sign-in is a separate, last pull request that can be undone alone. |

## Requirements

Phase 1, while still signed in

- **P1** No admin button, page or callback remains, and nothing imports `dashboard_admin`. `/admin` shows the normal map. No page links to a DataOps admin address. The "Dashboard" button goes too (`show-dashboard-btn`), since it only switched back from Admin. All other control ids stay, `dashboard-content` included.
- **P2** An "About" button in the top bar opens a dialog with: what the site is; the notice (P3); what ResidCast and ECMWF-Mamba are, in a sentence each, marked experimental; the credits (P4); a link to the GitHub issues page for problems. It opens and closes without a server request and works on `/station/<id>`.
- **P3** One notice text, kept in `config.py`, shown at the bottom of every view and in the dialog: "Not an official forecast. Data is provisional and forecasts can be wrong. For safety decisions use the National Weather Service." with a link to `https://water.noaa.gov`.
- **P4** Credits, in the dialog: USGS; Environment and Climate Change Canada ("Contains information licenced under the Data Server End-use Licence of Environment and Climate Change Canada", linked); National Weather Service and NWRFC; ECMWF open data, CC-BY-4.0, linked, saying it was modified (used as input to a model). Caravan (training data, CC-BY-4.0, linked to https://doi.org/10.1038/s41597-023-01975-w).
- **P5** When a plot shows ResidCast, ECMWF-Mamba or their recent means, it carries the text "ResidCast and ECMWF-Mamba are experimental", naming only the ones shown. Not when only NWRFC or observations are shown. Readable in both themes, never in the plot cache, and not covering the data, the range buttons or the flood labels.
- **P6** The hover card says "ResidCast and Mamba forecasts are experimental" in its text area. The images are unchanged.
- **P7** No visitor-facing message contains an exception's text. Each says what failed and to try again shortly; the details go to the log.
- **P8** With several processes, flood data from an older NOAA reading never replaces newer data in the browser, and "no data yet" never replaces data. A change of state for the same reading (fresh to late) still comes through. (Otherwise the flood map would redraw back and forth between processes.)
- **P9** Statistics cache files are written to a temporary file and then moved into place, so a second process never reads half a file.

Added after the load check (2027-01-02), approved by the user

The load check passed (10 visitors at once, no failed requests), but one visit uploaded 42 MB: the browser holds the full gauge
list (4.2 MB) in `gauges-store` and sends it back with about ten callbacks. Two gauges (12149000, 13015000) also still drew a
ResidCast run from 2026-09-22 as if it were for next September, because no newer NWRFC run reaches us for them.

- **P12** The browser never holds or sends the gauge list. `gauges-store` holds a small marker, `{'count': n}`; empty (`[]`) when loading failed, as now. Callbacks that had the list in `gauges_data` read it on the server.
  - `USGSDataManager.gauge_records() -> list`: the slim records `load_gauge_data` used to send (same columns, JSON-safe, missing values as before), made once per process and rebuilt when the station list is reloaded. Loads the stations if this process hasn't yet. `[]` on failure, never raises. A caller changing its copy can't change what others get.
  - `app.gauge_list(gauges_data) -> list`: a list is returned as it is (existing callers and tests pass one); empty or None gives `[]`; a marker gives `data_manager.gauge_records()`.
  - Everything that used the list behaves as before: map, filters and counts, gauge clicks, `?site=` and `/station/` addresses, unknown ids, plots, period of record, volume card. No callback's response contains the list either.
  - A process that hasn't loaded the list (after a restart) answers correctly. If it can't load it, the result is the same as with no gauges.
- **P13** A forecast whose dates have all passed is not drawn. `USGSDataManager.current_runs(runs, now=None) -> list`: the runs whose last `datetime` is today or later, by Pacific calendar day, in the same order. Runs with no usable dates are dropped. None or empty gives `[]`. Timestamps with a time zone are converted to Pacific; those without are taken as they are. Never raises. Applied to all four forecast kinds (NWRFC, ResidCast, blended, ECMWF-Mamba) for the plots (`update_multi_plots`) and for new hover images (`manage_cache`). The `get_*_forecasts` methods are unchanged, because other code and tests use them for past runs. A gauge with no current ECMWF-Mamba run says so, as it does today when there is none. Recent means are not affected.

Interfaces for phase 1

- `utils/config.py`: `PUBLIC_NOTICE` (the P3 text), `OFFICIAL_FORECAST_URL = "https://water.noaa.gov"`, `ISSUES_URL = "https://github.com/geoskimoto/usgs-streamflow-dashboard/issues"`, `EXPERIMENTAL_HOVER_NOTE` (the P6 text).
- `components/about.py`: `build_site_notice()` (id `site-notice`) and `build_about_dialog()` (a `dbc.Modal`, id `about-dialog`, closed at first). Button id `about-btn` in the header. The toggle is a clientside callback on `about-dialog.is_open`. External links open in a new tab with `rel="noopener noreferrer"`.
- `viz_manager.add_forecast_layers` adds one annotation named `experimental-note` when a ResidCast or ECMWF-Mamba trace (forecast or recent mean or band) was drawn: "ResidCast and ECMWF-Mamba are experimental", "ResidCast is experimental" or "ECMWF-Mamba is experimental". `apply_theme(dark=True)` leaves it readable.
- `utils/flood_status.py`: `should_replace(new, current) -> bool` for P8. True when there is no current data, when `new` is from a later NOAA reading, or when it is from the same reading and differs. False when it is equal, from an earlier reading, or has no reading (`fetched_at` None) while `current` has one. `app.refresh_flood_status_store` uses it.

Phase 2, going public

- **P10** `/`, `/station/<id>`, `/?site=<id>` and `/plot-png/<id>` answer without a sign-in and never redirect to the login page, with or without an old sign-in cookie. The app starts without `JWT_SECRET`, and the sign-in library is no longer in `requirements.txt`.
- **P11** No response to a signed-out visitor contains a token or a private service address (page, layout, and the main callbacks).

Existing tests that must change, by the test author: `test_sso_integration.py` (replaced by P10 tests) and the admin entries in `test_layout_ids.py` (its own comment says to remove them with the dead callbacks).

## Steps

1. Tests for P1-P9, then code: admin removal; notice, dialog and credits; experimental labels; error messages; flood and cache changes. A commit each.
2. Load check on a local copy with 3 processes: 10 visitors at once loading the map, a gauge and "Full Period of Record". Target: no errors, a typical gauge plot under 3 s while a long one runs.
3. Browser check in both themes, at phone width and on a station page.
4. Pull request 1. You deploy it, and set 3 processes and the nginx limit. I check.
5. Tests and code for P10-P11, the one independent review of both phases, then pull request 2.
6. You deploy it. I check signed out.

## Server changes (yours, need root)

- systemd: a drop-in that sets `--workers 3`; commands come with pull request 1.
- nginx: two lines in the site's vhost, added through CloudPanel so that it doesn't overwrite them.
- The portal at `apps.streamflows.org` can keep its link.

## Rollback

Revert pull request 2 and restart: the sign-in is back. `JWT_SECRET` stays in the production `.env`, so nothing else is needed.

## Settled (2027-01-02)

- Problems are reported through the GitHub issues page only; no email address.
- Mamba was trained on Caravan; credit it.
- The test author may change the two existing test files named above.

## Backlog (low)

- `current_runs` raises on a `now` without a time zone or on `runs` that isn't a list. No caller passes either.
- The plot-callback tests in `test_flood_levels_plot.py`, `test_flood_levels_panel.py` and `test_flood_peak_flow_missing.py` use fixed December 2026 forecasts, which have ended, so they now check flood levels on plots without forecasts.
