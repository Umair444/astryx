#!/usr/bin/env bash
# astryx · restore-verify — proves the newest backup actually RESTORES, not just exists.
#
# "we have a recent dump file" is NOT "we can recover." A dump that pg_restore chokes on
# — a missing extension, a PG-version skew, mid-file corruption the PGDMP-magic check in
# backup.sh can't see — would read freshness-GREEN in doctor while being worthless. That
# false guarantee is the backup-theater trap. This restores the NEWEST dump into a
# THROWAWAY scratch db, checks the core tables came back populated & sane against live,
# DROPs the scratch (NEVER touches the live DB), and stamps backups/.last-restore-ok on
# success. doctor goes RED if that stamp goes stale — i.e. a dump stopped restoring.
#
# Non-destructive, spends nothing, needs no owner decision. Weekly via astryx-restore-verify.
set -uo pipefail
cd "$(dirname "$0")/.."
. scripts/pgcontainer.sh                     # PG_CONTAINER: the one postgres container (the runtime's)
# plan-11324 S3a: the dumps and the stamp are the ORG's (its HOME's backups/), the DSN its own .env through the ONE
# resolver. One org (no host registry): BK is backups/ in this checkout, exactly as before; several orgs: the HOME's.
ROOT="$PWD"
BK=backups   # org-home: one org, this checkout IS the HOME (several: the HOME, below)
if [ -e "${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}" ]; then
  BK="$("$ROOT/venv/bin/python" "$ROOT/src/astryx/config.py" estate)/backups" || { echo "restore-verify: no org HOME" >&2; exit 1; }
fi

DSN=$("$ROOT/venv/bin/python" "$ROOT/src/astryx/config.py" dsn --file 2>/dev/null || true)
[ -n "$DSN" ] || { echo "restore-verify: no ASTRYX_DSN in .env" >&2; exit 1; }   # org-home: a message
# the scratch is named for THIS org's database (plan-10224 add-org-parity): astryx → astryx_restorecheck, as it always
# was; a cog org's astryx_lab → astryx_lab_restorecheck. One fixed name was every org's, and each run starts by
# DROPping it: two orgs' weekly verifies would drop each other's restore mid-check
SCRATCH="$(pg_dsn_db "$DSN")_restorecheck"
SCRATCH_DSN="${DSN%/*}/$SCRATCH"
# >>> super dsn
# cog-rls slice 2: a provisioned org's DSN is org_<key>, which can't CREATE DATABASE and counts only the rows its
# row-level security shows, while the dump (backup.sh's) holds every row. The verify is the PROVISIONER's, as the dump
# is: the root-only superuser file, on the same database (backup.sh's switch). Readable only under sudo/root; otherwise
# the org DSN is used and CREATE DATABASE fails LOUD below, never a partial verify.
SUPER_FILE=${ASTRYX_PG_SUPER_FILE:-/etc/astryx/pg-super.dsn}
if [ -r "$SUPER_FILE" ]; then
  # the DSNs ride the environment, never argv (ps shows argv to every user); a URL stays a URL, key=value stays key=value
  # one DSN per line: a key=value DSN holds spaces
  { read -r DSN && read -r SCRATCH_DSN; } < <(ORG_DSN="$DSN" SUPER_FILE="$SUPER_FILE" SCRATCH="$SCRATCH" "$ROOT/venv/bin/python" -c 'import os; from urllib.parse import quote, urlsplit
from psycopg.conninfo import make_conninfo, conninfo_to_dict
s = open(os.environ["SUPER_FILE"]).read().strip(); db = conninfo_to_dict(os.environ["ORG_DSN"]).get("dbname")
on = lambda d: urlsplit(s)._replace(path="/" + quote(d, safe="")).geturl() if "://" in s else make_conninfo(s, dbname=d)
print(on(db) if db else s); print(on(os.environ["SCRATCH"]))') \
    || { echo "restore-verify: the provisioner DSN file is unreadable as a DSN" >&2; exit 1; }
fi
# <<< super dsn

newest=$(ls -1t "$BK"/astryx-*.dump 2>/dev/null | head -1)
[ -n "$newest" ] || { echo "restore-verify: no backup to verify (run scripts/backup.sh first)" >&2; exit 1; }

# host psql/pg_restore if present (the norm — init.sh/backup.sh use host tools), else the container's
if command -v psql >/dev/null && command -v pg_restore >/dev/null; then MODE=host; else MODE=docker; fi
q_live()    { if [ "$MODE" = host ]; then psql "$DSN" "$@"; else pg_exec psql -U "$(pg_dsn_user "$DSN")" -d "$(pg_dsn_db "$DSN")" "$@"; fi; }
q_scratch() { if [ "$MODE" = host ]; then psql "$SCRATCH_DSN" "$@"; else pg_exec psql -U "$(pg_dsn_user "$DSN")" -d "$SCRATCH" "$@"; fi; }
# >>> restore client
# by the same rule as backup.sh's dump: a host pg_restore older than the server can't read its dumps ("unsupported
# version (1.16) in file header", 11-19: every table read "did NOT restore" from a sound dump)
if [ "$MODE" = host ] && host_pg_ok pg_restore; then RMODE=host; else RMODE=docker; fi
# <<< restore client
do_restore(){ if [ "$RMODE" = host ]; then pg_restore --no-owner -d "$SCRATCH_DSN" "$newest"; else pg_exec pg_restore --no-owner -U "$(pg_dsn_user "$DSN")" -d "$SCRATCH" < "$newest"; fi; }

# ALWAYS drop the scratch db, even on failure/interrupt — never leave it lying around
cleanup() { q_live -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "restore-verify: restoring ${newest##*/} into throwaway db '$SCRATCH' (live DB untouched) …"
q_live -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null 2>&1
q_live -c "CREATE DATABASE $SCRATCH" >/dev/null || { echo "restore-verify: cannot create scratch db" >&2; exit 1; }

# pg_restore can exit non-zero on IGNORABLE warnings, so the row-counts below are the
# AUTHORITATIVE gate — a truly-broken dump leaves the core tables absent or empty.
rerr=$(do_restore 2>&1 >/dev/null) || { echo "restore-verify: pg_restore reported issues — checking tables anyway" >&2
  printf '%s\n' "$rerr" | tail -3 | sed 's/^/  pg_restore: /' >&2; }

# >>> verify row counts
fail=0
LIVE_COUNTS=""   # handed to the drill: a table it restores with 0 rows is genuine only where live has 0 too
for t in steps messages goals triggers; do   # org-home: SQL table names, not paths
  live=$(q_live -tAc "SELECT count(*) FROM $t" 2>/dev/null | tr -d '[:space:]')
  got=$(q_scratch -tAc "SELECT count(*) FROM $t" 2>/dev/null | tr -d '[:space:]')
  LIVE_COUNTS="$LIVE_COUNTS $t=${live:-?}"
  if [ -z "$got" ]; then echo "  ✗ $t: table did NOT restore — the dump is not restorable" >&2; fail=1; continue; fi
  # 0 rows is EMPTY, not truncated, only where the LIVE table is empty too (a new org's goals, seed #61553): a table
  # that exists with 0 rows while live holds rows is still a truncated/corrupt dump
  if [ "$got" -eq 0 ] && [ "${live:-x}" = 0 ]; then echo "  ✓ $t: restored, empty (live has 0 rows too)"; continue; fi
  if [ "$got" -eq 0 ]; then echo "  ✗ $t: restored EMPTY (0 rows) while live has ${live:-?} — truncated/corrupt dump" >&2; fail=1; continue; fi
  if [ "$got" -gt $(( ${live:-0} * 2 + 100 )) ]; then echo "  ✗ $t: restored $got rows but live has $live — implausible" >&2; fail=1; continue; fi
  echo "  ✓ $t: restored $got rows (live $live)"
done
# <<< verify row counts

# ---- trigger-body resolution: the tables restoring is NOT the org restoring --------------
# The dump brings back the `triggers` TABLE, but its python-pointer rows (shape
# `triggers/<agent>/<file>.py::<func>`) have BODIES in gitignored triggers/, which is in no repo
# and rides ONLY the .state.tgz captured beside this dump. Rows-without-bodies = an org that
# boots looking healthy while its whole automated immune layer is silently absent (a false-green
# one level above backup-theater). Resolve every ENABLED python-pointer trigger against the
# BACKUP ARTIFACT — never live disk: the live file is present for the same reason the row is, so
# a live-disk check would pass exactly when it must fail. NULL rows (prompt/schedule triggers
# defined by the `note` IN the row) and the lone SQL-predicate row survive a restore by
# construction, so they are EXEMPT here by not matching the *.py::func shape.
state="${newest%.dump}.state.tgz"
if [ ! -f "$state" ]; then
  echo "  ✗ triggers-bodies: no operational-state artifact (${state##*/}) paired with this dump —" >&2
  echo "    restoring it loses triggers/ + memory/ (produced by an old backup.sh, or state capture failed)" >&2
  fail=1
else
  members=$(tar -tzf "$state" 2>/dev/null | sed 's#^\./##')
  # the distinct file paths the RESTORED db's enabled python triggers point at (from scratch, not live)
  need=$(q_scratch -tAc "SELECT DISTINCT split_part(check_src,'::',1) FROM triggers WHERE enabled AND check_src ~ '\.py::'" 2>/dev/null)   # org-home: SQL, the triggers table
  missing=""
  # HERE-STRING, NOT A PIPE, and this is a correctness fix rather than style.
  # `printf ... | grep -qxF` under `set -o pipefail` is a RACE: grep -q exits the instant
  # it matches, printf takes SIGPIPE mid-write, and pipefail reports the pipeline as FAILED
  # even though grep succeeded — so `|| missing=` fired on timing. Measured 2026-08-14 with
  # the inputs held constant (members=751, need=25 on every run): 3 failures in 5 runs, each
  # naming a DIFFERENT random subset of trigger bodies. It fails SAFE (false RED, never false
  # green) which is why it survived — but a verifier that cries wolf at random is one whose
  # alarms get skimmed, and .last-restore-ok was being stamped only on the lucky runs.
  for p in $need; do
    grep -qxF "$p" <<<"$members" || missing="$missing $p"
  done
  if [ -n "$missing" ]; then
    echo "  ✗ triggers-bodies: the restored triggers table references python bodies ABSENT from the backup:" >&2
    for m in $missing; do echo "      $m  (its row restores, but the org can't load it)" >&2; done
    fail=1
  else
    n_need=$(printf '%s\n' "$need" | grep -c . || true)
    echo "  ✓ triggers-bodies: all $n_need enabled python-trigger bodies present in the backup (NULL/SQL rows exempt — defined in-row)"
  fi
fi

# the plugins' own databases (a WhatsApp store): unpacked from the artifact and opened. Not their sessions: snapshot.py says why
if [ -d plugins ] && [ -f "$state" ]; then   # org-home: relative to the org's HOME (cd above)
  if psaid=$(PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" "$ROOT/venv/bin/python" -m astryx.plugins.snapshot verify "$state" 2>&1); then
    echo "  ✓ plugins: ${psaid:-none installed}"
  else
    echo "  ✗ plugins: $psaid" >&2
    fail=1
  fi
fi

# ---- the DISASTER path: an empty data dir, initdb's placeholder, the restored pgpass (#5497, seed #44479) ----------
# Everything above restores into the LIVE cluster, where the role already holds its real password, so it cannot see the
# seam an empty-data-dir restore has. scripts/restore_drill.sh rehearses that world on a throwaway server (docs/restore.md).
# Its NOT RUN (no docker, no image) fails this run like any other step: an unproven path never earns the OK stamp.
DRILL_CAP=${RESTORE_DRILL_CAP:-1800}
RESTORE_LIVE_COUNTS="$LIVE_COUNTS" timeout "$DRILL_CAP" bash scripts/restore_drill.sh "$newest"; drc=$?
case "$drc" in
  0) ;;
  124) echo "  ✗ restore-drill: TIMED OUT after ${DRILL_CAP}s (the drill's own trap tears it down)" >&2; fail=1 ;;
  3) echo "  ✗ restore-drill: the newest dump has no paired .roles.sql, so its roles are NOT VERIFIED (backup.sh writes one beside every dump)" >&2; fail=1 ;;
  *) fail=1 ;;
esac

# THE STAMP RECORDS THE OUTCOME, NOT MERELY THE TIME — and that distinction is the whole
# defect. Previously a failing run exited HERE, before the write, leaving the PREVIOUS
# SUCCESS's stamp intact; doctor reads only the stamp's mtime, so a verifier that had
# started failing reported "proven-restorable" for up to eight more days. Demonstrated on
# the runtime 2026-08-14: forced a failure, stamp unchanged, doctor said ✓ immediately after.
#
# THE LAW (abstractor-2, msg 6530): A SAFETY GRADE DOES NOT COMPOSE. This check only ever
# failed RED — but its SIDE EFFECT was read as evidence one hop downstream and converted
# into a false GREEN. So the question to ask of any fail-safe check is never "can it lie?"
# but "who reads its side effects, and what do they conclude from the runs that failed?"
# A stamp, a cache, a state row, a green tick — each inherits NONE of the check's safety.
if [ "$fail" -ne 0 ]; then
  echo "FAILED $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$BK/.last-restore-ok"
  chmod 644 "$BK/.last-restore-ok"   # an outcome and a time, no secret: doctor (non-root) must read it, not guess
  echo "restore-verify: FAILED — the newest backup does NOT restore cleanly. Fix the backup BEFORE trusting it." >&2
  exit 1
fi
echo "OK $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$BK/.last-restore-ok"
chmod 644 "$BK/.last-restore-ok"
echo "restore-verify: OK — ${newest##*/} restores into a working DB; stamped backups/.last-restore-ok"
