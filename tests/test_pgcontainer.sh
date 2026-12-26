#!/usr/bin/env bash
# test_pgcontainer — scripts/pgcontainer.sh, the ONE name of the postgres container. The runtime owns the server, so the
# name is the runtime's, ASKED of it (`arun config get ARUN_PG_CONTAINER`). A backup never depends on the runtime it
# backs up: an arun that is absent or can't answer falls through to the files (ARUN_PG_CONTAINER in the environment, else
# arun.env; then the org's .env PG_CONTAINER; then arun-pg), and sourcing never fails a `set -e` caller. PG_CONTAINER in
# the environment (a caller's scratch server) beats them all. Each arm resolves in a scratch directory with a scratch
# ARUN_HOME and tests/fake_arun.sh as the runtime (ARUN_BIN): no docker, no database, nothing real is read. With
# ARUN_TEST_BIN naming a real arun (1.7.1+), the contract the fake stands in for is checked against it too. The python
# side (astryx.pg.pgcontainer.resolve) asks the same file (one rule).
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FAIL=0
FAKE="$REPO/tests/fake_arun.sh"
# resolve <dir> [VAR=value …]: the name the helper gives, sourced from <dir> (the org's checkout) in a clean environment
resolve() { local d=$1; shift
  (cd "$d" && env -i PATH="$PATH" HOME="$T/home" ARUN_HOME="$T/arun" ARUN_BIN="$FAKE" "$@" \
    bash -c '. "$0" && printf %s "$PG_CONTAINER"' "$REPO/scripts/pgcontainer.sh"); }
arm() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; else echo "  FAIL  $1  [got '$2', want '$3']"; FAIL=1; fi; }
mkdir -p "$T/org" "$T/home" "$T/arun"

arm "nothing configured anywhere: the runtime's own default, as the runtime answers it (not a copy of it)" \
  "$(resolve "$T/org" FAKE_ARUN_PG_DEFAULT=rt-default-pg)" rt-default-pg
printf '# arun config\nARUN_DSN=postgres://arun@127.0.0.1:5432/arun\nARUN_PG_CONTAINER=rt-pg\n' > "$T/arun/arun.env"
arm "the runtime names its container (arun.env): that name" "$(resolve "$T/org")" rt-pg
printf 'ASTRYX_DSN=postgres://x@127.0.0.1:5432/x\nPG_CONTAINER=genesis-pg\n' > "$T/org/.env"
arm "the runtime's answer wins over the org's .env PG_CONTAINER (one server, the runtime's)" "$(resolve "$T/org")" rt-pg
arm "PG_CONTAINER in the environment overrides the runtime's (restore_drill's scratch server)" \
  "$(resolve "$T/org" PG_CONTAINER=drill-pg)" drill-pg
arm "arun absent: arun.env's name, read from the file (a backup never needs the runtime)" "$(resolve "$T/org" ARUN_BIN="$T/none")" rt-pg
arm "arun older than \`arun config\` (it can't answer): arun.env's name" "$(resolve "$T/org" FAKE_ARUN_NO_CONFIG=1)" rt-pg
arm "arun absent: ARUN_PG_CONTAINER in the environment beats arun.env (arun's own rule)" \
  "$(resolve "$T/org" ARUN_BIN="$T/none" ARUN_PG_CONTAINER=env-rt-pg)" env-rt-pg
printf 'XARUN_PG_CONTAINER=old\n' > "$T/arun/arun.env"
arm "arun absent, arun.env names none (a key merely ending in it doesn't count): the org's .env PG_CONTAINER" \
  "$(resolve "$T/org" ARUN_BIN="$T/none")" genesis-pg
printf 'PG_CONTAINER=a\nPG_CONTAINER=b\n' > "$T/org/.env"
arm "the .env's LAST PG_CONTAINER line counts (as a sourced .env would)" "$(resolve "$T/org" ARUN_BIN="$T/none")" b
printf 'ASTRYX_PG_CONTAINER=old\n' > "$T/org/.env"
arm "nothing names one and arun can't be asked: arun-pg (another key ending in PG_CONTAINER is not the override)" \
  "$(resolve "$T/org" ARUN_BIN="$T/none")" arun-pg
rm -f "$T/arun/arun.env" "$T/org/.env"
arm "under set -e with no arun anywhere (cron, sudo -i, HOME unset): sourcing never fails the caller" \
  "$(cd "$T/org" && env -i PATH=/usr/bin:/bin ARUN_BIN="$T/none" bash -euc '. "$0"; printf %s "$PG_CONTAINER"' "$REPO/scripts/pgcontainer.sh" 2>/dev/null; echo " rc=$?")" "arun-pg rc=0"

# (a) arun answers, its arun.env names only the DSN, the org's .env names a container: the org's .env (arun's DEFAULT
# never beats an org's own setting; the reviewer measured arun-pg here with arun on PATH)
mkdir -p "$T/a/arun" "$T/a/org"; printf 'ARUN_DSN=postgres://arun@127.0.0.1:5432/arun\n' > "$T/a/arun/arun.env"
printf 'PG_CONTAINER=org-pg\n' > "$T/a/org/.env"
arm "(a) arun present, arun.env DSN-only, org .env names org-pg → org-pg" "$(resolve "$T/a/org" ARUN_HOME="$T/a/arun")" org-pg

# (b) AGREEMENT: the same fixture, resolved with arun answering (the fake, the real one when ARUN_TEST_BIN names it), with
# arun absent, and with an arun too old to answer, gives ONE answer: the container, the image (arun_cfg ARUN_PG_IMAGE)
# and the hub (arun_cfg ARUN_HUB, the input of ARUN_HUB_URL)
ask() { local d=$1; shift   # ask <fixture dir> [VAR=value …] → "container|image|hub"
  (cd "$d/org" && env -i PATH=/usr/bin:/bin HOME="$T/home" ARUN_HOME="$d/arun" "$@" bash -c '. "$0"
    printf "%s|%s|%s" "$PG_CONTAINER" "$(arun_cfg ARUN_PG_IMAGE || true)" "$(arun_cfg ARUN_HUB || true)"' "$REPO/scripts/pgcontainer.sh"); }
fx() { mkdir -p "$T/fx$1/arun" "$T/fx$1/org"; printf '%b' "$2" > "$T/fx$1/arun/arun.env"; printf '%b' "$3" > "$T/fx$1/org/.env"; }
fx 1 '' ''
fx 2 'ARUN_DSN=postgres://arun@127.0.0.1:5432/arun\n' 'PG_CONTAINER=org-pg\n'
fx 3 'ARUN_PG_CONTAINER=rt-pg\nARUN_PG_IMAGE=img:1\nARUN_HUB=127.0.0.1:9999\n' 'PG_CONTAINER=org-pg\n'
fx 4 'ARUN_PG_CONTAINER=rt-pg\n' ''
bins=("ARUN_BIN=$FAKE" "ARUN_BIN=$T/none" "ARUN_BIN=$FAKE FAKE_ARUN_NO_CONFIG=1")
[ -n "${ARUN_TEST_BIN:-}" ] && [ -x "$ARUN_TEST_BIN" ] && bins+=("ARUN_BIN=$ARUN_TEST_BIN")
for n in 1 2 3 4; do for extra in "" "ARUN_PG_IMAGE=env-img:2"; do
  first=""; same=1; seen=""
  for b in "${bins[@]}"; do
    # shellcheck disable=SC2086
    got=$(ask "$T/fx$n" $b $extra); seen="$seen [${b##*/}: $got]"
    [ -z "$first" ] && first=$got; [ "$got" = "$first" ] || same=0
  done
  arm "(b) agreement, fixture $n${extra:+ + $extra}: one answer with arun answering, absent, too old${ARUN_TEST_BIN:+, real}" \
    "$same" 1
  [ "$same" = 1 ] || echo "        $seen"
done; done
arm "(b) …fixture 1 (nothing configured): arun-pg, no image, no hub (never arun's default hub)" "$(ask "$T/fx1" ARUN_BIN="$FAKE")" "arun-pg||"
arm "(b) …fixture 2: the org's container" "$(ask "$T/fx2" ARUN_BIN="$FAKE")" "org-pg||"
arm "(b) …fixture 3: the runtime's configured container, image and hub" "$(ask "$T/fx3" ARUN_BIN="$FAKE")" "rt-pg|img:1|127.0.0.1:9999"

# the contract the fake stands in for, against a real arun when one is named (1.7.1+: `arun config get`)
if [ -n "${ARUN_TEST_BIN:-}" ] && [ -x "$ARUN_TEST_BIN" ]; then
  mkdir -p "$T/real"
  arm "real arun: an unconfigured ARUN_PG_CONTAINER answers the runtime's default (the fake's matches)" \
    "$(resolve "$T/org" ARUN_BIN="$ARUN_TEST_BIN" ARUN_HOME="$T/real")" "$(env -i ARUN_HOME="$T/real" "$FAKE" config get ARUN_PG_CONTAINER)"
  printf 'ARUN_PG_CONTAINER=real-pg\n' > "$T/real/arun.env"
  arm "real arun: arun.env's ARUN_PG_CONTAINER is its answer" "$(resolve "$T/org" ARUN_BIN="$ARUN_TEST_BIN" ARUN_HOME="$T/real")" real-pg
  r=$(env -i ARUN_HOME="$T/real" "$ARUN_TEST_BIN" config get ARUN_DSN 2>/dev/null; echo "rc=$?")
  arm "real arun: a key with no default (ARUN_DSN) prints nothing, exit 1 (the fake's contract)" "$r" "rc=1"
  for k in ARUN_HOME ARUN_HUB ARUN_HUB_URL ARUN_PG_IMAGE ARUN_PG_ENV_FILE; do
    arm "real arun: $k's default equals the fake's" "$(env -i ARUN_HOME="$T/real" "$ARUN_TEST_BIN" config get $k)" \
      "$(env -i ARUN_HOME="$T/real" "$FAKE" config get $k)"
  done
else echo "  SKIP  real arun contract (ARUN_TEST_BIN unset)"; fi

# the python resolver asks the same file: same answer on the same estate
printf 'PG_CONTAINER=genesis-pg\n' > "$T/org/.env"
export ARUN_BIN="$T/none"   # org-home: a label. arun absent for the python arm: the .env's name
PY="$REPO/venv/bin/python"; [ -x "$PY" ] || PY=python3
got=$(cd "$REPO" && env -u PG_CONTAINER -u ARUN_PG_CONTAINER ARUN_HOME="$T/arun" PYTHONPATH="$REPO/src:$REPO" "$PY" -c \
  'import sys; from astryx.pg.pgcontainer import resolve; print(resolve(sys.argv[1]))' "$T/org" 2>&1)
arm "astryx.pg.pgcontainer.resolve gives the shell file's answer (one rule)" "$got" genesis-pg

# every user of the name reads it from the one source, never a literal of its own
for f in init.sh scripts/backup.sh scripts/restore_verify.sh scripts/restore_drill.sh; do
  if command grep -q '^\. scripts/pgcontainer\.sh' "$REPO/$f"; then echo "  PASS  $f sources scripts/pgcontainer.sh"
  else echo "  FAIL  $f does not source scripts/pgcontainer.sh"; FAIL=1; fi
done
lit=$(cd "$REPO" && git grep -nE 'docker (exec|inspect|start|restart|logs)[^|]*(genesis-pg|arun-pg)' -- '*.sh' '*.py' ':!tests/*' 2>/dev/null)
arm "no script names a postgres container literally in a docker call (outside tests)" "$lit" ""

[ "$FAIL" = 0 ] && echo "ALL PASS" || echo "FAIL"
exit "$FAIL"
