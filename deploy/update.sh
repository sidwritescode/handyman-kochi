#!/usr/bin/env bash
# Fetch the latest Handyman Kochi from GitHub and put it live on this
# machine.
#
# This folder is for running the site on a machine of your own. The live
# site runs on Vercel and uses nothing in it (README, "Running it on a
# machine of your own").
#
# install.sh copies this to /usr/local/lib/handyman-kochi/update.sh, and a
# systemd timer runs it every 30 minutes.
#
# It only ever replaces the app files: the Python files at the top level of
# the repository and of its handyman_kochi package, and the page's files in
# static/. Never anything in another folder.
# The service definition, the sandbox and this script itself are NOT updated
# automatically; for those, run deploy/setup.sh by hand. So a change merged to
# the main branch can alter the site, but cannot alter what the site is
# allowed to do on the machine.
#
# If the new version does not start, the previous one is restored and that
# commit is skipped until a newer one arrives.
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "Run as root."; exit 1; }

# Settings written by install.sh (repository URL and branch).
if [ -f /etc/handyman-kochi/update.env ]; then
  # shellcheck disable=SC1091
  . /etc/handyman-kochi/update.env
fi

REPO="${HANDYMAN_REPO:-https://github.com/sidwritescode/handyman-kochi.git}"
BRANCH="${HANDYMAN_BRANCH:-main}"
STATE="${HANDYMAN_UPDATE_STATE:-/var/lib/handyman-kochi-update}"
APP=/opt/handyman-kochi
UNIT=handyman-kochi.service
PORT="${HANDYMAN_PORT:-8080}"
SRC="$STATE/repo"
PREV="$STATE/previous"

export HOME="$STATE" GIT_TERMINAL_PROMPT=0
# Never run hooks from, or create symlinks out of, the fetched repository.
GIT="git -c core.hooksPath=/dev/null -c core.symlinks=false"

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

force=""
if [ -n "${HANDYMAN_FORCE:-}" ] || [ -e "$STATE/force" ]; then
  force=1
  rm -f "$STATE/force"
fi

latest="$($GIT ls-remote "$REPO" "refs/heads/$BRANCH" | cut -f1)"
[ -n "$latest" ] || { echo "Could not read branch $BRANCH of $REPO."; exit 1; }
current="$(cat "$APP/.commit" 2>/dev/null || true)"
rejected="$(cat "$STATE/rejected" 2>/dev/null || true)"

if [ -z "$force" ]; then
  if [ "$latest" = "$current" ]; then
    echo "Already on ${latest:0:7}."
    exit 0
  fi
  if [ "$latest" = "$rejected" ]; then
    echo "Commit ${latest:0:7} failed to start earlier; waiting for a newer one."
    exit 0
  fi
fi

# ---- fetch -----------------------------------------------------------------
if [ ! -d "$SRC/.git" ]; then
  rm -rf "$SRC"
  $GIT init --quiet "$SRC"
fi
$GIT -C "$SRC" fetch --quiet "$REPO" "refs/heads/$BRANCH"
$GIT -C "$SRC" checkout --quiet --force --detach FETCH_HEAD
$GIT -C "$SRC" clean -fdxq
head="$($GIT -C "$SRC" rev-parse HEAD)"

# ---- stage: only known app files, only plain files ----------------------------
stage="$(mktemp -d "$STATE/stage.XXXXXX")"
trap 'rm -rf "$stage"' EXIT

plain() { [ -f "$1" ] && [ ! -L "$1" ]; }

# The site is the handyman_kochi package, with the page's files in its
# static/. At the top level are only the launchers (server.py is what the
# service runs).
code="handyman_kochi"
for name in server.py "$code/server.py" "$code/storage.py"; do
  plain "$SRC/$name" || { echo "The repository has no $name; not updating."; exit 1; }
done
mkdir -p "$stage/$code/static"

# Every Python file at the top level is part of the app,
for path in "$SRC"/*.py; do
  plain "$path" || continue
  install -m 0644 "$path" "$stage/"
done
# and every Python file of the package itself (not of any folder inside it).
for path in "$SRC/$code"/*.py; do
  plain "$path" || continue
  install -m 0644 "$path" "$stage/$code/"
done
for path in "$SRC/$code"/static/*; do
  plain "$path" || continue
  case "${path##*.}" in
    html|css|js|svg|png|jpg|webp|ico) install -m 0644 "$path" "$stage/$code/static/" ;;
  esac
done
plain "$stage/$code/static/index.html" || { echo "The repository has no $code/static/index.html; not updating."; exit 1; }

# Parse (do not run) the Python files, so a syntax error never goes live.
python3 -B -c '
import ast, sys
for path in sys.argv[1:]:
    with open(path, encoding="utf-8") as handle:
        ast.parse(handle.read(), path)
' "$stage"/*.py "$stage/$code"/*.py || { echo "Commit ${head:0:7} has a Python syntax error; not updating."; exit 1; }

# Version and contributor names for the site footer, from the commit history.
$GIT -C "$SRC" log --format='%an' | python3 -B -c '
import collections, json, sys, time
names = collections.Counter(line.strip()[:60] for line in sys.stdin if line.strip())
json.dump({
    "commit": sys.argv[1],
    "updated": int(time.time()),
    "repo": sys.argv[2],
    "contributors": [{"name": name, "commits": count} for name, count in names.most_common(200)],
}, sys.stdout, ensure_ascii=False)
' "$head" "${REPO%.git}" > "$stage/about.json"
echo "$head" > "$stage/.commit"

# ---- put it live ---------------------------------------------------------------
# What a version puts in the app folder is cleared before the next one is
# copied in, so a file that a newer version no longer has (or has moved, as
# when the code became a package) is not left lying there.
clear_app() {
  rm -f "$APP"/*.py
  rm -rf "$APP/static" "$APP/handyman_kochi"
}
restore() {
  [ -f "$PREV/server.py" ] || return 1
  clear_app
  cp -a "$PREV/." "$APP/"
}

rm -rf "$PREV"
mkdir -p "$PREV"
cp -a "$APP/." "$PREV/" 2>/dev/null || true
clear_app
if ! cp -R "$stage/." "$APP/"; then
  echo "Could not copy commit ${head:0:7} into place; putting the previous version back."
  restore || true
  exit 1
fi
chown -R root:root "$APP"
chmod -R u=rwX,go=rX "$APP"

if [ -n "${HANDYMAN_NO_RESTART:-}" ]; then
  echo "Files updated to ${head:0:7} (service not restarted)."
  exit 0
fi

systemctl restart "$UNIT"
if healthy; then
  rm -f "$STATE/rejected"
  echo "Now running ${head:0:7}."
  exit 0
fi

echo "Commit ${head:0:7} did not start. Log:"
journalctl -u "$UNIT" -n 20 --no-pager || true
echo "$head" > "$STATE/rejected"
if restore; then
  echo "Restoring the previous version."
  systemctl restart "$UNIT"
  healthy && echo "Previous version is running again." || echo "The previous version is not answering either."
fi
exit 1
