#!/usr/bin/env bash
# This folder is for running the site on a machine of your own. The live
# site runs on Vercel and uses nothing in it (README, "Running it on a
# machine of your own").
#
# Run this on the machine that will host the site. It fetches Handyman Kochi
# from GitHub (git clone the first time, git pull after that) and installs or
# updates the service.
#
# First time:
#   git clone https://github.com/sidwritescode/handyman-kochi.git ~/handyman-kochi
#   bash ~/handyman-kochi/deploy/setup.sh
#
# To update later, run the second line again.
set -euo pipefail

main() {
  local repo="${HANDYMAN_REPO:-https://github.com/sidwritescode/handyman-kochi.git}"
  local dir="${HANDYMAN_SRC:-$HOME/handyman-kochi}"

  if ! command -v git >/dev/null; then
    echo "Installing git..."
    sudo apt-get update -qq </dev/null
    sudo apt-get install -y -qq git </dev/null
  fi

  if [ -d "$dir/.git" ]; then
    echo "Updating $dir from GitHub..."
    git -C "$dir" pull --ff-only </dev/null
  else
    echo "Cloning $repo into $dir..."
    git clone --depth 1 "$repo" "$dir" </dev/null
  fi
  echo "Code is at commit $(git -C "$dir" rev-parse --short HEAD)."

  sudo bash "$dir/deploy/install.sh" </dev/null
}

# Wrapped in a function so the whole script is read before anything runs.
main "$@"
