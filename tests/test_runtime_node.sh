#!/usr/bin/env bash
# test_runtime_node — init.sh's runtime node (its block between `# >>> runtime` and `# <<< runtime`), run alone in a
# scratch world: a fake arun at another version (so the node installs), a local git repo standing in for arun's source
# at the pinned tag whose install.sh records the ARUN_DSN it was given and, given none, runs `docker compose` as arun's
# real installer would, and a fake docker that logs every call. Nothing real is read or run: no init.sh, no database.
#   R1 a host whose arun.env names ARUN_DSN: install.sh runs with that ARUN_DSN, and docker compose is never called
#   R2 control (the discriminator): no ARUN_DSN anywhere → install.sh gets none and its compose branch runs
#   R3 backup custody: backup.sh --list-state names the runtime's host config (arun.env, cutover-pg.env, pg.env) where
#      each exists, $HOME-relative like .pgpass
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FAIL=0
arm() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; else echo "  FAIL  $1  [got '$2', want '$3']"; FAIL=1; fi; }

block=$(sed -n '/^# >>> runtime$/,/^# <<< runtime$/p' "$REPO/init.sh")
[ -n "$block" ] || { echo "  FAIL  init.sh carries no runtime block between its markers"; exit 1; }
ver=$(printf '%s\n' "$block" | sed -n 's/^ARUN_VERSION=//p')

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
printf '#!/bin/sh\necho "arun 0.0.1"\n' > "$T/bin/arun"
printf '#!/bin/sh\necho "$*" >> "$RT_LOG/docker.calls"\n' > "$T/bin/docker"
chmod +x "$T/bin/arun" "$T/bin/docker"

# run <case>: the node's act in a clean environment, ARUN_HOME=$T/<case>/arun
run() { local c=$T/$1; mkdir -p "$c/arun" "$c/log"
  (cd "$REPO" && env -i PATH="$T/bin:$PATH" HOME="$c/home" ARUN_HOME="$c/arun" ARUN_REPO="$T/arunsrc" RT_LOG="$c/log" \
    bash -c '. scripts/pgcontainer.sh; say() { :; }; eval "$1"; _act_runtime' runtime "$block" >"$c/out" 2>&1); }

mkdir -p "$T/r1/arun"
printf 'ARUN_HUB=127.0.0.1:8471\nARUN_DSN=postgresql://rt@127.0.0.1:5432/arun\n' > "$T/r1/arun/arun.env"
run r1
arm "R1: arun.env names ARUN_DSN → install.sh runs with it" "$(cat "$T/r1/log/install.dsn" 2>/dev/null)" \
  "postgresql://rt@127.0.0.1:5432/arun"
arm "R1: …and docker compose is never called" "$(cat "$T/r1/log/docker.calls" 2>/dev/null)" ""

run r2
arm "R2 control: no ARUN_DSN → install.sh is called with none" "$( [ -f "$T/r2/log/install.dsn" ] && cat "$T/r2/log/install.dsn")" ""
arm "R2 control: …and its compose branch runs (the arm above can see a compose call)" \
  "$(grep -c '^compose ' "$T/r2/log/docker.calls" 2>/dev/null)" 1

# R3: backup custody of the runtime's host config, asked of the emitter (--list-state), never re-parsed
H="$T/h"; mkdir -p "$H/.arun"; : > "$H/.arun/arun.env"; : > "$H/.arun/cutover-pg.env"
got=$(cd "$REPO" && env -u ASTRYX_HOME -u ARUN_HOME HOME="$H" ASTRYX_COG_REGISTRY="$T/absent/cog.json" \
  bash scripts/backup.sh --list-state 2>/dev/null | grep '^\.arun/' | tr '\n' ' ')
arm "R3: backup captures arun.env and cutover-pg.env where they exist (pg.env absent: not named)" "$got" \
  ".arun/arun.env .arun/cutover-pg.env "
: > "$H/.arun/pg.env"
got=$(cd "$REPO" && env -u ASTRYX_HOME -u ARUN_HOME HOME="$H" ASTRYX_COG_REGISTRY="$T/absent/cog.json" \
  bash scripts/backup.sh --list-state 2>/dev/null | grep -c '^\.arun/pg\.env$')
arm "R3: …and pg.env once it exists" "$got" 1

[ "$FAIL" = 0 ] && echo "ALL PASS" || echo "FAIL"
exit "$FAIL"
