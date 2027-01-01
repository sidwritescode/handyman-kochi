#!/usr/bin/env bash
# This folder is for running the site on a machine of your own. The live
# site runs on Vercel and uses nothing in it (README, "Running it on a
# machine of your own").
#
# Install or update the Handyman Kochi service on this machine. Run with sudo.
#
#   code     /opt/handyman-kochi              owned by root, read-only to the site
#   data     /var/lib/handyman-kochi          the only place the site can write
#   user     handyman                         no login, no home, no sudo
#   updater  /usr/local/lib/handyman-kochi    pulls the main branch every 30 minutes
#   settings /etc/handyman-kochi/site.env     this machine's limits, never overwritten
#
# The app files themselves are always taken from GitHub by update.sh, so what
# runs is what is on the main branch.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/handyman-kochi
LIB=/usr/local/lib/handyman-kochi
ETC=/etc/handyman-kochi
STATE=/var/lib/handyman-kochi-update
UNIT=handyman-kochi.service
UPDATE_UNIT=handyman-kochi-update.service
TIMER=handyman-kochi-update.timer
DROPIN=/etc/systemd/system/$UNIT.d
PORT=8080
DEFAULT_REPO=https://github.com/sidwritescode/handyman-kochi.git

[ "$(id -u)" = 0 ] || { echo "Please run with sudo."; exit 1; }
for tool in python3 git systemctl; do
  command -v "$tool" >/dev/null || { echo "$tool is not installed."; exit 1; }
done
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 7) else 1)' \
  || { echo "Python 3.7 or newer is needed (found $(python3 -V))."; exit 1; }

if ! systemctl is-active --quiet "$UNIT" && ss -ltn 2>/dev/null | grep -qE "[:.]$PORT[[:space:]]"; then
  echo "Port $PORT is already in use by something else:"
  ss -ltnp | grep -E "[:.]$PORT[[:space:]]" || true
  exit 1
fi

if ! id handyman >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin handyman
fi

# Auto-update follows the repository this checkout was cloned from (so a fork
# follows the fork). Only plain https GitHub addresses are accepted.
REPO="$(git config --file "$SRC/.git/config" --get remote.origin.url 2>/dev/null || true)"
if ! [[ "$REPO" =~ ^https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  REPO="$DEFAULT_REPO"
fi

install -d -o root -g root -m 0755 "$APP" "$LIB" "$ETC" "$STATE"
install -o root -g root -m 0755 "$SRC/deploy/update.sh" "$LIB/update.sh"
printf 'HANDYMAN_REPO=%s\nHANDYMAN_BRANCH=main\n' "$REPO" > "$ETC/update.env"
chmod 0644 "$ETC/update.env"

# Settings for this machine only. Written once, then left alone for good.
if [ ! -f "$ETC/site.env" ]; then
  cat > "$ETC/site.env" <<'SITE'
# Handyman Kochi settings for this machine. Install and updates never touch
# this file. Remove the # to change a value, then run:
#   sudo systemctl restart handyman-kochi
#HANDYMAN_MAX_DATA_MB=1024
#HANDYMAN_MAX_JOBS=500
#HANDYMAN_MAX_IMAGE_MB=5
#HANDYMAN_MAX_AUDIO_MB=5
#HANDYMAN_MAX_CONNECTIONS=100
SITE
  chmod 0644 "$ETC/site.env"
fi
install -o root -g root -m 0644 "$SRC/deploy/$UNIT" "$SRC/deploy/$UPDATE_UNIT" "$SRC/deploy/$TIMER" /etc/systemd/system/
rm -rf "$DROPIN"

healthy() {
  local _
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/api/health', timeout=3).read()" 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  return 1
}

echo "Fetching the app from $REPO ..."
HANDYMAN_FORCE=1 HANDYMAN_NO_RESTART=1 "$LIB/update.sh"

systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1
systemctl restart "$UNIT"

SANDBOX="full"
if ! healthy; then
  echo "The service did not start with the full sandbox. Log:"
  journalctl -u "$UNIT" -n 15 --no-pager || true
  echo "Retrying without the system-call filter (everything else stays on)..."
  install -d -m 0755 "$DROPIN"
  printf '[Service]\nSystemCallFilter=\nSystemCallArchitectures=\nMemoryDenyWriteExecute=no\n' > "$DROPIN/10-compat.conf"
  systemctl daemon-reload
  systemctl restart "$UNIT"
  SANDBOX="reduced (no system-call filter)"
  if ! healthy; then
    echo "The service still is not answering on port $PORT. Log:"
    systemctl status "$UNIT" --no-pager -l || true
    journalctl -u "$UNIT" -n 40 --no-pager || true
    exit 1
  fi
fi

# Run the updater once through its own sandboxed unit, forced, so the whole
# automatic path (fetch, replace, restart, health check) is proven right now.
systemctl enable --now "$TIMER" >/dev/null 2>&1
touch "$STATE/force"
AUTO="every 30 minutes (timer $(systemctl is-active "$TIMER"))"
if ! systemctl start "$UPDATE_UNIT"; then
  AUTO="FAILED its test run - the site is up, but it will not update itself"
  journalctl -u "$UPDATE_UNIT" -n 25 --no-pager || true
fi

echo "=== Handyman Kochi is running ==="
echo "health:       $(python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:$PORT/api/health', timeout=3).read().decode())" 2>&1)"
echo "version:      $(cut -c1-7 "$APP/.commit" 2>/dev/null || echo unknown) from $REPO"
echo "at boot:      $(systemctl is-enabled "$UNIT")"
echo "auto-update:  $AUTO"
echo "sandbox:      $SANDBOX"
echo "runs as:      $(ps -o user= -p "$(systemctl show -p MainPID --value "$UNIT")" 2>/dev/null || echo unknown)"
echo "exposure:     $(systemd-analyze security "$UNIT" --no-pager 2>/dev/null | tail -n 1 || echo 'n/a')"
echo "open it at:   http://$(hostname).local:$PORT"
case "$AUTO" in FAILED*) exit 1 ;; esac
