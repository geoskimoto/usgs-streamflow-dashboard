#!/usr/bin/env bash
# Deploys PR #15, runs the dashboard with 3 processes, and limits requests per address. Run as root:
#   bash deploy_public_release1.sh
# Plan: docs/superpowers/plans/2027-01-02-public-dashboard.md
# Each setting is undone if its own check fails. Safe to run again.
set -euo pipefail

SITE_USER=streamflowdash
HOST=dashboard.streamflows.org
APP=/home/streamflowdash/htdocs/$HOST
SERVICE=streamflow-dashboard.service
WORKERS=3
DROPIN=/etc/systemd/system/$SERVICE.d/workers.conf
NGINX=/etc/nginx
LIMIT=
step() { printf '\n=== %s\n' "$*"; }
die() { echo "STOP: $*" >&2; exit 1; }
in_app() { sudo -H -u "$SITE_USER" git -C "$APP" "$@"; }

# Waits until the app answers and all its processes are running.
healthy() {
  local pid n
  for _ in $(seq 60); do
    pid=$(systemctl show -p MainPID --value "$SERVICE")
    n=$(pgrep -c -P "$pid" || true)
    if [ "$pid" != 0 ] && [ "$n" = "$1" ] && curl -fs --max-time 5 -o /dev/null http://127.0.0.1:8050/health; then
      echo "Running with $n process(es)."
      return 0
    fi
    sleep 2
  done
  return 1
}

step "Checks"
[ "$(id -u)" = 0 ] || die "run this as root."
[ -d "$APP/.git" ] || die "$APP is not a git checkout."
systemctl cat "$SERVICE" >/dev/null || die "$SERVICE not found."
nginx -t 2>/dev/null || die "the current nginx settings already fail 'nginx -t'. Nothing was changed."
echo "OK"

step "1. Pull the code"
before=$(in_app rev-parse HEAD)
in_app pull --ff-only origin main || die "the pull failed. Nothing else was changed."
[ -f "$APP/usgs_dashboard/components/about.py" ] || die "release 1 is not in the code. Is PR #15 merged?"
in_app log --oneline -1

step "2. Run $WORKERS processes"
if [ "$before" = "$(in_app rev-parse HEAD)" ] && grep -qs -- "--workers $WORKERS " "$DROPIN" && healthy "$WORKERS"; then
  echo "Already set up, so no restart."
else
mkdir -p "$(dirname "$DROPIN")"
cat > "$DROPIN" <<CONF
[Service]
ExecStart=
ExecStart=$APP/.venv/bin/gunicorn --bind 127.0.0.1:8050 --workers $WORKERS --timeout 120 app:server
CONF
systemctl daemon-reload
systemctl restart "$SERVICE" || true
if ! healthy "$WORKERS"; then
  journalctl -u "$SERVICE" -n 30 --no-pager || true
  rm -f "$DROPIN"
  systemctl daemon-reload
  systemctl restart "$SERVICE" || true
  healthy 1 || true
  die "the app did not start with $WORKERS processes, so that setting was removed. The new code is still in place."
fi
fi

step "3. Limit requests per address"
# In its own file, not the site's vhost, because CloudPanel rewrites vhosts. Requests to other sites get
# an empty key, and nginx does not count those.
limit_conf() {
  cat <<CONF
# Written by deploy_public_release1.sh. Applies to $HOST only.
map \$host \$streamflow_dashboard_client {
    default "";
    $HOST \$binary_remote_addr;
}
limit_req_zone \$streamflow_dashboard_client zone=streamflow_dashboard:10m rate=10r/s;
limit_req zone=streamflow_dashboard burst=200 nodelay;
CONF
}
# nginx.conf decides which folder is read, so use the first one that nginx reports reading.
for dir in "$NGINX/conf.d" "$NGINX/sites-enabled"; do
  [ -d "$dir" ] || continue
  LIMIT=$dir/streamflow-dashboard-limit.conf
  limit_conf > "$LIMIT"
  if ! out=$(nginx -t 2>&1); then
    rm -f "$LIMIT"
    echo "$out" >&2
    die "nginx did not accept the limit, so it was removed. nginx was not reloaded; steps 1 and 2 are done."
  fi
  if nginx -T 2>/dev/null | grep -F "# configuration file $LIMIT" >/dev/null; then
    echo "Limit written to $LIMIT"
    break
  fi
  rm -f "$LIMIT"
  LIMIT=
done
[ -n "$LIMIT" ] || die "nginx reads neither conf.d nor sites-enabled, so there is no limit. Steps 1 and 2 are done."
systemctl reload nginx
sleep 2

step "4. Try the limit"
# 400 quick requests from this server. Only this server's own address is slowed, for a few seconds.
codes=$(curl -s -Z --parallel-max 40 --max-time 30 --resolve "$HOST:443:127.0.0.1" \
  -o /dev/null -w '%{http_code}\n' "https://$HOST/health?[1-400]" || true)
echo "Answers by status code (200 = served, 503 = refused by the limit):"
sort <<<"$codes" | uniq -c
grep -q '^200$' <<<"$codes" || die "no request was served. Undo the limit: rm $LIMIT && systemctl reload nginx"
if grep -q '^503$' <<<"$codes"; then
  echo "The limit works."
else
  echo "WARNING: nothing was refused, so the limit may not apply. Everything else is done."
fi

step "Done"
echo "Undo the processes: rm $DROPIN && systemctl daemon-reload && systemctl restart $SERVICE"
echo "Undo the limit:     rm $LIMIT && systemctl reload nginx"
