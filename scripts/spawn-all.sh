#!/usr/bin/env bash
# ASTRYX nucleus·spawn-all — bring the WHOLE org back as itself.
#
# A reboot restarts the systemd services (all enabled) but the RESIDENTS live in
# tmux with no unit behind them, so the org came back a set of dead sessions until
# someone hand-ran spawn.sh 12 times (the "please respawn the residents" gap,
# 2026-07-26). This closes it: units/astryx-residents.service runs this at boot.
#
# The agents/ tree IS the roster. spawn.sh is idempotent (skips a live body) and
# itself refuses examples and tombstoned charters — so enumerating every stem and
# feeding each to spawn.sh is safe, re-runnable, and needs no separate list to drift.
# Also runnable by hand any time: ./scripts/spawn-all.sh
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Residents' channel servers need the org's postgres (docker container, ~50s to
# accept after a cold boot). Wait for it before waking anyone, or they race a dead
# socket. Bounded so a genuinely-absent DB can't hang boot forever.
DSN=$(venv/bin/python src/astryx/config.py dsn --file)   # the ONE resolver (plan-11324 S3a)
for _ in $(seq 1 60); do
  # the venv's driver, never a host psql (optional: a host without one waited the full 120s on every boot)
  venv/bin/python -c 'import sys, psycopg; psycopg.connect(sys.argv[1], connect_timeout=3).close()' "$DSN" >/dev/null 2>&1 && break
  sleep 2
done

# the ONE roster rule (src/astryx/core/charter.py): a find here spawned seed's onboard.md as an agent
mapfile -t AGENTS < <(venv/bin/python src/astryx/core/charter.py --roster)

echo "spawn-all: ${#AGENTS[@]} charters in the tree"
for a in "${AGENTS[@]}"; do
  # || true: spawn.sh exits non-zero for a tombstoned charter or an already-live
  # body — expected, never a reason to abort the rest of the roster.
  ./scripts/spawn.sh "$a" || true
  sleep 2
done
echo "spawn-all: done"
