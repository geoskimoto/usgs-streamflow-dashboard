#!/usr/bin/env bash
# Deploys PR #12, then sets two forecast rounds a day. Run as root:
#   bash set_forecast_schedule.sh
# Plan: docs/superpowers/plans/2026-12-31-twice-daily-forecast-schedule.md
# Checks everything first and changes nothing if a check fails. Safe to run again.
#   UTC            morning   midday
#   NWRFC pull     10:00     19:00    DataOps pull configuration 2
#   ResidCast      12:30     19:10    resid-cast-forecast.timer
#   rebuild_plots  13:30     20:15    streamflowdash crontab
#   rebuild_pngs   13:45     20:30    streamflowdash crontab
set -euo pipefail

SITE_USER=streamflowdash
APP=/home/streamflowdash/htdocs/dashboard.streamflows.org
OPS=/home/streamflow/streamflow-dataOps/streamflow-dataOps
SPOOL=/var/spool/cron/crontabs
DROPIN=/etc/systemd/system/resid-cast-forecast.timer.d/schedule.conf
PULL_CRON='0 10,19 * * *'
BACKUP=/root/forecast_schedule_backup_$(date +%Y%m%d%H%M%S)
step() { printf '\n=== %s\n' "$*"; }
die() { echo "STOP: $*" >&2; exit 1; }
in_app() { sudo -H -u "$SITE_USER" bash -c 'cd "$1" && shift && "$@"' _ "$APP" "$@"; }

# DataOps' own Django, with the same user, folder and settings file as its service.
ops() {  # ops show | ops set
  systemd-run --quiet --pipe --wait --collect --uid=streamflow --gid=streamflow \
    -p WorkingDirectory="$OPS" -p EnvironmentFile="$OPS/.env" \
    -E SCHED_MODE="$1" -E SCHED_CRON="$PULL_CRON" \
    "$OPS/venv/bin/python" manage.py shell -c '
import os
from datetime import datetime, timezone
from croniter import croniter
from django.apps import apps
M = next(m for m in apps.get_models() if m._meta.db_table == "pull_configurations")
c = M.objects.get(pk=2)
assert c.data_source == "NOAA_RFC" and c.schedule_type == "custom" and c.is_enabled, "configuration 2 is not the active NWRFC pull"
cron = os.environ["SCHED_CRON"]
nxt = croniter(cron, datetime.now(timezone.utc)).get_next(datetime)
if os.environ["SCHED_MODE"] == "set":
    M.objects.filter(pk=2).update(schedule_value=cron, next_run_at=nxt)
    c.refresh_from_db()
print("PULL|%s|%s|next %s" % (c.name, c.schedule_value, c.next_run_at))
' | grep '^PULL|'
}

# The most runs the running ResidCast API will return per request; 0 when it does not answer.
api_limit() {
  curl -s --max-time 5 http://127.0.0.1:8001/openapi.json | python3 -I -c '
import json, sys
try:
    get = json.load(sys.stdin)["paths"]["/api/v1/stations/{nwrfc_id}/forecasts/"]["get"]
    print(next(p["schema"]["maximum"] for p in get["parameters"] if p["name"] == "limit"))
except Exception:
    print(0)
' || true
}

# stdin: a crontab. stdout: the same crontab with the two rebuild jobs on the new times.
edit_cron() {
  python3 -I -c '
import re, sys
TIMES = {"plots": ("30 13", "15 20"), "pngs": ("45 13", "30 20")}
JOB = re.compile(r"^\s*\d+\s+[\d,]+\s+\*\s+\*\s+\*\s+(.*manage_cache\.py\s+rebuild_(plots|pngs)\b.*)$")
lines, seen, out = sys.stdin.read().splitlines(), {}, []
for line in lines:
    if line.lstrip().startswith("#") or not re.search(r"manage_cache\.py\s+rebuild_(plots|pngs)\b", line):
        out.append(line); continue
    m = JOB.match(line)
    if not m or len(re.findall(r"rebuild_(?:plots|pngs)\b", line)) != 1:
        sys.exit("a rebuild line is not a plain daily job; edit it by hand")
    cmd, kind = m[1].replace("--nwrfc", "--all-forecasts"), m[2]
    if kind in seen:
        if seen[kind] != cmd:
            sys.exit(f"two different rebuild_{kind} jobs; edit them by hand")
        continue
    seen[kind] = cmd
    out += [f"{t} * * * {cmd}" for t in TIMES[kind]]
if len(seen) != 2:
    sys.exit("expected both a rebuild_plots and a rebuild_pngs job")
print("\n".join(out))
'
}

# Daily or weekly jobs of any user that start inside the two windows.
neighbours() {
  python3 -I -c '
import os, re, sys
WINDOWS = [(12*60+15, 14*60+10), (18*60+50, 21*60)]
def values(field, top):
    got = set()
    for part in field.split(","):
        rng, _, stp = part.partition("/")
        lo, hi = (0, top) if rng == "*" else (rng.split("-") * 2)[:2]
        if rng != "*" and stp and "-" not in rng: hi = top
        got |= set(range(int(lo), int(hi) + 1, int(stp or 1)))
    return got
for user in sorted(os.listdir(sys.argv[1])):
    for line in open(os.path.join(sys.argv[1], user), errors="replace"):
        f = line.split(None, 5)
        if len(f) < 6 or line.startswith("#") or "=" in f[0]: continue
        if re.search(r"manage_cache\.py\s+rebuild_(plots|pngs)\b", line): continue
        try: mins, hrs = values(f[0], 59), values(f[1], 23)
        except ValueError: continue
        if len(hrs) > 12 or (f[2] != "*" and f[3] != "*"): continue   # hourly, or a dated one-shot
        hit = sorted(h*60+m for h in hrs for m in mins if any(a <= h*60+m < b for a, b in WINDOWS))
        if hit: print("  %02d:%02d  %-14s %s" % (hit[0]//60, hit[0]%60, user, f[5].strip()[:90]))
' "$SPOOL"
}

main() {
  step "1/6 Checks (nothing is changed yet)"
  [ "$(id -u)" = 0 ] || die "run this as root"
  old=$(crontab -u "$SITE_USER" -l) || die "cannot read the $SITE_USER crontab"
  new=$(edit_cron <<<"$old") || die "the $SITE_USER crontab does not look as expected"
  pull=$(ops show) || die "could not read the NWRFC pull from DataOps"
  echo "NWRFC pull now: $pull"
  in_app git fetch -q origin main
  in_app git grep -qF '{"limit": 40}' origin/main -- resid_cast/recent_verification_client.py \
    || die "PR #12 is not merged yet. Merge it, then run this again."
  in_app git merge-base --is-ancestor HEAD origin/main || die "production has commits that main lacks"
  near=$(neighbours) || die "could not read every crontab"
  if [ -n "$near" ]; then
    echo "Other cron jobs starting between 12:15-14:10 or 18:50-21:00 UTC:"; echo "$near"
    read -r -p "Go ahead anyway? [y/N] " answer
    [[ $answer == [yY]* ]] || die "nothing was changed"
  else
    echo "No other user's cron jobs start in the two windows."
  fi

  step "2/6 Backup"
  (umask 077; mkdir "$BACKUP"
   printf '%s\n' "$old" > "$BACKUP/$SITE_USER.crontab"
   printf '%s\n' "$pull" > "$BACKUP/nwrfc_pull.txt"
   in_app git rev-parse HEAD > "$BACKUP/dashboard_commit.txt"
   if [ -f "$DROPIN" ]; then cp "$DROPIN" "$BACKUP/"; fi)
  echo "$BACKUP"
  trap 'echo "FAILED part way. Previous settings are in $BACKUP" >&2' ERR

  step "3/6 ResidCast API (40-run limit), then dashboard code"
  # The dashboard asks for 40 runs, which the API refuses until it has restarted with the new limit.
  if [ "$(api_limit)" -lt 40 ]; then
    systemctl restart resid-cast-api.service
    for _ in $(seq 1 30); do [ "$(api_limit)" -ge 40 ] && break; sleep 2; done
  fi
  [ "$(api_limit)" -ge 40 ] || die "resid-cast-api does not offer 40 runs; dashboard and schedules not changed"
  echo "ResidCast API offers $(api_limit) runs"
  in_app git merge --ff-only -q origin/main
  in_app git --no-pager log --oneline -1
  systemctl restart streamflow-dashboard.service
  code=
  for _ in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8050/ || true)
    case $code in 200|302) break;; esac
    sleep 2
  done
  case $code in 200|302) echo "Dashboard answers (HTTP $code)";; *) die "dashboard is not answering (HTTP $code); schedules not changed";; esac

  step "4/6 ResidCast timer: 12:30 and 19:10 UTC"
  mkdir -p "$(dirname "$DROPIN")"
  # The empty OnCalendar= clears the 15:00 in the main unit file.
  printf '%s\n' '# Twice daily: after the 12:00 USGS pull, and after the 19:00 NWRFC pull.' \
    '# See usgs-streamflow-dashboard docs/superpowers/plans/2026-12-31-twice-daily-forecast-schedule.md' \
    '[Timer]' 'OnCalendar=' 'OnCalendar=*-*-* 12:30:00 UTC' 'OnCalendar=*-*-* 19:10:00 UTC' > "$DROPIN"
  systemctl daemon-reload
  systemctl restart resid-cast-forecast.timer

  step "5/6 Plots and PNGs: $SITE_USER crontab"
  printf '%s\n' "$new" | crontab -u "$SITE_USER" -

  step "6/6 NWRFC pull: 10:00 and 19:00 UTC"
  ops set

  step "Result"
  systemctl list-timers resid-cast-forecast.timer --no-pager | head -2
  crontab -u "$SITE_USER" -l | grep -E 'manage_cache\.py'
  echo "Done. Backup: $BACKUP"
}
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main; fi
