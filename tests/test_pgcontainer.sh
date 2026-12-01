#!/usr/bin/env bash
# test_pgcontainer — scripts/pgcontainer.sh, the ONE name of the postgres container. The runtime owns the server, so the
# name is the runtime's (ARUN_PG_CONTAINER in the environment, else in ${ARUN_HOME}/arun.env); a host whose runtime records
# none names it with PG_CONTAINER in the org's .env; else arun-pg. PG_CONTAINER in the environment (a caller's scratch
# server) beats them all. Each arm resolves in a scratch directory with a scratch ARUN_HOME: no docker, no database,
# nothing real is read. The python side (astryx.pg.pgcontainer.resolve) is asked the same question and must give the same
# answer (one rule, never a copy).
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FAIL=0
# resolve <dir> [VAR=value …]: the name the helper gives, sourced from <dir> (the org's checkout) in a clean environment
resolve() { local d=$1; shift
  (cd "$d" && env -i PATH="$PATH" HOME="$T/home" ARUN_HOME="$T/arun" "$@" bash -c '. "$0" && printf %s "$PG_CONTAINER"' "$REPO/scripts/pgcontainer.sh"); }
arm() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; else echo "  FAIL  $1  [got '$2', want '$3']"; FAIL=1; fi; }
mkdir -p "$T/org" "$T/home" "$T/arun"

arm "nothing names one: the runtime's default, arun-pg" "$(resolve "$T/org")" arun-pg
printf '# arun config\nARUN_DSN=postgres://arun@127.0.0.1:5432/arun\nARUN_PG_CONTAINER=rt-pg\n' > "$T/arun/arun.env"
arm "the runtime names its container in its arun.env: that name" "$(resolve "$T/org")" rt-pg
arm "ARUN_PG_CONTAINER in the environment wins over arun.env (arun's own rule: the environment wins)" \
  "$(resolve "$T/org" ARUN_PG_CONTAINER=env-rt-pg)" env-rt-pg
printf 'ASTRYX_DSN=postgres://x@127.0.0.1:5432/x\nPG_CONTAINER=genesis-pg\n' > "$T/org/.env"
arm "the runtime's name wins over the org's .env PG_CONTAINER (one server, the runtime's)" "$(resolve "$T/org")" rt-pg
arm "PG_CONTAINER in the environment overrides the runtime's (restore_drill's scratch server)" \
  "$(resolve "$T/org" PG_CONTAINER=drill-pg ARUN_PG_CONTAINER=env-rt-pg)" drill-pg
mv "$T/arun/arun.env" "$T/arun/arun.env.held"
arm "the runtime records no name: the org's .env PG_CONTAINER (a host whose server predates the runtime)" \
  "$(resolve "$T/org")" genesis-pg
printf 'PG_CONTAINER=a\nPG_CONTAINER=b\n' > "$T/org/.env"
arm "the .env's LAST PG_CONTAINER line counts (as a sourced .env would)" "$(resolve "$T/org")" b
printf 'ASTRYX_PG_CONTAINER=old\n' > "$T/org/.env"
arm "another key that merely ends in PG_CONTAINER is not the override" "$(resolve "$T/org")" arun-pg
printf 'XARUN_PG_CONTAINER=old\n' > "$T/arun/arun.env"
arm "…nor one that merely ends in ARUN_PG_CONTAINER in arun.env" "$(resolve "$T/org")" arun-pg
rm -f "$T/arun/arun.env" "$T/arun/arun.env.held" "$T/org/.env"
arm "HOME unset and no ARUN_HOME (cron, sudo -i): still a name, never an error" \
  "$(cd "$T/org" && env -i PATH="$PATH" bash -uc '. "$0" && printf %s "$PG_CONTAINER"' "$REPO/scripts/pgcontainer.sh" 2>/dev/null)" arun-pg

# the python resolver asks the same file: same answer on the same estate
printf 'PG_CONTAINER=genesis-pg\n' > "$T/org/.env"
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
