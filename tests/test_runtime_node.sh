#!/usr/bin/env bash
# test_runtime_node — init.sh's runtime and aruninit nodes (their blocks between `# >>> <name>` / `# <<< <name>`), run
# alone in a scratch world with tests/fake_arun.sh as the runtime (ARUN_BIN): a local git repo stands in for arun's
# source at the pinned tag, its install.sh recording the ARUN_DSN it was given and, given none, running `docker compose`
# as arun's real installer would; a fake docker logs every call. Nothing real is read or run: no init.sh, no database.
#   R1 a host whose arun.env names ARUN_DSN: install.sh runs with that ARUN_DSN, docker compose is never called
#   R1b …the same with an arun older than `arun config` (it can't answer): the DSN is read from arun.env all the same
#   R2 control (the discriminator): no ARUN_DSN anywhere → install.sh gets none and its compose branch runs
#   R3 backup custody: backup.sh --list-state names the runtime's host config (arun.env, cutover-pg.env, pg.env) where
#      each exists, $HOME-relative like .pgpass; and with NO arun reachable it still exits 0 with the state list (a
#      backup never depends on the runtime it backs up)
#   R4 aruninit: on arun's DEFAULT hub, `arun init --hub` gets astryx's declared hub (core/arun.py HUB_DEFAULT's host:port,
#      never arun's default, which is astryx's growbot port); a hub the runtime has configured is kept; the org's homes
#      join the roots already there
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FAIL=0
FAKE="$REPO/tests/fake_arun.sh"
arm() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; else echo "  FAIL  $1  [got '$2', want '$3']"; FAIL=1; fi; }
block() { sed -n "/^# >>> $1\$/,/^# <<< $1\$/p" "$REPO/init.sh"; }
rt=$(block runtime); ai=$(block aruninit)
[ -n "$rt" ] && [ -n "$ai" ] || { echo "  FAIL  init.sh carries no runtime/aruninit block between its markers"; exit 1; }
ver=$(printf '%s\n' "$rt" | sed -n 's/^ARUN_VERSION=//p')

# arun's source at the pinned tag: an install.sh that records what it was given
mkdir -p "$T/arunsrc" "$T/bin"
cat > "$T/arunsrc/install.sh" <<'EOF'
#!/usr/bin/env bash
echo "${ARUN_DSN:-}" > "$RT_LOG/install.dsn"
[ -n "${ARUN_DSN:-}" ] || docker compose up -d
EOF
git -C "$T/arunsrc" init -q && git -C "$T/arunsrc" add install.sh \
  && git -C "$T/arunsrc" -c user.name=t -c user.email=t@t commit -qm src && git -C "$T/arunsrc" tag "$ver" \
  || { echo "  FAIL  could not build the stand-in source repo"; exit 1; }
printf '#!/bin/sh\necho "$*" >> "$RT_LOG/docker.calls"\n' > "$T/bin/docker"
chmod +x "$T/bin/docker"

# run <case> [VAR=value …]: the runtime node's act in a clean environment, ARUN_HOME=$T/<case>/arun
run() { local c=$T/$1; shift; mkdir -p "$c/arun" "$c/log"
  (cd "$REPO" && env -i PATH="$T/bin:/usr/bin:/bin" HOME="$c/home" ARUN_HOME="$c/arun" ARUN_BIN="$FAKE" \
    ARUN_REPO="$T/arunsrc" RT_LOG="$c/log" "$@" \
    bash -c '. scripts/pgcontainer.sh; say() { :; }; eval "$1"; _act_runtime' runtime "$rt" >"$c/out" 2>&1); }

for c in r1 r1b; do mkdir -p "$T/$c/arun"
  printf 'ARUN_HUB=127.0.0.1:8471\nARUN_DSN=postgresql://rt@127.0.0.1:5432/arun\n' > "$T/$c/arun/arun.env"; done
run r1
arm "R1: arun.env names ARUN_DSN → install.sh runs with it" "$(cat "$T/r1/log/install.dsn" 2>/dev/null)" \
  "postgresql://rt@127.0.0.1:5432/arun"
arm "R1: …and docker compose is never called" "$(cat "$T/r1/log/docker.calls" 2>/dev/null)" ""
run r1b FAKE_ARUN_NO_CONFIG=1
arm "R1b: an arun that can't answer \`config\`: the DSN still reaches install.sh (read from arun.env)" \
  "$(cat "$T/r1b/log/install.dsn" 2>/dev/null) $(cat "$T/r1b/log/docker.calls" 2>/dev/null)" \
  "postgresql://rt@127.0.0.1:5432/arun "

run r2
arm "R2 control: no ARUN_DSN → install.sh is called with none" "$( [ -f "$T/r2/log/install.dsn" ] && cat "$T/r2/log/install.dsn")" ""
arm "R2 control: …and its compose branch runs (the arm above can see a compose call)" \
  "$(grep -c '^compose ' "$T/r2/log/docker.calls" 2>/dev/null)" 1

# R3: backup custody of the runtime's host config, asked of the emitter (--list-state), never re-parsed
H="$T/h"; mkdir -p "$H/.arun"; : > "$H/.arun/arun.env"; : > "$H/.arun/cutover-pg.env"
list() { (cd "$REPO" && env -u ASTRYX_HOME -u ARUN_HOME -u ARUN_PG_CONTAINER -u PG_CONTAINER HOME="$H" \
  ASTRYX_COG_REGISTRY="$T/absent/cog.json" "$@" bash scripts/backup.sh --list-state 2>/dev/null); }
got=$(list ARUN_BIN="$FAKE" | grep '^\.arun/' | tr '\n' ' ')
arm "R3: backup captures arun.env and cutover-pg.env where they exist (pg.env absent: not named)" "$got" \
  ".arun/arun.env .arun/cutover-pg.env "
: > "$H/.arun/pg.env"
arm "R3: …and pg.env once it exists" "$(list ARUN_BIN="$FAKE" | grep -c '^\.arun/pg\.env$')" 1
out=$(list ARUN_BIN="$T/none" PATH=/usr/bin:/bin); rc=$?
arm "R3: NO arun reachable: --list-state exits 0" "$rc" 0
arm "R3: …and still lists the state, the runtime's config included" \
  "$(printf '%s\n' "$out" | grep -c '^\.arun/\(arun\|cutover-pg\|pg\)\.env$')" 3

# R3b: the env file the runtime records may BE cutover-pg.env: each path is captured once
printf 'ARUN_PG_ENV_FILE=%s\n' "$H/.arun/cutover-pg.env" > "$H/.arun/arun.env"
arm "R3b: an env file that is cutover-pg.env is listed once, not twice" \
  "$(list ARUN_BIN="$T/none" PATH=/usr/bin:/bin | grep -c '^\.arun/cutover-pg\.env$')" 1
# R3c: the runtime's binary is found through the install root its arun.env RECORDS, under a PATH that lacks it
mkdir -p "$H/inst/bin"; cp "$FAKE" "$H/inst/bin/arun"
printf 'ARUN_INSTALL_ROOT=%s\n' "$H/inst" > "$H/.arun/arun.env"
arm "R3c: _arun finds arun through arun.env's ARUN_INSTALL_ROOT (PATH without it)" \
  "$(cd "$REPO" && env -i HOME="$H" PATH=/usr/bin:/bin bash -c '. scripts/pgcontainer.sh >/dev/null 2>&1; command -v _arun >/dev/null && _arun --version >/dev/null 2>&1 && echo found')" found
: > "$H/.arun/arun.env"

# R4: aruninit, in a scratch org whose venv python is the host's, reading this checkout's src
ainit() { local c=$T/$1; shift; mkdir -p "$c/org/venv/bin" "$c/arun"
  printf '#!/bin/sh\nexec python3 -c "import sys; sys.path.insert(0, \\"%s\\"); exec(sys.argv[1])" "$2"\n' "$REPO/src" \
    > "$c/org/venv/bin/python"; chmod +x "$c/org/venv/bin/python"
  (cd "$c/org" && env -i PATH=/usr/bin:/bin HOME="$c/home" ARUN_HOME="$c/arun" ARUN_BIN="$FAKE" FAKE_ARUN_LOG="$c/init.log" "$@" \
    bash -c '. "$2"; say() { echo "$*"; }; eval "$1"; _act_aruninit' aruninit "$ai" "$REPO/scripts/pgcontainer.sh" >"$c/out" 2>&1)
  cat "$c/init.log" 2>/dev/null; }
want_hub=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from urllib.parse import urlsplit
from astryx.core.arun import HUB_DEFAULT; print(urlsplit(HUB_DEFAULT).netloc)' "$REPO/src")
got=$(ainit a1)
arm "R4: arun's default hub → --hub is astryx's declared hub ($want_hub), the org's homes the root" \
  "$got" "init --hub $want_hub --workspace-roots $T/a1/org/homes"
mkdir -p "$T/a2/arun"; printf 'ARUN_HUB=127.0.0.1:9999\nARUN_WORKSPACE_ROOTS=/srv/other/homes\n' > "$T/a2/arun/arun.env"
got=$(ainit a2)
arm "R4: a hub the runtime has configured is kept, and other orgs' roots stay" \
  "$got" "init --hub 127.0.0.1:9999 --workspace-roots /srv/other/homes:$T/a2/org/homes"
ainit a3 FAKE_ARUN_NO_CONFIG=1 >/dev/null
arm "R4: an arun that can't answer \`config\`: no init run (the node stays red)" "$([ -f "$T/a3/init.log" ] && echo ran || echo none)" none
arm "R4: …and its act failed, naming why" "$(grep -c 'does not answer' "$T/a3/out")" 1

[ "$FAIL" = 0 ] && echo "ALL PASS" || echo "FAIL"
exit "$FAIL"
