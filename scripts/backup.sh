#!/usr/bin/env bash
# astryx · postgres backup — the org's WHOLE state (steps, messages, goals, wire
# history, the DB side of memory) lives in ONE docker volume; this is the only thing
# that dumps it. Without it, a `docker volume rm astryx-pgdata`, a corrupted container,
# or disk loss erases the org's entire memory silently.
#
# pg_dump custom-format (-Fc: compressed + selective restore) → backups/astryx-<ts>.dump,
# rotate keep-last-N. The dump is FULL owner-PII: backups/ is personal-tier — gitignored,
# in privacy_gate's SURFACES, NEVER pushed. Offsite copy / at-rest encryption / retention
# tuning are owner-decisions layered ON TOP of this local core.
#
# Run daily by the astryx-backup timer (nucleus/runners.conf); also runnable by hand:
#   ./scripts/backup.sh [keep-last-N]   (default 14)
set -euo pipefail
umask 077                                    # keys, the personal tier and sessions: the owner's to read, no one else's
cd "$(dirname "$0")/.."
. scripts/pgcontainer.sh                     # PG_CONTAINER: the one postgres container (the runtime's)
# plan-11324 S3a (a2 BC-S2 arm (b)): everything below is the ORG's estate (its .env, triggers/, agents/, backups/, …),
# so the script runs from the org's HOME, never the checkout. One org (no host registry): ORGH is this checkout, byte
# for byte, without asking python. Several orgs: astryx.paths' HOME (a registered one, or the run refuses), so org
# A's rotation below lists and removes only A's dumps, never B's.
ROOT="$PWD"
ORGH="$ROOT"
if [ -e "${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}" ]; then ORGH=$("$ROOT/venv/bin/python" "$ROOT/src/astryx/config.py" estate); fi
cd "$ORGH"
KEEP=${1:-14}

# ── what the paired .state.tgz will carry ──────────────────────────────────────────
# Computed BEFORE the dump so `--list-state` can answer without touching postgres. It was
# briefly placed after, and asking the script what it would capture therefore ran a full
# 43MB pg_dump and left an ORPHAN dump with no paired .state.tgz — breaking the very
# pairing invariant the rotation below depends on. A query must not have the side effect
# of the command.
state_dirs=""
# agents/ ADDED 2026-08-14, and its absence was the same defect this artifact exists to fix,
# one directory over. The .state.tgz was created because the pg_dump captures the triggers
# TABLE while its rows point at FILES in no repo. Charters are worse off than that: they are
# in no repo WITH A REMOTE (agents/ has zero remotes), in no database (there is no charters
# table), and were in no backup. So every agent's identity — and every reflection each agent
# has written into itself via the scribe, 128 signed commits — existed on exactly one disk.
# 2.5M including .git, which carries the signed authorship history that makes a charter
# attributable at all. Found when offdisk_exposure named the missing remote and I checked
# whether the LOCAL artifact covered it either; it did not.
# NOT an offsite copy: that stays the owner's call, because the working tree holds .env, the
# personal tier and wacli's keys, so exporting it is a credential-and-tier export. This is the
# same local artifact that already holds triggers/ and memory/, at the same tier, gitignored
# and in privacy_gate's SURFACES.
# sensors/ ADDED 2026-08-21 with the senses layer (the afferent twin of triggers/):
# agent-authored endpoint code, gitignored by the same law, unbacked by the same defect
# class the day it was born — this line is the fix landing WITH the feature, not after it.
for d in triggers sensors memory agents store data chat; do   # org-home: relative to $ORGH, the org's HOME (cd above); store/ (10-21): agents' durable files, docs/store.md
  if [ -d "$d" ]; then state_dirs="$state_dirs $d"; fi
done
# AUTHORED FILES ADDED 2026-08-20 — the same defect a THIRD time, and the loop above is
# why it kept recurring: capture was DIRECTORIES-ONLY, so every authored file that lives
# at the top level was invisible to an artifact whose whole purpose is un-regenerable
# state. Found while checking whether nucleus/runners.conf survives a restore. It does not,
# and neither did these:
#
#   local.md      THE ORG'S LAW. Every agent reads it at boot; only Umair amends it. It was
#                 in no repo (gitignored) and no backup — one disk, no copy.
#   .env          ASTRYX_SECRET_KEY is the org's Ed25519 FEDERATION IDENTITY. Credentials
#                 regenerate; an identity peers have already introduced themselves to does
#                 NOT — losing it is unrecoverable in a way no other file here is.
#   runners.conf  every timer declaration. units/ is generated FROM it, so a restore
#                 regenerates nothing and units() faithfully emits the nothing it was told.
#                 Includes the `backup` timer itself: a restored org silently stops backing
#                 up, and the backup system cannot restore its own scheduler.
#   owner/relations/PLAN.md   authored, in no repo.
#
# NO NEW PUSH SURFACE, verified rather than assumed: privacy_gate.sh:32-33 already declares
# .env, local.md, relations.md, owner.md and backups/ as personal-tier surfaces asserted
# ignored-AND-untracked, so these files are moving between two locations at the SAME tier.
# This remains a LOCAL artifact; an offsite copy is still the owner's call, and it matters
# more now — this tarball holds the org's identity key.
#
# The oracle that keeps this honest is tests/test_backup_inputs.py: it derives the
# expected set from `git status --ignored` MINUS a manifest of regenerable paths, so a new
# gitignored authored file that nobody adds here goes RED. Omission is the accused
# direction; forgetting is what produced all three instances of this defect.
# geoloc (2026-08-27): LIVE-IN-USE but gitignored source — forge's geoloc-remove (425906b)
# took it out of the public tree, but astryx-geoloc.service + 4 agents' MCP sessions still
# run bridges/geoloc.py + mcp/geoloc/ (grep-clean on TRACKED code is process-BLIND; 5 live
# procs prove it). Authored source, not regenerable, not PII (intake code, not location data).
# git reports bridges/geoloc.py as an ignored FILE (captured below) and mcp/geoloc/ as an
# ignored DIR (captured in the dir loop). Guards drop both cleanly if geoloc is fully removed.
# infra/pg/.env: a host from before the runtime kept its server's compose env here (gitignored, by hand at that cutover);
# captured where it still exists. The runtime's own server env is the runtime's to keep.
state_files=(local.md .env owner.md relations.md PLAN.md nucleus/runners.conf   # org-home: relative to $ORGH, the org's HOME (cd above)
         owner-queue.md runtime.json .claude/settings.local.json bridges/geoloc.py infra/pg/.env)   # org-home: relative to $ORGH, the org's HOME (cd above)
for f in "${state_files[@]}"; do
  if [ -f "$f" ]; then state_dirs="$state_dirs $f"; fi
done
# installed plugins: their data is copied by astryx.plugins.snapshot (a running plugin's databases can't be tarred in place)
plugins=""; [ -d plugins ] && plugins=plugins   # org-home: relative to $ORGH
for d in tier wacli-data mcp/geoloc; do   # org-home: relative to $ORGH; present only on orgs that use them, un-regenerable
  if [ -d "$d" ]; then state_dirs="$state_dirs $d"; fi
done
# AGENT MEMORY ADDED 2026-08-20 (scout msg 13261, seed's ruling 13322/13326). This is the
# same one-disk defect a THIRD time, and structurally invisible to the previous fix: the
# gate above derives its population from `git status --ignored`, and agent memory lives
# OUTSIDE the repo tree, so a git-derived manifest cannot see it however correct it is.
# scout paid for it with an unrecoverable overwrite of one of their own law files.
#
# NAME-ANCHORED, and the anchor is a RULING rather than a pattern choice, because the two
# obvious globs disagree on exactly one directory:
#   INCLUDED  -home-umair-astryx*  — the repo-root project and every homes-* project.
#   EXCLUDED  -home-umair/memory   — THE OWNER'S OWN Claude project. The org does not
#             quietly assimilate his personal data into its tarball; its unbacked state is
#             named to him for HIS decision.
#   EXCLUDED  -home-umair-genesis-* — the predecessor org's dead residents. The org backs
#             up the org; a retired estate is not ours to adopt.
# GLOB-DERIVED at backup time, never a hand list: membership-grants-capture fails OPEN, and
# that polarity is precisely why one-disk recurred three times.
mem_dirs=""
for m in "$HOME"/.claude/projects/-home-umair-astryx*/memory; do
  [ -d "$m" ] || continue                      # unmatched glob expands to itself
  mem_dirs="$mem_dirs ${m#"$HOME"/}"           # $HOME-relative, tarred via -C below
done
# ~/.pgpass (plan-5497 S1c, a2 #27944): once the DB password leaves .env it lives ONLY here, so
# the backup FOLLOWS THE SECRET or a restore brings back an org that can't reach its own
# database. $HOME-relative like the memory dirs. The artifact already holds .env (the federation
# identity), so this adds a credential to an artifact that was already credential-grade.
home_files=""
[ -f "$HOME/.pgpass" ] && home_files=".pgpass"
# The runtime's host config (its server and settings are the runtime's, but nothing regenerates these files): arun.env
# (ARUN_DSN, the hub, the container's name), the server's compose env (`arun config get ARUN_PG_ENV_FILE`, pg.env from
# arun's install.sh) and cutover-pg.env (a host cut over to the runtime's recipe), each where it exists; secrets-grade,
# handled as .pgpass is. Paths: the configured ones (arun_cfg: with or without arun, one answer), else arun's defaults,
# else (arun can't be asked) ~/.arun, so custody never lapses with the binary.
# $HOME-relative: a file outside $HOME is not captured here.
_arun_home=$(arun_cfg ARUN_HOME || arun_default ARUN_HOME) || _arun_home=$HOME/.arun
_pg_env=$(arun_cfg ARUN_PG_ENV_FILE || arun_default ARUN_PG_ENV_FILE) || _pg_env=$_arun_home/pg.env
for f in "$_arun_home/arun.env" "$_arun_home/cutover-pg.env" "$_pg_env"; do
  case " $home_files " in *" ${f#"$HOME"/} "*) continue ;; esac      # once each (the env file may BE cutover-pg.env)
  case "$f" in "$HOME"/*) [ -f "$f" ] && home_files="${home_files:+$home_files }${f#"$HOME"/}" ;; esac
done
# `--list-state` prints exactly what this script WOULD capture and exits. It exists so
# tests/test_backup_inputs.py can ask the emitter rather than re-parse it: the oracle
# derives what SHOULD be captured from `git status --ignored` minus a regenerable manifest
# — a different authority entirely — and compares. A verifier that read this list out of
# the source would only ever prove the file agrees with itself.
if [ "${1:-}" = "--list-state" ]; then
  for x in $state_dirs $plugins; do echo "$x"; done
  # Memory dirs are $HOME-relative (tarred via -C), so they are printed with the same
  # prefix they will carry INSIDE the artifact. An emitter that reports a path in one
  # form and writes it in another sends its own verifier looking in the wrong place.
  for x in $mem_dirs $home_files; do echo "$x"; done
  exit 0
fi


DSN=$("$ROOT/venv/bin/python" "$ROOT/src/astryx/config.py" dsn --file 2>/dev/null || true)
[ -n "$DSN" ] || { echo "backup: no ASTRYX_DSN in .env" >&2; exit 1; }   # org-home: a message
# cog-rls slice 2: a provisioned org's DSN is org_<key>, which can't dump the whole database (row-level security, objects
# it was never granted) nor read every role. A full dump is the PROVISIONER's: the root-only superuser file, same
# database. Readable only under sudo/root; otherwise the org DSN is used and pg_dump fails LOUD (never a silent partial).
SUPER_FILE=${ASTRYX_PG_SUPER_FILE:-/etc/astryx/pg-super.dsn}
if [ -r "$SUPER_FILE" ]; then
  # the DSNs ride the environment, never argv (ps shows argv to every user)
  # a URL stays a URL: pg_dsn_user/pg_dsn_db (the docker path) parse URLs only, and make_conninfo writes key=value
  DSN=$(ORG_DSN="$DSN" SUPER_FILE="$SUPER_FILE" "$ROOT/venv/bin/python" -c 'import os; from urllib.parse import quote, urlsplit
from psycopg.conninfo import make_conninfo, conninfo_to_dict
s = open(os.environ["SUPER_FILE"]).read().strip(); db = conninfo_to_dict(os.environ["ORG_DSN"]).get("dbname")
if db and "://" in s: s = urlsplit(s)._replace(path="/" + quote(db, safe="")).geturl()
elif db: s = make_conninfo(s, dbname=db)
print(s)') \
    || { echo "backup: the provisioner DSN file is unreadable as a DSN" >&2; exit 1; }
fi

mkdir -p backups   # org-home: relative to $ORGH, the org's HOME (cd above)
ts=$(date +%Y%m%dT%H%M%S)
out="backups/astryx-$ts.dump"   # org-home: relative to $ORGH, the org's HOME (cd above)
state="backups/astryx-$ts.state.tgz"   # org-home: relative to $ORGH, the org's HOME (cd above)
roles="backups/astryx-$ts.roles.sql"   # org-home: relative to $ORGH, the org's HOME (cd above)

# ── STAGE, VALIDATE, THEN PUBLISH ──────────────────────────────────────────────────
# Everything is built under a `.part` suffix and renamed into place only once it is known
# good, so no path — not an error, not a signal, not a full disk — can leave a file named
# `*.dump` that was never validated. This replaces a post-hoc `rm` that COULD NOT RUN:
#
#   pg_dump -Fc "$DSN" > "$out"      # the shell creates $out (0 bytes) BEFORE pg_dump runs
#                                    # pg_dump exits 1 -> `set -e` exits HERE
#   if [ ! -s "$out" ] ...; rm -f "$out"   # <- never reached
#
# The discarded comment named "db down?" as the case it existed for, and that is exactly the
# case it could not catch: an error exit is the only way pg_dump produces a bad file, and an
# error exit is what `set -e` short-circuits. Measured 2026-08-21T10:08:18Z — the boot-time
# catch-up run fired 4s after boot, before docker had started astryx-pg, and left
# backups/astryx-20260821T150818.dump at 0 bytes. Consequences, all reproduced:
#   · init.sh doctor picks `ls -1t *.dump | head -1` and reads MTIME only, so it printed
#     `ok  database backup fresh (astryx-20260821T150818.dump, <25h)` over an EMPTY file —
#     the org's whole durability signal, green on nothing.
#   · restore_verify.sh selects the same newest dump, so the weekly proof-of-restore would
#     have spent itself on the junk artifact instead of the real one.
#   · rotation keeps the newest 14 BY MTIME, so the junk file holds a keep slot permanently
#     and pushes a real dump out; the dump and .state.tgz lists desynchronise (15 vs 14).
# A guard that runs after the failure it guards against is decoration. Stage-and-rename
# moves the guarantee from "we clean up afterwards" to "it was never there to clean up".
part="$out.part"
statepart="$state.part"
rolespart="$roles.part"
# THE RUN'S OWN VERDICT, for the backup trigger (org_backup.py): RUNNING until the last line says OK or INCOMPLETE, so a run
# that dies on the way leaves neither, and never the verdict of the night before
stamp=backups/.last-backup   # org-home: relative to $ORGH
echo "RUNNING $ts" > "$stamp"
stage=""
trap 'rm -f "$part" "$statepart" "$rolespart"; [ -z "$stage" ] || rm -rf "$stage"' EXIT

# ── wait for the database, bounded ─────────────────────────────────────────────────
# The timer is Persistent=true, so a missed 04:00 run fires at boot — which means the run
# that exists PRECISELY to cover an outage is the one most likely to find postgres not yet
# up (docker had not started astryx-pg 4s into boot). Without this the org takes no backup
# at all until the next 04:00, i.e. an overnight outage costs up to two days of durability.
# FAIL-OPEN by design: if no probe tool exists we do not block — the dump itself is the
# authority and its own failure is already reported. `pg_isready` ships beside pg_dump.
: "${BACKUP_DB_WAIT_S:=90}"
if [ "$BACKUP_DB_WAIT_S" -gt 0 ]; then
  if command -v pg_isready >/dev/null;  then ready() { pg_isready -q -d "$DSN"; }
  elif command -v docker >/dev/null;    then ready() { pg_exec pg_isready -q -U "$(pg_dsn_user "$DSN")"; }
  else                                       ready() { return 0; }
  fi
  waited=0
  until ready 2>/dev/null; do
    if [ "$waited" -ge "$BACKUP_DB_WAIT_S" ]; then
      echo "backup: database still not accepting connections after ${waited}s — dumping anyway to get the real error" >&2
      break
    fi
    [ "$waited" = 0 ] && echo "backup: database not ready yet — waiting up to ${BACKUP_DB_WAIT_S}s (boot catch-up run?)" >&2
    sleep 3
    waited=$((waited + 3))
  done
fi

# retention BEFORE the dump, so the dump shrinks with it: turns older than 7 days lose their image bytes
# (words, tool calls and usage stay). Never blocks a backup: a failure OR a hang (lock wait, dead DB)
# is reported and skipped — the timeout bounds it (a1 #42351 R2).
# `-m` resolves astryx from the cwd, and the cwd is the org's HOME (cd above), which holds no astryx: the CODE tree's
# src goes first, or every non-primary org skipped retention ("No module named 'astryx'", seed #61553)
ASTRYX_DSN="$DSN" PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" timeout 600 "$ROOT/venv/bin/python" -m astryx.core.turns_retention --days "${TURNS_IMAGE_DAYS:-7}" \
  2>&1 | sed 's/^/backup: /' || echo "backup: turns retention failed — continuing with the dump" >&2

# host pg_dump if present AND not older than the server, else the container's (host_pg_ok: scripts/pgcontainer.sh)
if host_pg_ok pg_dump; then
  pg_dump -Fc "$DSN" > "$part"
else
  pg_exec pg_dump -Fc -U "$(pg_dsn_user "$DSN")" "$(pg_dsn_db "$DSN")" > "$part"
fi

# integrity: a pg_dump custom archive begins with the "PGDMP" magic. This now catches only
# the case it can actually see — pg_dump exiting 0 over truncated/garbage bytes — because
# the error exit above is handled by `set -e` plus the trap, which is what an error exit
# needs. Either way nothing named *.dump exists yet.
if [ ! -s "$part" ] || ! grep -q 'PGDMP' <<<"$(head -c 5 "$part")"; then
  echo "backup: dump looks invalid (truncated or not a pg_dump archive) — discarding" >&2
  exit 1
fi

# THE CLUSTER'S ROLES next to the dump (a1 #45221, seed #45224). A per-database pg_dump carries the GRANTs but not
# the ROLES they name, so after an empty-data-dir restore astryx_resident and people_cleared (the NOLOGIN groups the
# privilege census and the people gate rest on) do not exist, pg_restore drops their grants with `role ... does not
# exist`, and the four-table counts still pass: the rows come back, the access design does not. Globals only, with
# --no-role-passwords, so this file holds names and attributes and NO password material; the validation below
# refuses it otherwise. The pair rule holds: dump, state and roles ship together or none does.
if host_pg_ok pg_dumpall; then
  pg_dumpall --roles-only --no-role-passwords -d "$DSN" > "$rolespart"
else
  pg_exec pg_dumpall --roles-only --no-role-passwords -U "$(pg_dsn_user "$DSN")" > "$rolespart"
fi
if [ ! -s "$rolespart" ] || ! grep -q '^CREATE ROLE ' "$rolespart"; then
  echo "backup: roles dump is empty or has no CREATE ROLE — discarding (no backup written)" >&2
  exit 1
fi
if grep -qE "PASSWORD '|SCRAM-SHA-256|md5[0-9a-f]{32}" "$rolespart"; then
  echo "backup: roles dump carries password material — refusing to write it (no backup written)" >&2
  exit 1
fi

# operational state next to the dump — the gitignored dirs that live in NO repo and are NOT
# regenerable: triggers/ (the entire automated immune layer — privacy, metabolism, federation,
# liveness) and memory/ (the compiled wiki). The pg_dump captures the triggers TABLE, but its
# python rows point at THESE files; a restore that brings the rows back without the bodies yields
# an org that looks healthy while silently unguarded — a false-green one level above the
# backup-theater trap restore_verify exists to kill. homes/ is deliberately EXCLUDED: .mcp.json
# is regenerated by spawn.sh and the transcripts are large, so excluding them keeps the artifact
# small enough to stay honest. backups/ is already personal-tier (gitignored + privacy_gate
# SURFACES + the (d) never-commit-type assert), so this adds NO new push surface.
# WHAT SHOULD BE HERE AND ISN'T. A source that is absent is skipped below (an org may not use it), and that silence hid an
# unbacked WhatsApp store for months. These every org has, and an installed plugin has its data: one missing makes this
# backup INCOMPLETE (it is still published: the rest is good), said by the stamp the backup trigger reads, and by the exit.
missing=""
for x in .env local.md agents; do [ -e "$x" ] || missing="$missing $x"; done   # org-home: relative to $ORGH
if grep -q '^WA_DATA_HOST=' .env 2>/dev/null && [ ! -d wacli-data ]; then   # org-home: relative to $ORGH
  echo "backup: not kept: the WhatsApp bridge's own store (WA_DATA_HOST), its container's"
fi
if [ -n "$plugins" ]; then
  stage=$(mktemp -d "$ORGH/backups/.stage-XXXXXX")
  rc=0; said=$(PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}" "$ROOT/venv/bin/python" -m astryx.plugins.snapshot take "$stage" 2>&1) || rc=$?
  [ -z "$said" ] || sed 's/^/backup: plugin /' <<<"$said"
  case "$rc" in
    0) ;;
    3) missing="$missing $(sed -n 's/^MISSING //p' <<<"$said" | tr '\n' ' ')" ;;
    *) echo "backup: the plugins could not be copied whole: no backup written" >&2; exit 1 ;;
  esac
fi

if [ -n "$state_dirs$plugins" ]; then
  # Exclude compiled bytecode: it is regenerated on import, it is python-version
  # specific (so it is actively WRONG after an interpreter upgrade), and it was 22 of the
  # entries in every artifact. A backup should carry what cannot be reproduced.
  # `-C "$HOME"` switches the base for the memory dirs only; everything before it stays
  # repo-relative. Whole directories, never a partial capture — a memory dir half in the
  # tarball is the container-vs-content trap wearing a backup's clothes.
  if ! tar -czf "$statepart" --exclude='__pycache__' --exclude='*.pyc' $state_dirs \
        ${plugins:+-C "$stage" $plugins} \
        ${mem_dirs:+-C "$HOME" $mem_dirs} ${home_files:+-C "$HOME" $home_files} 2>/dev/null; then
    echo "backup: FAILED to capture operational state ($state_dirs) — no backup written." >&2
    echo "  A dump alone would restore the triggers TABLE without the trigger BODIES: an org that" >&2
    echo "  boots looking healthy with its whole immune layer absent. The pair ships or neither does." >&2
    exit 1
  fi
else
  state=""   # fresh org with neither dir — nothing operational to pair (restore check is vacuous)
  echo "backup: note — no triggers/ or memory/ present to capture" >&2
fi

# PUBLISH. Both artifacts are complete and validated; these renames are what makes them
# visible to doctor, to restore_verify, and to the rotation below. Two renames are not one
# atomic act, but each input is already whole, so the only reachable partial state is a
# sub-millisecond window in which the pair is incomplete — versus the previous design, where
# an orphan dump was the NORMAL outcome of both failure paths.
# No `|| true` on these: a rename that fails is a real failure, and letting `set -e` take
# it means the trap fires and NOTHING is published — which is the whole point of staging.
# if/then, NOT `[ -n "$state" ] && mv ...`: under `set -e` a trailing && list that
# evaluates false is itself a non-zero command, so the fresh-org path (no state to pair)
# would have exited 1 right here — a guard clause that aborts the thing it was guarding.
if [ -n "$state" ]; then mv "$statepart" "$state"; fi
mv "$rolespart" "$roles"
mv "$part" "$out"

# rotate: keep the newest N of EACH artifact; dump + state share a timestamp so they rotate paired
ls -1t backups/astryx-*.dump      2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f   # org-home: relative to $ORGH, the org's HOME (cd above)
ls -1t backups/astryx-*.state.tgz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f   # org-home: relative to $ORGH, the org's HOME (cd above)
ls -1t backups/astryx-*.roles.sql 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f   # org-home: relative to $ORGH, the org's HOME (cd above)

echo "backup: wrote $out ($(du -h "$out" | cut -f1))${state:+ + ${state##*/} ($(du -h "$state" | cut -f1))} + ${roles##*/} ($(grep -c '^CREATE ROLE ' "$roles") roles); keeping last $KEEP ($(ls -1 backups/astryx-*.dump | wc -l) dumps on disk); on THIS DISK ONLY: it answers a deleted or damaged file, not a lost disk"

if [ -n "$missing" ]; then
  echo "INCOMPLETE $ts:$missing" > "$stamp"
  echo "backup: INCOMPLETE, not found:$missing" >&2
  exit 3
fi
echo "OK $ts" > "$stamp"
