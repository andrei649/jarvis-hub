#!/usr/bin/env bash
#
# backup-data.sh — Backup & restore Jarvis personal data (H12.15).
#
# agents/data/ + memory_logs/ are git-ignored (local-first ethos) and hold the
# ONLY real-data state: H8 personal memory, sessions/checkpoints, audit log,
# user-built workflows, and the ingested corpus. They are not in git and not on
# GitHub — so a `git clean`/reinstall wipes them permanently. This script gives
# you a local safety net.
#
# Usage:
#   scripts/backup-data.sh                       # an encrypted backup in ./backups/
#   scripts/backup-data.sh backup [dir]          # an encrypted backup in [dir]
#   scripts/backup-data.sh backup --plain [dir]  # a readable copy, see below
#   scripts/backup-data.sh restore <file>        # restore from an archive (overwrites)
#   scripts/backup-data.sh list                  # list existing backups
#
# Env: BACKUP_DIR overrides the default destination (e.g. an external drive).
#
# A backup is sealed with the key the hub's own backups use, and the command names that key:
# keep a copy of it away from this machine. A --plain copy needs no key, so whoever holds
# the file can read the stored credentials (H253).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIRS=(agents/data memory_logs)
DEST="${BACKUP_DIR:-$ROOT/backups}"
KEEP=14  # retain the most recent N backups

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-1}"; }

# The Python that runs Nerva (its virtual environment first).
python_bin() {
  local p
  for p in "$ROOT/.venv/bin/python" "$ROOT/venv/bin/python" "${VIRTUAL_ENV:-/nonexistent}/bin/python"; do
    [ -x "$p" ] && { echo "$p"; return; }
  done
  command -v python3 || command -v python || true
}

sealed() {  # <create|restore> <dir|file> — both absolute
  local py; py="$(python_bin)"
  [ -n "$py" ] || { echo "Python was not found." >&2; return 1; }
  (cd "$ROOT" && "$py" -m agents.core.checkout_backup "$1" "$ROOT" "$2")
}

copies() {  # newest first
  ls -1t "$DEST"/jarvis-data-*.tar.gz "$DEST"/jarvis-data-*.tar.gz.enc 2>/dev/null || true
}

cmd="${1:-backup}"
case "$cmd" in
  backup)
    plain=0
    shift || true
    for arg in "$@"; do
      case "$arg" in
        --plain) plain=1 ;;
        -*) echo "Unknown option: $arg" >&2; usage 1 ;;
        "") ;;
        *) DEST="$arg" ;;
      esac
    done
    present=()
    for d in "${DATA_DIRS[@]}"; do [ -e "$ROOT/$d" ] && present+=("$d"); done
    if [ "${#present[@]}" -eq 0 ]; then
      echo "Nothing to back up yet (no agents/data or memory_logs)."; exit 0
    fi
    umask 077
    mkdir -p "$DEST"
    DEST="$(cd "$DEST" && pwd)"
    if [ "$plain" -eq 1 ]; then
      ts="$(date +%Y%m%d-%H%M%S)"
      out="$DEST/jarvis-data-$ts.tar.gz"
      tar -czf "$out" -C "$ROOT" "${present[@]}"
      echo "✓ Backup created: $out ($(du -h "$out" | cut -f1))"
      echo "  Not encrypted: whoever holds this file can read your stored credentials." >&2
    elif ! sealed create "$DEST"; then
      echo "No backup was made. A readable copy, with your credentials in it: $0 backup --plain" >&2
      exit 1
    fi
    # Retention: drop everything older than the most recent $KEEP.
    copies | tail -n "+$((KEEP+1))" | while IFS= read -r old; do rm -f -- "$old"; done
    ;;
  restore)
    arc="${2:-}"
    [ -f "$arc" ] || { echo "Archive not found: '${arc:-}'"; usage 1; }
    echo "About to restore '$arc' into $ROOT"
    echo "This OVERWRITES current agents/data/ and memory_logs/. Stop the hub first."
    read -r -p "Continue? [y/N] " ans
    [ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "Aborted."; exit 1; }
    case "$arc" in
      *.enc) sealed restore "$(cd "$(dirname "$arc")" && pwd)/$(basename "$arc")" ;;
      *) tar -xzf "$arc" -C "$ROOT" ;;
    esac
    echo "✓ Restored from $arc"
    ;;
  list)
    found="$(copies)"
    echo "${found:-No backups in $DEST}"
    ;;
  -h|--help|help) usage 0 ;;
  *) echo "Unknown command: $cmd"; usage 1 ;;
esac
