# Twice-daily forecast rounds: images ready by 8 am PST, same-day NWRFC at midday

Agreed with the user 2026-12-31. All times UTC (this box ignores `CRON_TZ`; PST = UTC-8, PDT = UTC-7).

## Schedule

| Job | Where it is set | Before | After |
|---|---|---|---|
| NWRFC pull (~30 s) | DataOps `pull_configurations` id 2, `schedule_value` | `30 10 * * *` | `0 10,19 * * *` |
| ResidCast (40-47 min) | `resid-cast-forecast.timer` (drop-in) | 15:00 | 12:30 and 19:10 |
| `rebuild_plots` (~6 min) | `streamflowdash` crontab | 01:00 | 13:30 and 20:15 |
| `rebuild_pngs` (~15-20 min) | `streamflowdash` crontab | 01:20 | 13:45 and 20:30 |

Unchanged: Mamba (issued ~11:00-11:45), USGS daily means (00:00, 12:00), verification scoring
(15:20, 23:20), model-blender (15:35, 23:35).

Why these slots:

- 10:00: NWRFC's evening batch is over by 07:00. One cron expression can only carry one minute field,
  so the morning pull moves from 10:30 to 10:00 with it.
- 19:00 (11 am PST): at 17:54 UTC on 2026-12-31 NOAA already had same-day forecasts for 226 of 262
  stations; almost nothing is issued 19:00-21:00. The afternoon batch (21:00-02:00) is picked up next morning.
- 12:30: after the 12:00 USGS pull (~13 min). Done by ~13:17, before scoring and the blender, which
  until now started while ResidCast was still running.
- Nothing else is scheduled 18:15-20:15 in any crontab or timer visible to `geoskimoto`.
- In PDT every local time is an hour later: images ready about 7:10 am and 1:50 pm.

## What two ResidCast runs a day changes

ResidCast's cache files a run under its gage-local day (a later issuance the same day replaces the
earlier one), so scoring still sees one NWRFC run per date. But the midday run and the next morning's
run carry the same `issued_at` date. Requirements:

- **D1** `ResidCastAdapter.get_forecasts()` returns at most one entry per (`model_key`, `run_date`): the
  first in the client's order, which is newest first. Order is otherwise preserved. An entry whose data
  is empty is not a run and must not shadow an older usable one.
- **D2** `num_runs` counts issue dates per `model_key`. The adapter asks its client for
  `min(2 * num_runs, 20)` runs (20 is resid-cast's cap) and returns at most `num_runs` entries per `model_key`. With one run a day it returns the newest
  `num_runs`, as before.

Not done here (D3, dropped): `RecentVerificationClient.fetch_resid_cast()` still asks for the last 20
runs, because resid-cast's `/stations/{id}/forecasts/` rejects `limit` above 20. With two runs a day,
20 runs will cover about 10 issue dates instead of 20, reached gradually over the 10 days after the
midday round starts, which shrinks the matched sample in the 14-day comparison. Fix: raise that cap in
resid-cast (`forecast_service/api/routes.py`, `le=20`), restart `resid-cast-api`, then ask for 40 here.
