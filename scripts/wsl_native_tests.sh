#!/usr/bin/env bash
# The WSL half of .github/workflows/h626-windows-wsl-native.yml: the checkout that Windows made is cloned into the
# Linux, installed there as its own user, and does what Windows did before it: the lines of docs/WINDOWS.md and the
# tests that both sides run. Run as root in a fresh Ubuntu, in the folder of the checkout:
#   wsl -d Ubuntu-24.04 -u root -- bash scripts/wsl_native_tests.sh
# It leaves h626-wsl.xml and h626-wsl.json beside the ones of Windows.
set -euo pipefail

source_tree=$(pwd -P)
grep -qi microsoft /proc/sys/kernel/osrelease || { echo "this is not WSL" >&2; exit 1; }
uname -a

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q git python3-venv bubblewrap >/dev/null
id nerva >/dev/null 2>&1 || useradd --create-home --shell /bin/bash nerva
results=$(mktemp -d); chown nerva "$results"

# Its own clone, in the file system of the Linux: that is where the guide puts it. PATH stays as WSL made it, with the
# folders of Windows behind those of the Linux.
status=0
runuser -u nerva -- env HOME=/home/nerva SOURCE="$source_tree" RESULTS="$results" JARVIS_TESTING=1 NERVA_HOST_NATIVE=wsl \
  bash -euo pipefail <<'INNER' || status=$?
cd ~
git config --global --add safe.directory '*'
git clone -q "$SOURCE" nerva
cd nerva
python3 -m venv .venv
for lock in requirements.lock requirements-beta.lock requirements-dev.lock; do
  .venv/bin/pip install -q --require-hashes -r "$lock"
done
.venv/bin/python scripts/host_matrix.py --expect wsl --json "$RESULTS/h626-wsl.json"
mapfile -t tests < <(.venv/bin/python scripts/host_matrix.py --tests)
.venv/bin/python -m pytest "${tests[@]}" -v --tb=short --timeout=300 --junitxml="$RESULTS/h626-wsl.xml"
INNER
cp "$results"/h626-wsl.* "$source_tree/" || true
exit "$status"
