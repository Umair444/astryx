# astryx · pgcontainer — the ONE name of the postgres container, for every script that falls back to `docker exec` when the
# host has no psql/pg_dump (init.sh, backup.sh, restore_verify.sh, restore_drill.sh) and for the python that asks it
# (astryx.pg.pgcontainer), and the runtime-client helpers every astryx script uses to read a runtime setting. Sourced,
# never run, often under `set -e`: nothing here may fail the caller. A backup never depends on the runtime it backs up,
# and the answer never depends on whether arun is on PATH: what the operator CONFIGURED (the environment, arun.env) is
# read the same way with arun (`arun config`, its source not `default`) or without it (the files); arun's DEFAULTS come
# last, after the org's own setting. The first that names one wins:
#   1. PG_CONTAINER in the environment: a caller's deliberate choice (restore_drill.sh's scratch server)
#   2. the runtime's configured ARUN_PG_CONTAINER (arun_cfg)
#   3. PG_CONTAINER in the org's .env (callers cd to the checkout first; under sudo or cron the environment is empty, 11-13)
#   4. the runtime's default: arun's own answer (arun_default), else arun-pg when arun can't be asked
# _arun: the runtime's binary: $ARUN_BIN, else arun on PATH, else where arun's install.sh puts it (cron/sudo PATH lacks it)
_arun() { local b=${ARUN_BIN:-}
  # the install root as RECORDED (arun.env, then the environment): an install to ~/.local is found under any PATH
  [ -n "$b" ] || b=$(command -v arun 2>/dev/null) || b=$(arun_env ARUN_INSTALL_ROOT || printf '%s' "${CARGO_HOME:-${HOME:-}/.cargo}")/bin/arun
  [ -x "$b" ] || return 127
  "$b" "$@"; }
# arun_src <KEY>: where the runtime's value comes from, as `arun config` says it (env | arun.env | default; empty: unset).
# rc 2: arun can't answer (absent, or older than `arun config`).
arun_src() { local out; out=$(_arun config 2>/dev/null) || return 2
  printf '%s\n' "$out" | sed -n "s/^$1=.*  # \([a-z.]*\): .*/\1/p"; }   # one line per key: no head (a bare PATH lacks it)
# arun_env <KEY>: the setting from the files arun reads (the environment, else arun.env), no defaults: the reader for when
# arun can't answer, and arun's own precedence
arun_env() { local v; eval "v=\${$1:-}"
  [ -n "$v" ] || v=$(sed -n "s/^$1=//p" "${ARUN_HOME:-${HOME:-}/.arun}/arun.env" 2>/dev/null | tail -1)
  printf '%s' "$v"; [ -n "$v" ]; }
# arun_cfg <KEY>: the value the operator CONFIGURED for the runtime, never a default; rc 1 and nothing when none is.
# Asked of arun when it answers, read from the files when it can't: one answer either way.
arun_cfg() { local src rc=0; src=$(arun_src "$1") || rc=$?
  if [ "$rc" = 2 ]; then arun_env "$1"; return; fi
  [ -n "$src" ] && [ "$src" != default ] || return 1
  local v; v=$(_arun config get "$1" 2>/dev/null) || return 1; printf '%s' "$v"; [ -n "$v" ]; }
# arun_default <KEY>: arun's own default for KEY, when arun answers and nothing configures it; rc 1 otherwise
arun_default() { [ "$(arun_src "$1" 2>/dev/null || true)" = default ] || return 1; _arun config get "$1" 2>/dev/null; }
if [ -z "${PG_CONTAINER:-}" ]; then
  PG_CONTAINER=$(arun_cfg ARUN_PG_CONTAINER || true)
  if [ -z "$PG_CONTAINER" ] && [ -r .env ]; then PG_CONTAINER=$(sed -n 's/^PG_CONTAINER=//p' .env | tail -1 || true); fi
  [ -n "$PG_CONTAINER" ] || PG_CONTAINER=$(arun_default ARUN_PG_CONTAINER || true)
fi
PG_CONTAINER="${PG_CONTAINER:-arun-pg}"   # arun can't be asked: its default, the one copy
pg_dsn_user() { local d="${1#*://}"; d="${d%%@*}"; printf '%s\n' "${d%%:*}"; }
pg_dsn_db()   { local d="${1##*/}"; printf '%s\n' "${d%%\?*}"; }
pg_exec()     { docker exec -i "$PG_CONTAINER" "$@"; }
# host_pg_ok <tool> [dsn]: the host's client is used only when it is not older than the server (dsn: $DSN). pg_dump refuses
# a newer server ("server version mismatch"), and pg_restore can't read a newer dump ("unsupported version (1.16) in file
# header"): a distro client one major behind (Ubuntu 24.04 ships 16; the server runs 17/18) made every backup fail, and
# every restore-verify fail on a sound dump (11-19), while the container's own client, always version-matched, sat unused.
host_pg_ok() {
  command -v "$1" >/dev/null || return 1
  local cmaj smaj
  cmaj=$("$1" --version 2>/dev/null | grep -oE '[0-9]+' | head -1)
  # -w, </dev/null and a connect timeout: the probe fails fast, never waits on a prompt or a dead connect (medic #66298)
  smaj=$(PGCONNECT_TIMEOUT=10 psql -w -Atq -d "${2:-$DSN}" -c 'SHOW server_version_num' </dev/null 2>/dev/null \
    || pg_exec psql -w -Atq -U "$(pg_dsn_user "${2:-$DSN}")" -c 'SHOW server_version_num' </dev/null 2>/dev/null)
  smaj=$(( ${smaj:-0} / 10000 ))
  [ -n "$cmaj" ] && [ "$cmaj" -ge "$smaj" ]
}
