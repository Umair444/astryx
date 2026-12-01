# astryx · pgcontainer — the ONE name of the postgres container, for every script that falls back to `docker exec` when the
# host has no psql/pg_dump (init.sh, backup.sh, restore_verify.sh, restore_drill.sh) and for the python that asks it
# (astryx.pg.pgcontainer). The server is the runtime's (arun's install.sh runs it from arun's infra/pg and records its
# name), so the name is the runtime's. Sourced, never run. The first that names one wins:
#   1. PG_CONTAINER in the environment: a caller's deliberate choice (restore_drill.sh's scratch server)
#   2. the runtime's: ARUN_PG_CONTAINER in the environment, else in ${ARUN_HOME:-~/.arun}/arun.env (arun's own rule)
#   3. PG_CONTAINER in the org's .env (callers cd to the checkout first): a host whose runtime records no name. Read
#      there, not only in the environment: under sudo or cron the environment is empty (11-13: no backup ran on a host
#      that named its container only in .env)
#   4. arun-pg, the runtime's default
# arun_env <KEY>: a runtime setting as arun reads it (the environment, else ${ARUN_HOME:-~/.arun}/arun.env); empty if unset
arun_env() { local v; eval "v=\${$1:-}"
  [ -n "$v" ] || v=$(sed -n "s/^$1=//p" "${ARUN_HOME:-${HOME:-}/.arun}/arun.env" 2>/dev/null | tail -1)
  printf '%s' "$v"; }
if [ -z "${PG_CONTAINER:-}" ]; then
  PG_CONTAINER=$(arun_env ARUN_PG_CONTAINER)
  if [ -z "$PG_CONTAINER" ] && [ -r .env ]; then PG_CONTAINER=$(sed -n 's/^PG_CONTAINER=//p' .env | tail -1); fi
fi
PG_CONTAINER="${PG_CONTAINER:-arun-pg}"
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
