#!/bin/sh
# fake_arun — a stand-in for the runtime's CLI in astryx's oracles: just the surface astryx asks, with arun's
# precedence (the environment, else $ARUN_HOME/arun.env, else a default). Never a real runtime, never a database.
#   --version             FAKE_ARUN_VERSION (default 0.0.1)
#   config get <KEY>      the value; exit 1 and nothing for a key with no default; exit 2 for an unknown key
#   config                KEY=value  # <source>: …   (source: env | arun.env | default), the keys below
#   init <args>           appends its argv to $FAKE_ARUN_LOG (when set)
#   (FAKE_ARUN_NO_CONFIG=1: an arun older than `arun config`: config exits 2, as an unknown command)
#   (FAKE_ARUN_PG_DEFAULT: ARUN_PG_CONTAINER's default, so an oracle can tell the runtime's answer from a fallback)
KEYS="ARUN_HOME ARUN_DSN ARUN_HUB ARUN_HUB_URL ARUN_WORKSPACE_ROOTS ARUN_PG_CONTAINER ARUN_PG_IMAGE ARUN_PG_ENV_FILE"
home=${ARUN_HOME:-$HOME/.arun}
default() { case "$1" in
  ARUN_HOME) echo "$home" ;; ARUN_HUB) echo "127.0.0.1:8470" ;; ARUN_PG_CONTAINER) echo "${FAKE_ARUN_PG_DEFAULT:-arun-pg}" ;;
  ARUN_PG_IMAGE) echo "arun/pg:18" ;; ARUN_PG_ENV_FILE) echo "$home/pg.env" ;;
  ARUN_HUB_URL) echo "http://$(lookup ARUN_HUB | cut -d' ' -f2)/mcp" ;; *) return 1 ;; esac; }
# lookup KEY → "<source> <value>"
lookup() { v=$(eval "printf %s \"\${$1:-}\""); [ -n "$v" ] && { echo "env $v"; return 0; }
  v=$(sed -n "s/^$1=//p" "$home/arun.env" 2>/dev/null | tail -1); [ -n "$v" ] && { echo "arun.env $v"; return 0; }
  v=$(default "$1") && { echo "default $v"; return 0; }; return 1; }
case "$1" in
  --version) echo "arun ${FAKE_ARUN_VERSION:-0.0.1}" ;;
  config)
    [ -z "${FAKE_ARUN_NO_CONFIG:-}" ] || { echo "arun: unknown command config" >&2; exit 2; }
    if [ "${2:-}" = get ]; then
      case " $KEYS " in *" $3 "*) ;; *) echo "arun: config: $3 is not a runtime setting" >&2; exit 2 ;; esac
      r=$(lookup "$3") || { echo "arun: config: $3 is unset and has no default" >&2; exit 1; }
      echo "${r#* }"
    else
      for k in $KEYS; do r=$(lookup "$k") && echo "$k=${r#* }  # ${r%% *}: fake" || echo "# $k unset: fake"; done
    fi ;;
  init) [ -n "${FAKE_ARUN_LOG:-}" ] && echo "$*" >> "$FAKE_ARUN_LOG" ;;
  *) exit 0 ;;
esac
