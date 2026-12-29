#!/usr/bin/env bash
# astryx init — everything from zero to a living org in one script. Idempotent: re-run it any time.
# Usage: ./init.sh            set up (or repair) the org: postgres, schema, deps, identity, units, the CLI, the seed
#        ./init.sh doctor     check everything; every ✗ line carries its fix
# Day to day, use the `astryx` command this writes (src/astryx/cli.py, `astryx --help`); it calls this script.
set -euo pipefail
# the account the org runs as (every unit's User=): a shell without USER (docker exec, cron, some sudo) still has one;
# unset, every generated unit was an empty file under set -u, and judged current
USER=${USER:-$(id -un)}; export USER
# >>> self dir
# Start in the REPO however this was invoked. Through a link (an old ~/.local/bin/astryx → <repo>/init.sh), $0 is the
# LINK, so `cd "$(dirname "$0")"` landed in ~/.local/bin and every `astryx <verb>` ran outside the repo (a2 #39198).
# Resolve link chains in plain POSIX (older macOS readlink has no -f): a relative target is relative to its link's dir.
_self="$0"; _hops=0
while [ -L "$_self" ]; do
  _hops=$((_hops + 1))      # a CYCLE would spin forever, silently: cap at the kernel's ELOOP limit (a2 #39682)
  [ "$_hops" -le 40 ] || { echo "init.sh: link loop at $0" >&2; exit 1; }
  _t=$(readlink "$_self")
  case "$_t" in /*) _self="$_t" ;; *) _self="$(dirname "$_self")/$_t" ;; esac
done
cd "$(dirname "$_self")"
unset _self _t _hops
# <<< self dir
# >>> org-home guard (plan-11324 S3a): this script sets up ONE org from its checkout, and reads that org's estate
# (.env, agents/, …) relative to it. On a host that runs SEVERAL orgs the checkout carries no
# estate, so it REFUSES before any of it: a multi-org setup is seed's estate move (#58435 item 7) and S3b's per-org
# units, never this script guessing which org it means. units() below already serves a HOME (ORGH); the rest doesn't.
# The ONE verb a cog may run is `units` (S3f S2): units() resolves its own org (ASTRYX_HOME; none carried is the cog's
# run) and writes unit FILES into units/ only, nothing installed, nothing started; the registry is judged inside it.
# `doctor` (S3f S7, seed #61003/#61017; S7b, goal 10224) serves ANY org of the cog: ASTRYX_HOME naming it, or this
# checkout's .astryx marker. The PRIMARY's HOME is this checkout (refused from anywhere else), so its estate reads are
# checkout-relative by identity. Another org's estate is its HOME: DOCTOR_ORGH, which doctor reads it from ($ORGH), while
# the CODE it runs (venv, channel, observatory, the hook) stays this checkout's. A process no org resolves refuses.
unset DOCTOR_COG DOCTOR_ORG DOCTOR_ORGH   # set below only (never inherited: an env one would scope a one-org doctor)
# `https` is the host's, not an org's (one Caddy in front of the host's :8090 and :8845, a cog's front included), so a
# cog may run it too.
if [ -e "${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}" ] && [ "${1:-}" != units ] && [ "${1:-}" != https ]; then
  _g=0; venv/bin/python src/astryx/orgs.py multi || _g=$?
  case "$_g:${1:-}" in
  0:doctor)
    _dorg=$(venv/bin/python src/astryx/orgs.py name 2>/dev/null) || _dorg=""
    [ -n "$_dorg" ] || { echo "init.sh doctor: no org of this cog resolves here (set ASTRYX_HOME, or touch this checkout's .astryx marker): refusing" >&2; exit 3; }
    _dhome=$(venv/bin/python -c 'import sys; sys.path.insert(0, "src"); from astryx import paths; print(paths.home())' 2>/dev/null) || _dhome=""
    [ -n "$_dhome" ] || { echo "init.sh doctor: $_dorg's HOME doesn't resolve: refusing" >&2; exit 3; }
    _dprim=$(venv/bin/python src/astryx/orgs.py primary 2>/dev/null)
    [ "$_dorg" != "$_dprim" ] || [ "$_dhome" = "$(pwd -P)" ] || {
      echo "init.sh doctor: $_dorg is the cog's primary, and its HOME ($_dhome) is not this checkout: run doctor from that checkout: refusing" >&2
      exit 3; }
    [ "$_dorg" = "$_dprim" ] || { DOCTOR_ORG="$_dorg"; DOCTOR_ORGH="$_dhome"; }   # another org (S7b): its estate, its HOME
    export ASTRYX_HOME="$_dhome"; DOCTOR_COG=1 ;;
  1:*) ;;
  *) echo "init.sh: this cog runs several orgs (or its org registry refuses): init.sh sets up one org, refusing" >&2; exit 3 ;;
  esac
fi
# <<< org-home guard

say() { echo -e "\033[36m[astryx]\033[0m $*"; }
# every line this script adds to the env file goes in under its .lock, the lock the one writer (astryx.config._write_env)
# takes: an observatory write at the same moment can never lose it, or lose its own (medic 12364 R2). flock(1) is
# util-linux; where it's absent (macOS) the append is plain, as before. stdin is the line.
env_add() {
  if command -v flock >/dev/null 2>&1; then ( flock 9; dd of=.env oflag=append conv=notrunc status=none ) 9>>.env.lock
  else dd of=.env oflag=append conv=notrunc status=none; fi
}
die() { echo -e "\033[31m[astryx]\033[0m $*" >&2; exit 1; }

# The units the owner should ENABLE: [Install]-bearing, and not declared installed-but-disabled (a remote body's growbot).
# ONE rule for both call sites (the setup print and doctor's remediation; a3 #43932 F1: the setup path told the owner
# to enable exactly the unit doctor forbids). Usage: _enable_list <dir> <unit>…
_enable_list() { local dir=$1 u out=""; shift
  for u in "$@"; do
    grep -q '^\[Install\]' "$dir/$u" 2>/dev/null || continue
    case " ${UNITS_EXPECT_DISABLED:-} " in *" $u "*) continue ;; esac
    out="$out $u"
  done; printf '%s' "$out"; }
# doctor (ii), as data: classifies every generated unit by `systemctl is-enabled` into
#   notenabled  a normal unit not enabled (won't survive a reboot)
#   wrongly_on  a declared-off unit that IS enabled
#   off_missing a declared-off unit that isn't installed at all (is-enabled: not-found / nothing; a3 #43932 F2)
#   off_ok      a declared-off unit installed and off: the only ones the ok line may name
_units_state() { local u st; notenabled="" wrongly_on="" off_missing="" off_ok=""
  for u in "$@"; do
    st=$(systemctl is-enabled "$u" 2>/dev/null) || true
    case " ${UNITS_EXPECT_DISABLED:-} " in
      *" $u "*) case "$st" in
                  enabled|enabled-runtime|static|alias|indirect) wrongly_on="$wrongly_on $u" ;;
                  ""|not-found) off_missing="$off_missing $u" ;;
                  *) off_ok="$off_ok $u" ;;
                esac ;;
      *) case "$st" in enabled|enabled-runtime|static|alias|indirect|generated) ;; *) notenabled="$notenabled $u" ;; esac ;;
    esac
  done; }

# >>> org-serving: units() renders EACH org's units (ORGH, its HOME, S3b): its estate reads are judged as a serving file's
units() {  # GENERATE systemd units from the org's declared sources of truth.
  # units/ is generated output (gitignored), never hand-edited: this is the ONE
  # writer, so no unit can silently drift from what the org actually runs (the
  # footgun that hid telegram/discord/gateway/canopus-inbound from the UI). The
  # set derives from four authorities (plan-17):
  #   1. shipped-set  — the units every org always has (below, unconditional)
  #   2. channels     — inbound CONVERSATION; one per wired channel (its token/secret in .env)
  #   3. senses       — inbound PERCEPTION; one per sense module+grant present
  #   4. runners      — per-agent pollers declared in nucleus/runners.conf
  # doctor reconciles the enabled set against this same derivation, bidirectionally.
  local UD=${UNITS_DIR:-units}
  mkdir -p "$UD"
  # plan-11324 S3a: ORGH is the org these units serve (its HOME), UEXEC the built-environment prefix. One org (no host
  # registry): ORGH=$PWD and UEXEC is empty, so every unit is byte-identical. Several orgs: ORGH is the HOME the ONE
  # resolver gives (ASTRYX_HOME naming a registered org), and every ExecStart runs through astryx.orgenv, so the
  # process's environment is built from that HOME, never inherited (BC-S1(1), BC-S3(1)): no PassEnvironment, no
  # ImportEnvironment, and the only EnvironmentFile is the org's own .env.
  # No registry file at all (orgs.path(): ASTRYX_COG_REGISTRY, else /etc/astryx/cog.json) is a one-org host with no
  # question to ask; a present one is judged by THE predicate, and a missing interpreter then fails closed.
  local ORGH="$PWD" UEXEC="" _mrc=1 UORG="" UCOG="" UPORT="" _UF="" _UP="" UCOGRUN="" UREADY=""
  [ -e "${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}" ] && { _mrc=0; venv/bin/python src/astryx/orgs.py multi || _mrc=$?; }
  case "$_mrc" in
    0) if [ -z "${ASTRYX_HOME:-}" ]; then
         # S3c 2/n: no HOME carried in a cog of several orgs is the COG's run: it writes the cog-scoped units only
         # (org_units.json `cog_ready`), never an org's; ORGH names no estate, so no presence signal below can fire
         UCOGRUN=1 ORGH=/nonexistent-cog-run
       else
         ORGH=$(venv/bin/python -c 'import sys; sys.path.insert(0, "src"); from astryx import paths; print(paths.home())') \
           || die "units: several orgs in this cog and ASTRYX_HOME names no registered one"
         UEXEC="$PWD/venv/bin/python $PWD/src/astryx/orgenv.py exec --home $ORGH -- "
         UORG=$(venv/bin/python src/astryx/orgs.py name) || die "units: this org's HOME is not a registered org"
         # S3f (seed #60780): the PRIMARY org moves as little as possible when a cog forms. Its units are today's, byte
         # for byte: plain names, no orgenv prefix (they ran without one before the cog, and its residents keep the
         # default tmux socket, orgs.socket), each binding its registry port (today's, declared). Only the observatory
         # moves: :8090 is the cog's front, so the primary's runs as its astryx-observatory-org backend
         if [ "$(venv/bin/python src/astryx/orgs.py primary)" = "$UORG" ]; then UEXEC=""; fi
       fi
       { read -r UCOG; read -r UPORT; read -r UREADY; } < <(venv/bin/python -c 'import json, sys
d = json.load(open(sys.argv[1]))["units"]
print(" ".join(k for k, v in d.items() if v["scope"] == "cog"))
print(" ".join(k for k, v in d.items() if v["scope"] == "org" and ("port" in v or v.get("registry_port"))))
print(" ".join(k for k, v in d.items() if v["scope"] == "cog" and v.get("cog_ready")))' src/astryx/data/org_units.json) \
         || die "units: src/astryx/data/org_units.json can't be read" ;;
    1) ;;
    *) die "units: the org registry refuses (python src/astryx/orgs.py multi)" ;;
  esac

  # where the host's front (the observatory, the gateway) listens: ASTRYX_BIND in the front's settings. scripts/https.sh
  # writes 127.0.0.1 (plain http reachable from this machine only, the world gets https). Unset is every interface ONLY on
  # one org with no https; in a cog, or once https has run, an unset one is refused, never opened (abstractor-1 80692)
  local UFRONT UBIND=""
  if [ -z "$UORG" ]; then
    UFRONT="$PWD/.env"                             # org-home: one org's checkout is its home
    [ "$_mrc" = 1 ] || UFRONT=$(venv/bin/python src/astryx/orgs.py front-env) || die "units: this host's front has no settings file (said above)"
    UBIND=$(sed -n 's/^ASTRYX_BIND=//p' "$UFRONT" 2>/dev/null | head -1) || UBIND=""
    [ -n "$UBIND" ] || [ -n "$UCOGRUN" ] || [ -f "$PWD/var/https/Caddyfile" ] || UBIND=0.0.0.0   # org-home: the host's, as its Caddy is
    [ -n "$UBIND" ] || die "units: ASTRYX_BIND isn't set in $UFRONT. Set it: 127.0.0.1 behind https (./init.sh https sets it), or 0.0.0.0 to serve plain http to every network this machine is on"
    [[ $UBIND =~ ^[0-9.:]+$ ]] || die "units: ASTRYX_BIND=$UBIND in $UFRONT is not an address"
  fi

  # S3b (data/org_units.json, seed #59954): the FILE a unit is written to, and the port it binds. One org:
  # "$UD/<stem>.<suffix>" and _UP empty, so every `${_UP:-<port>}` below is the fixed port: byte for byte as before,
  # and no process is asked. Several: "$UD/<stem>@<org>.<suffix>" (two orgs never write one file); a COG-scoped unit
  # is never an org's (S3c: NOT written, its reason on stderr); a unit that binds a port binds the org's REGISTRY port
  # (5/n), and an org whose unit is wanted (its presence signal fired) but whose entry declares no port REFUSES:
  # never a default, never a skip that leaves the org silently without the unit (ruling 3).
  # The cog's run (UCOGRUN): a `cog_ready` cog-scoped unit under its plain name; every other is not the cog's to write.
  # The gateway's environment names the registry, never a HOME (it serves every org of the cog, bridges/gateway.py).
  UGWENV="Environment=ASTRYX_HOME=$ORGH"
  [ -n "$UCOGRUN" ] && UGWENV="Environment=ASTRYX_COG_REGISTRY=${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}"
  _uw() {
    _UP=""
    if [ -n "$UCOGRUN" ]; then
      case " $UREADY " in *" $1 "*) _UF="$UD/$1.$2"; return 0 ;; esac
      case " $UCOG " in *" $1 "*) echo "  units: $1 is COG-scoped and not served in a cog yet (S3c): not written" >&2 ;; esac
      return 1
    fi
    if [ -z "$UORG" ]; then _UF="$UD/$1.$2"; return 0; fi
    case " $UCOG " in *" $1 "*) echo "  units: $1 is COG-scoped (one per cog, S3c): not an org's unit" >&2; return 1 ;; esac
    case " $UPORT " in *" $1 "*) _UP=$(venv/bin/python src/astryx/orgs.py port "$1") \
      || die "units: $1 is wanted, and org $UORG's registry entry (${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}) declares no port for it" ;; esac
    # the file NAME is orgs.unit's (the one authority: `<stem>@<org>`, the primary's plain), never rebuilt here
    _UF="$UD/$(venv/bin/python src/astryx/orgs.py unit "$1" "$2")" || die "units: orgs.unit can't name $1.$2 for org $UORG"
  }

  # ── 1. shipped-set — always present ─────────────────────────────────────────
  # S3c 3/n (seed #60433, design B): in a cog of several orgs the observatory is the cog's FRONT (observatory/front.py,
  # :8090, the cog's run writes it) plus each org's own observatory behind it (astryx-observatory-org@<org>, loopback,
  # its registry port, an org's run writes it). One org: the block below, exactly as before.
  if [ -n "$UCOGRUN" ]; then
    _uw astryx-observatory service && cat > "$_UF" <<EOF
[Unit]
Description=astryx observatory — the cog's front on :8090: every org's room, each its own observatory behind it
After=network.target
[Service]
WorkingDirectory=$PWD/observatory
ExecStart=$PWD/venv/bin/uvicorn front:app --host $UBIND --port 8090 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=5
User=$USER
${UGWENV}
[Install]
WantedBy=multi-user.target
EOF
  fi
  [ -n "$UORG" ] && _uw astryx-observatory-org service && cat > "$_UF" <<EOF
[Unit]
Description=astryx observatory — org $UORG's own, behind the cog's front (127.0.0.1:${_UP})
After=network.target
[Service]
WorkingDirectory=$PWD/observatory/api
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn main:app --host 127.0.0.1 --port ${_UP} --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  [ -z "$UCOGRUN" ] && _uw astryx-observatory service && cat > "$_UF" <<EOF
[Unit]
Description=astryx observatory — public live view on :8090
After=network.target
[Service]
WorkingDirectory=$PWD/observatory/api
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn main:app --host $UBIND --port 8090 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  _uw astryx-canvas service && cat > "$_UF" <<EOF
[Unit]
Description=astryx canvas — the owner's front door: chat with agents, live agent-painted canvases (proxied by the observatory at /canvas/)
After=network.target
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.canvas:root --host 127.0.0.1 --port ${_UP:-8091}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  _uw astryx-pulse service && cat > "$_UF" <<EOF
[Unit]
Description=astryx pulse — one tick of the trigger clock
[Service]
Type=oneshot
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/python -m astryx.pulse.pulse
User=$USER
Environment=ASTRYX_HOME=$ORGH
# KillMode=process, NOT the default control-group: this oneshot BY DESIGN spawns detached
# long jobs (org_runners _launch: backup/check/restore-verify/mutant-battery) that must
# outlive the ~seconds tick. control-group kill reaps the whole cgroup when pulse.py exits,
# murdering exactly those children (dead since the 2026-08-21 timer→trigger migration; a
# start_new_session Popen escapes the session/pgroup but NOT the cgroup). The synchronous
# trigger evals are subprocess.run(capture_output) — they COMPLETE before pulse.py exits, so
# nothing here relies on cgroup cleanup; only the detached jobs linger, and they should.
KillMode=process
EOF
  _uw astryx-pulse timer && cat > "$_UF" <<EOF
[Unit]
Description=astryx pulse — every minute (cron resolution; the OS owns the clock)
[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s
Persistent=true
[Install]
WantedBy=timers.target
EOF
  # pulse-watch units are DELIBERATELY not generated (one-clock ruling, 2f85ec6):
  # "exactly one timer exists in the whole system" — the owner's words. The pulse's
  # external witness therefore rides an always-on SERVICE's own loop (the whatsapp
  # bridge checks triggers.last_eval staleness), never a second timer. A prior
  # generator block here kept emitting units for the deleted nucleus/pulse_watch.py
  # — a unit that cannot start plus a second clock, on every fresh host (scout,
  # 2026-08-25).
  # --proxy-headers: cloudflared (relay.umairfiaz.com) reaches the gateway from localhost, so without it every
  # client is 127.0.0.1 and the per-IP introduce cap is one global bucket. X-Forwarded-For is trusted ONLY from
  # 127.0.0.1; a direct client from anywhere else keeps its own address (tests/test_relay.py).
  _uw astryx-gateway service && cat > "$_UF" <<EOF
[Unit]
Description=astryx gateway — the org's one door to other orgs (:8845)
After=network.target
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.gateway:app --host $UBIND --port 8845 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=always
RestartSec=5
User=$USER
${UGWENV}
[Install]
WantedBy=multi-user.target
EOF
  # residents: reboot-safety by DEFAULT — spawns every charter in the tree as a
  # tmux body at boot (the "please respawn the residents" gap this closes).
  _uw astryx-residents service && cat > "$_UF" <<EOF
[Unit]
Description=astryx residents — spawn every agent in the tree as a tmux body at boot
# docker: the org's postgres runs in a container the residents connect to.
After=network-online.target docker.service
Wants=network-online.target docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
User=$USER
Environment=ASTRYX_HOME=$ORGH
Environment=HOME=$HOME
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=${UEXEC}$PWD/scripts/spawn-all.sh

[Install]
WantedBy=multi-user.target
EOF

  # ── 2. channels — one service per WIRED channel ──────────────────────────────
  # Wired = its token or generated secret is in the org's .env (astryx.core.channels wired); its routes are rows.
  local WIRED; WIRED=" $(venv/bin/python -m astryx.core.channels wired --env "$ORGH/.env" 2>/dev/null | tr '\n' ' ') "
  [[ "$WIRED" == *" whatsapp "* ]] && _uw astryx-whatsapp service && cat > "$_UF" <<EOF
[Unit]
Description=astryx whatsapp bridge — owner surface on the wire
After=network.target docker.service
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.whatsapp:app --host $(_docker_host_ip) --port ${_UP:-8477}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  [[ "$WIRED" == *" discord "* ]] && _uw astryx-discord service && cat > "$_UF" <<EOF
[Unit]
Description=astryx discord bridge — owner surface on the wire
After=network.target
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.discord:app --host 127.0.0.1 --port ${_UP:-8479}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  [[ "$WIRED" == *" telegram "* ]] && _uw astryx-telegram service && cat > "$_UF" <<EOF
[Unit]
Description=astryx telegram bridge — owner surface on the wire
After=network.target
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.telegram:app --host 127.0.0.1 --port ${_UP:-8478}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF

  # the channel plugins' one host (bridges/channels.py): written once a channel plugin is installed and on
  [ -n "$(ASTRYX_HOME=$ORGH venv/bin/python -m astryx.core.channels plugins 2>/dev/null)" ] && _uw astryx-channels service && cat > "$_UF" <<EOF
[Unit]
Description=astryx channels host — every channel plugin on the wire
After=network.target docker.service
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/python -m bridges.channels
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
Environment=ASTRYX_CHANNELS_PORT=${_UP:-8486}
[Install]
WantedBy=multi-user.target
EOF

  # the agents runtime (bridges/arun.py): written once the org holds a client token for an arun hub
  grep -q '^ARUN_CLIENT_TOKEN=.' "$ORGH/.env" 2>/dev/null && _uw astryx-arun service && cat > "$_UF" <<EOF
[Unit]
Description=astryx arun bridge — agents on the agents runtime, their mail over its MCP hub
After=network.target arun.service
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.arun:app --host 127.0.0.1 --port ${_UP:-8487}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF

  # ── 3. senses — one service per present sense (module + a grant) ─────────────
  # A sense is inbound PERCEPTION → org STATE, not the wire. Its presence signal is
  # its MODULE + a charter GRANT (NOT a routes file — a sense never routes to the
  # wire, so keying on routes*.json would read every sense as absent; plan-17 a1).
  # (no sense modules ship in the public tree; a sense adds its own module + grant here —
  # presence-gated exactly like a channel, generating one astryx-<sense>.service unit.)
  UNITS_EXPECT_DISABLED=""        # units declared here that must be INSTALLED but NOT enabled (doctor checks both ways)

  # ── 3c. senses — the afferent API layer (src/astryx/pulse/senses.py serves sensors/<agent>/*.py on :8460) ─────────
  # Declared 10-10 (seed #43920: it ran, enabled and active, while nothing generated it). Presence signal = the server
  # module + at least one sensor: writing sensors/<agent>/<name>.py IS deploying (senses.py's own law), so an org with
  # no sensor grows no service.
  if [ -f src/astryx/pulse/senses.py ] && compgen -G "$ORGH/sensors/*/*.py" >/dev/null; then   # the org's sensors (S3b)
    _uw astryx-senses service && cat > "$_UF" <<EOF
[Unit]
Description=astryx senses — the afferent API layer (sensors/<agent>/*.py served on :${_UP:-8460})
After=network.target docker.service

[Service]
Type=simple
User=$USER
Environment=ASTRYX_HOME=$ORGH
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/python -m astryx.pulse.senses
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  fi

  # ── 3d. geoloc — the phone's location intake (bridges/geoloc.py, :8766) ─────────────────────────────────────
  # Declared 10-10 (seed #43920). Presence signal = the bridge module (gitignored: its rows are location history, the
  # personal tier) + its env file outside the repo (the token and the DSN it writes with). It binds 0.0.0.0 on
  # purpose: the phone posts to it over the LAN/tailnet, which is the service. The design is declared; the values never.
  if [ -f "$ORGH/bridges/geoloc.py" ] && [ -f "$HOME/.config/astryx/geoloc.env" ]; then
    _uw astryx-geoloc service && cat > "$_UF" <<EOF
[Unit]
Description=astryx geoloc bridge — phone location intake on :${_UP:-8766}
After=network.target
[Service]
WorkingDirectory=$PWD
EnvironmentFile=$HOME/.config/astryx/geoloc.env
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.geoloc:app --host 0.0.0.0 --port ${_UP:-8766}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  fi

  # ── 3a. the ear — hearing (plan-8674 S1): browser speech segments → local STT → `utterances` ───────────────
  # Presence signal = EAR_ENABLED=1 in .env. An always-on microphone is a DELIBERATE owner act, so no fresh clone
  # grows one by default. Loopback only: the observatory proxies <host>/ear/ to it.
  ear_on=$(grep -m1 '^EAR_ENABLED=' "$ORGH/.env" 2>/dev/null | cut -d= -f2- || true)
  if [ "$ear_on" = 1 ] && [ -f bridges/ear.py ]; then
    _uw astryx-ear service && cat > "$_UF" <<EOF
[Unit]
Description=astryx ear — hearing: VAD speech segments from the observatory → local STT → the ear store (:${_UP:-8092}, via /ear/)
After=network.target docker.service
[Service]
WorkingDirectory=$PWD
ExecStart=${UEXEC}$PWD/venv/bin/uvicorn bridges.ear:app --host 127.0.0.1 --port ${_UP:-8092}
Restart=always
RestartSec=5
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
  fi

  # ── 3b. growbot body — the org's PHYSICAL body (a GrowBot Pico on USB serial) ─
  # Presence signal = the body host organ + a LIVE charter granting the growbot
  # hands (.example.md excluded: shipping the example must not grow a servo
  # service in an org that owns no robot). And ONLY for a local body: astryx is
  # an extension of the open GrowBot protocol, not a fork — a GROWBOT_BODY_URL
  # in .env pointing at a remote body (Brit's own Wi-Fi firmware on a Pico W)
  # means the chip serves the protocol itself and no host service must run.
  # `|| true`: on a fresh clone .env is absent (grep rc=2) or lacks the line (rc=1); under
  # `set -eo pipefail` a bare assignment from that pipe would abort the whole script. This is
  # the ONE bare (set-e-active) units() call path — `./init.sh doctor` on a fresh clone — so
  # the maintainer never saw it (their .env has GROWBOT_BODY_URL). Empty = no URL = local body.
  gb_url=$(grep -m1 '^GROWBOT_BODY_URL=' "$ORGH/.env" 2>/dev/null | cut -d= -f2- || true)
  # The unit is DECLARED whenever the module and a live grant exist (seed #43920: it sat on disk and in systemd with
  # nothing generating it). WHERE the body runs decides only its STATE: a local body's unit must be enabled; a remote
  # body (GROWBOT_BODY_URL elsewhere: the chip serves the protocol itself) must leave it installed and NOT enabled.
  if [ -f src/astryx/contrib/growbot_body.py ] && \
     grep -rqsE '^Grants:.*\bgrowbot\b' --exclude='*.example.md' "$ORGH/agents/"; then
    gb_off=""; { [ -z "$gb_url" ] || grep -qE '127\.0\.0\.1|localhost' <<<"$gb_url"; } || gb_off=1
    _uw astryx-growbot service && cat > "$_UF" <<EOF
[Unit]
Description=astryx growbot body — the open GrowBot body protocol over the USB-serial Pico (:${_UP:-8470})
After=network.target
[Service]
WorkingDirectory=$PWD
EnvironmentFile=-$ORGH/.env
ExecStart=${UEXEC}$PWD/venv/bin/python -m astryx.contrib.growbot_body
Restart=always
RestartSec=3
User=$USER
Environment=ASTRYX_HOME=$ORGH
[Install]
WantedBy=multi-user.target
EOF
    # the unit's FILE name (S3b: `@<org>` in a cog of several orgs), so doctor checks the file this org has
    [ -z "$gb_off" ] || UNITS_EXPECT_DISABLED="$UNITS_EXPECT_DISABLED ${_UF##*/}"
  fi

  # ── 4. runners — periodic jobs from nucleus/runners.conf ─────────────────────
  # <stem> | <agent> | <OnCalendar> | <exec from repo root> | <description>
  # A per-agent poller is gated on its agent resolving (the ONE resolver) so a decl for
  # a departed agent generates nothing. agent="org" is ORG-INFRA (backup, etc.) — always
  # generated, no per-agent gate. A .py exec runs under venv python; a .sh exec runs
  # directly (executable + shebang), so org-infra bash jobs (pg_dump) are first-class.
  if [ -f "$ORGH/nucleus/runners.conf" ]; then
    while IFS='|' read -r stem agent oncal execp desc; do
      # a comment is skipped BEFORE xargs reads it: xargs refuses an unmatched quote, so a comment with an apostrophe
      # (the live tombstone's "the org's ONE timer") killed units() under set -e, after every unit above was written
      [[ $stem =~ ^[[:space:]]*# ]] && continue
      stem=$(echo "$stem" | xargs); [ -z "$stem" ] && continue
      agent=$(echo "$agent" | xargs); oncal=$(echo "$oncal" | xargs)
      execp=$(echo "$execp" | xargs); desc=$(echo "$desc" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      # a runner's unit is astryx-<stem>: a stem that is a declared unit's (gateway, whatsapp, …) would overwrite it
      grep -q "\"astryx-$stem\"" src/astryx/data/org_units.json \
        && die "units: runner '$stem' in nucleus/runners.conf is a declared unit's name (src/astryx/data/org_units.json)"
      if [ "$agent" != org ] && ! ASTRYX_HOME="$ORGH" venv/bin/python src/astryx/core/charter.py "$agent" >/dev/null 2>&1; then
        echo "  runner '$stem': agent '$agent' not in roster — no unit generated" >&2; continue
      fi
      case "$execp" in
        *.sh) rexec="$PWD/$execp" ;;
        *)    rexec="$PWD/venv/bin/python $PWD/$execp" ;;
      esac
      _uw astryx-$stem service && cat > "$_UF" <<EOF
[Unit]
Description=astryx $stem — $desc
[Service]
Type=oneshot
WorkingDirectory=$PWD
ExecStart=${UEXEC}$rexec
User=$USER
Environment=ASTRYX_HOME=$ORGH
EOF
      _uw astryx-$stem timer && cat > "$_UF" <<EOF
[Unit]
Description=astryx $stem — poll on $oncal
[Timer]
OnCalendar=$oncal
AccuracySec=5s
Persistent=true
[Install]
WantedBy=timers.target
EOF
    done < "$ORGH/nucleus/runners.conf"
  fi
}
# <<< org-serving

active_dep_groups() {  # which manifest groups this org needs, from the channel authority
  # core always; media when any channel that can carry voice is wired (same
  # channels-present authority the units-generator gates on — one authority).
  local g="core" w
  w=" $(venv/bin/python -m astryx.core.channels wired --env "${1:-.}/.env" 2>/dev/null | tr '\n' ' ') "
  [ -n "${w// /}" ] && g="$g media"                       # any wired channel can carry voice
  [[ "$w" == *" discord "* ]] && g="$g discord"             # discord.py: the discord bridge only
  echo "$g"
}

org_identity() {  # federation identity: org name + Ed25519 keypair, once
  grep -q '^ASTRYX_ORG=' .env 2>/dev/null || {
    echo "ASTRYX_ORG=$(hostname -s | tr 'A-Z' 'a-z')" | env_add
    say "org name set to '$(hostname -s | tr 'A-Z' 'a-z')' for now (ASTRYX_ORG in .env; the seed asks you for the real one)"; }
  grep -q '^ASTRYX_SECRET_KEY=' .env 2>/dev/null || {
    venv/bin/python - <<'PYEOF' | env_add
from nacl.signing import SigningKey
from nacl.encoding import HexEncoder
k = SigningKey.generate()
print("ASTRYX_SECRET_KEY=" + k.encode(HexEncoder).decode())
PYEOF
    say "org keypair generated (ASTRYX_SECRET_KEY in .env — this IS your org's identity, guard it)"; }
  grep -q '^ASTRYX_URL=' .env 2>/dev/null || {
    echo "ASTRYX_URL=" | env_add
    say "ASTRYX_URL empty: NAT mode (your gateway will long-poll peers). Set it when you have a public address."; }
}

# ============================================================ the reconciler
# setup is a RE-ENTRANT RECONCILER, not a linear todo-script. Each precondition is a
# NODE with a CHECK (the terminal observable — same shape doctor uses) and, if the org
# can drive it, an ACTUATE. The loop converges toward all-green; PROGRESS IS DERIVED
# (how many checks pass), never a cursor — so it is idempotent AND resumable by
# construction (a re-run re-checks every node, actuates only the red). Nodes sit on the
# 2×2 (actuatability × persistence), mirroring spawn-all.sh's two quadrants:
#   interior — the org can actuate → converge (idempotent). A NON-persistent interior
#              node (a crashed seed body) is re-checked+re-actuated EVERY pass = the
#              re-entrancy (spawn-all's has-session re-spawn is exactly this).
#   wait     — a TRANSIENT boundary (postgres accepting connections) → bounded re-probe.
#   halt     — a PERMANENT boundary the org can't drive (missing tool, human login) →
#              report, don't spin. Interior converges around it; the human resolves it.
dsn() { grep '^ASTRYX_DSN=' .env 2>/dev/null | cut -d= -f2-; }
. scripts/pgcontainer.sh                     # PG_CONTAINER: the one postgres container (the runtime's)
. scripts/docker_host_ip.sh                   # _docker_host_ip: how containers reach this host (was a literal 172.17.0.1)
# wsl2 | wsl1 | no: is this Linux running under Windows' WSL? (doctor, goal 10224 S3). WSL2 kernels say
# "microsoft-standard-WSL2" (older ones "-microsoft-standard"); WSL1 says "Microsoft" with a capital M. WSL_DISTRO_NAME is
# set in every WSL shell, the fallback when /proc/version can't be read. The path is overridable for tests.
_wsl_kind() {
  local pv
  pv=$(cat "${ASTRYX_PROC_VERSION:-/proc/version}" 2>/dev/null || true)
  case "$pv" in
    *WSL2*|*microsoft-standard*) echo wsl2; return 0 ;;
    *Microsoft*) echo wsl1; return 0 ;;
    *microsoft*) echo wsl2; return 0 ;;
  esac
  [ -n "${WSL_DISTRO_NAME:-}" ] && echo wsl2 || echo no
}
# The name of PID 1 (systemd, init, launchd, …), or "unknown" when ps can't say. macOS prints a full path: basename it.
_pid1() {
  local c
  c=$(ps -p 1 -o comm= 2>/dev/null | head -1 | tr -d '[:space:]' || true)
  [ -n "$c" ] && echo "${c##*/}" || echo unknown
}
# ok | unverified | "wide <addr …>": is anything but loopback listening on port $1? (doctor; a2 #42283)
_pg_exposure() {
  local out wide
  out=$(ss -ltnH 2>/dev/null) || { echo unverified; return; }
  [ -n "$out" ] || { echo unverified; return; }
  wide=$(printf '%s\n' "$out" | awk '{print $4}' | grep -E ":$1\$" | grep -vE '^(127\.|\[::1\]|::1)' | sort -u | tr '\n' ' ')
  [ -z "$wide" ] && echo ok || echo "wide $wide"
}
psql_q() { if command -v psql >/dev/null; then psql "$(dsn)" "$@"
  else pg_exec psql -U "$(pg_dsn_user "$(dsn)")" -d "$(pg_dsn_db "$(dsn)")" "$@"; fi; }

_missing_tools() { local t; for t in node python3 tmux claude; do command -v "$t" >/dev/null || printf ' %s' "$t"; done
  command -v docker >/dev/null || command -v psql >/dev/null || printf ' docker'; }
_chk_tools() { [ -z "$(_missing_tools)" ]; }
_runit_ok() { grep -qE '^User=.' "$1" && ! grep -qx 'User=root' "$1"; }   # the runtime's unit runs as an account, never root

# >>> runtime
# ── the runtime: astryx is a CLIENT of arun, the agents runtime, which installs first and owns what it installs
# (Rust, Node, the Claude harness, the Postgres server and its design, its own database, arun.service). astryx pins the
# version it speaks to, and asks the runtime for the rest (`arun database`, `arun client`), never doing its part.
ARUN_VERSION=v1.7.3
ARUN_REPO=${ARUN_REPO:-https://github.com/Umair444/agents-runtime}
# _arun (the runtime's binary), arun_src / arun_cfg / arun_default (its settings): scripts/pgcontainer.sh, sourced above
# green iff the pinned runtime is here and its own doctor is green
_chk_runtime() { [ "$(_arun --version 2>/dev/null)" = "arun ${ARUN_VERSION#v}" ] && _arun doctor >/dev/null 2>&1; }
# absent or another version: its source at the pinned tag (~/.arun/src), then ITS install.sh, which asks before it
# downloads a toolchain (passed through: no --yes). The pin with a red doctor: its words, and the node stays red for the
# human. Once per run: a second pass never re-installs or re-prints.
_act_runtime() {
  [ -z "${_RUNTIME_TRIED:-}" ] || return 1
  _RUNTIME_TRIED=1
  if [ "$(_arun --version 2>/dev/null)" = "arun ${ARUN_VERSION#v}" ]; then
    say "the runtime (arun ${ARUN_VERSION#v}) is installed, but its doctor is not green; fix what it names, then ./init.sh again:"
    _arun doctor 2>&1 | sed 's/^/    /'
    return 1
  fi
  command -v git >/dev/null || { say "the runtime's source needs git: install it, then ./init.sh again"; return 1; }
  local src="${ARUN_HOME:-$HOME/.arun}/src"
  say "installing the runtime: arun $ARUN_VERSION, by its own install.sh (source: $src)"
  if [ -d "$src/.git" ]; then
    git -C "$src" fetch -q --depth 1 origin "+refs/tags/$ARUN_VERSION:refs/tags/$ARUN_VERSION" \
      && git -C "$src" checkout -q --detach "refs/tags/$ARUN_VERSION" || return 1
  else
    mkdir -p "${src%/*}" && git clone -q --depth 1 --branch "$ARUN_VERSION" "$ARUN_REPO" "$src" || return 1
  fi
  [ -f "$src/install.sh" ] || { say "arun $ARUN_VERSION carries no install.sh (a runtime older than astryx's client layer)"; return 1; }
  # a runtime already configured on this host keeps its server: the DSN the installed arun reads (its environment or
  # arun.env) goes to the installer, which takes its "operator's server, no container" branch, never a compose run
  # against a live data dir. No arun that answers (absent, or older than `arun config`): the installer inherits the
  # environment's ARUN_DSN and, from 1.7.1, reads arun.env itself.
  local dsn; dsn=$(arun_cfg ARUN_DSN || true)
  if [ -n "$dsn" ]; then ARUN_DSN="$dsn" ARUN_REF="$ARUN_VERSION" bash "$src/install.sh"
  else ARUN_REF="$ARUN_VERSION" bash "$src/install.sh"; fi
}
# <<< runtime

_chk_pg() { [ -f .env ] && grep -q '^ASTRYX_DSN=' .env; }
_act_pg() {
  # the server is the RUNTIME's (arun's install.sh builds and runs it from arun's infra/pg: pg18 + pgvector + postgis +
  # AGE, loopback only): astryx asks it for a database of its own, never builds a server. The DSN carries no password
  # (libpq's ~/.pgpass holds it). A host whose .env already names ASTRYX_DSN never comes here (_chk_pg).
  _chk_runtime || die "no database server: the runtime (arun $ARUN_VERSION) is not ready (above); fix it and run ./init.sh again, or write ASTRYX_DSN=... to .env for a server of your own"
  local d; d=$(_arun database astryx) && [ -n "$d" ] || die "\`arun database astryx\` failed (above)"
  [ -f .env ] || ( umask 077; : > .env )
  say "the org's database: astryx, on the runtime's server"
  echo "ASTRYX_DSN=$d" | env_add; }

_chk_pgready() { psql_q -c 'SELECT 1' >/dev/null 2>&1; }          # wait (transient boundary)

# >>> schema
# GREEN iff the database carries a stamp of the EXACT schema.sql bytes last applied in full. "Some schema exists" was
# the old check, so a host that pulled a NEW table judged itself current and skipped it (seed #38258: people-gate
# 1a's social_relation never reached a pulled host, and the peoplegate node failed "social_relation is missing").
# schema.sql is idempotent (IF NOT EXISTS / DO blocks), so a re-apply on any change is safe. The act applies a COPY,
# stamps THAT copy's sha, and stamps only after a clean ON_ERROR_STOP apply: a failed apply stays RED. psql_q feeds
# stdin, so the docker-psql path applies the same bytes.
_SCHEMA_FILE="${ASTRYX_SCHEMA:-src/astryx/sql/schema.sql}"
_STAMP_Q="SELECT sha FROM schema_applied WHERE id = 1"
_sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }  # macOS
_chk_schema() { local have want; have=$(psql_q -X -tA -c "$_STAMP_Q" 2>/dev/null) || return 1
  want=$(_sha256 "$_SCHEMA_FILE"); [ -n "$have" ] && [ "$have" = "$want" ]; }
_act_schema() { say "applying schema (schema.sql differs from what this database last applied)"
  local tmp sha rc; tmp=$(mktemp) || return 1; cp "$_SCHEMA_FILE" "$tmp" || { rm -f "$tmp"; return 1; }
  # COMMIT FIRST (seed 2026-10-09: an uncommitted ALTER applied to prod read schema-parity EXTRA on every committed
  # tree for an hour). The EXACT bytes about to be applied must equal HEAD's — compared after the copy (no TOCTOU),
  # with a path relative to -C by construction ("./basename": the default "src/astryx/sql/schema.sql" is relative), so a
  # modified, staged-but-uncommitted or never-tracked file is refused (a4 #41136 R1/R2). No git → skip; the override is loud.
  local d; d=$(dirname "$_SCHEMA_FILE")
  if env -u GIT_DIR -u GIT_WORK_TREE git -C "$d" rev-parse --is-inside-work-tree >/dev/null 2>&1 \
     && [ "${ASTRYX_SCHEMA_DIRTY_OK:-}" != 1 ] \
     && ! { env -u GIT_DIR -u GIT_WORK_TREE git -C "$d" cat-file -e "HEAD:./$(basename "$_SCHEMA_FILE")" 2>/dev/null \
            && env -u GIT_DIR -u GIT_WORK_TREE git -C "$d" show "HEAD:./$(basename "$_SCHEMA_FILE")" | cmp -s - "$tmp"; }; then
    rm -f "$tmp"
    echo -e "\033[31m[astryx]\033[0m schema.sql differs from what git has committed (modified, staged or untracked): commit it first (prod carries only what git carries), or set ASTRYX_SCHEMA_DIRTY_OK=1 to apply anyway" >&2
    return 1
  fi
  sha=$(_sha256 "$tmp")
  psql_q -X -q -v ON_ERROR_STOP=1 < "$tmp" >/dev/null; rc=$?; rm -f "$tmp"
  # cog-rls slice 2: a provisioned org's DSN is org_<key>, which owns no core object. The apply is the provisioner's.
  [ "$rc" -eq 0 ] || { echo -e "\033[31m[astryx]\033[0m schema apply refused; if this org is provisioned (its DSN is org_<key>), apply as the provisioner: sudo venv/bin/python devtools/org_apply.py --all" >&2; return 1; }
  psql_q -X -q -v ON_ERROR_STOP=1 \
    -c "CREATE TABLE IF NOT EXISTS schema_applied (id int PRIMARY KEY CHECK (id = 1), sha text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())" \
    -c "INSERT INTO schema_applied (id, sha) VALUES (1, '$sha') ON CONFLICT (id) DO UPDATE SET sha = EXCLUDED.sha, applied_at = now()" >/dev/null; }
# <<< schema

# >>> geoschema (owner 10-10: "the design on github should match local"; steward #42345 F1)
# The `geo` database's design is src/astryx/sql/schema_geo.sql (DDL only; the location rows are personal tier and never in
# git). The check is cheap (every declared table exists); schema_parity's check.sh gate is the full judge. The act
# births the database zero-window if missing and refuses a file that isn't committed, like the schema node.
_chk_geoschema() { venv/bin/python -m astryx.pg.schema_parity present geo >/dev/null 2>&1 \
  && venv/bin/python -m astryx.pg.schema_parity readable geo >/dev/null 2>&1; }   # declared AND readable by every resident
_act_geoschema() { say "geo: applying src/astryx/sql/schema_geo.sql (the declared design of the geo database)"
  venv/bin/python -m astryx.pg.schema_parity apply geo >/dev/null; }
# <<< geoschema

# >>> harden (plan-4918 P0-a)
# No database this org administers grants PUBLIC CONNECT. Postgres's default lets EVERY role connect to every
# database, so a run-scoped role (branch_check's bc_*, a fixture's owner) could open prod; branch_check's P0-b
# refuses to run until this holds. The owner keeps CONNECT through its own ACL entry, which the REVOKE makes
# explicit. DOMAIN, shared by the check and the act so they can't disagree: connectable databases the DSN role
# administers (a member of datdba). A database on a shared server we can't REVOKE on is never ours to stall on.
# Names narrow it (the oracle hardens only its own scratch DBs); the reconciler passes none. Idempotent.
#
# DEPENDENTS (a3 #33510). On a server the human points us at, another app may reach one of these databases with
# its own login role through PUBLIC alone; the REVOKE would cut it on its next connect, attributed to nothing, and
# again on every ./init.sh. So a database with a DEPENDENT is HELD, never revoked: a LOGIN role that isn't a
# superuser, a member of the owner, or a run role (bc_*), and holds no explicit CONNECT (no ACL entry it's a member
# of). `harden` (interior) revokes the rest; `hardencut` (halt) stays RED while any is held, and the doctor names
# the roles and the GRANT that releases it. Once the human GRANTs explicitly, the role drops out on the next run.
_HARDEN_Q="SELECT datname FROM pg_database WHERE datallowconn AND pg_has_role(current_user, datdba, 'MEMBER')
  AND has_database_privilege('public', datname, 'CONNECT')
  AND (:'only' = '' OR datname = ANY(string_to_array(:'only', ',')))"
_HARDEN_CUT="SELECT d.datname, string_agg(r.rolname, ', ' ORDER BY r.rolname) AS cut
  FROM ($_HARDEN_Q) q JOIN pg_database d ON d.datname = q.datname
  JOIN pg_roles r ON r.rolcanlogin AND NOT r.rolsuper AND NOT pg_has_role(r.oid, d.datdba, 'MEMBER')
   AND r.rolname NOT LIKE 'bc\_%'
   AND NOT EXISTS (SELECT 1 FROM aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) x
                   WHERE x.privilege_type = 'CONNECT' AND x.grantee <> 0 AND pg_has_role(r.oid, x.grantee, 'MEMBER'))
  GROUP BY d.datname"
_HARDEN_FREE="SELECT datname FROM ($_HARDEN_Q) q WHERE datname NOT IN (SELECT datname FROM ($_HARDEN_CUT) c)"
_harden_psql() { psql_q -X -q -tA -F '|' -v ON_ERROR_STOP=1 -v only="$(IFS=,; echo "${*:2}")" <<< "$1"; }
_open_dbs() { _harden_psql "$_HARDEN_FREE ORDER BY 1;" "$@"; }             # revocable now
_cut_dbs() { _harden_psql "$_HARDEN_CUT ORDER BY 1;" "$@"; }               # held: "db|role, role"
_chk_harden() { local o; o=$(_open_dbs "$@") || return 1; [ -z "$o" ]; }     # psql failing is RED, never green
_chk_hardencut() { local o; o=$(_cut_dbs "$@") || return 1; [ -z "$o" ]; }
_act_harden() { say "revoking PUBLIC CONNECT on the org's databases (plan-4918 P0-a)"
  _harden_psql "SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', datname) FROM ($_HARDEN_FREE) f \gexec" \
    "$@" >/dev/null; }
# <<< harden

# people library 1a: social_relation's grants, the people_cleared / astryx_resident roles (resident NOLOGIN until
# 1b), and the private AGE database astryx_people, born zero-window. The check and the act are one module.
_chk_peoplegate() { venv/bin/python -m astryx.people.people_gate check; }
_act_peoplegate() { say "people gate: every resident reads the people library; PUBLIC doesn't (owner ruling 10-10)"
  venv/bin/python -m astryx.people.people_gate apply >/dev/null; }
# The derived graph databases, as social_age.DESIGN declares them (owner 10-10: "the design on github should match
# local"). ensure creates a missing database or extension, then rebuilds; the check is read-only.
_chk_derivedgraphs() { venv/bin/python src/astryx/memory/social_age.py check >/dev/null; }
_act_derivedgraphs() { say "derived graphs: astryx_social / astryx_people as social_age.DESIGN declares"
  venv/bin/python src/astryx/memory/social_age.py ensure >/dev/null; }

# >>> cli entry
# ONE `astryx` command: the Python CLI (src/astryx/cli.py), run by this checkout's venv. venv/bin/astryx is a small
# launcher written here, not `pip install -e .`: an editable install's .pth would put THIS checkout's src/ on the
# venv's path, so every worktree sharing the venv would import it (tests/test_identity_gate.py's foreign-copy RED).
# `python <root>/astryx.py` runs the root shim, whose __main__ is the CLI's (as `python -m astryx` from the root).
_CLI_MARK='# written by init.sh: the astryx CLI (src/astryx/cli.py) on this checkout'   # _link_path knows ours by it
_cli_entry() { printf '#!/bin/sh\n%s\nexec %s %s "$@"\n' "$_CLI_MARK" "'$PWD/venv/bin/python'" "'$PWD/astryx.py'"; }
_chk_cli() { [ -x venv/bin/astryx ] && [ "$(cat venv/bin/astryx)" = "$(_cli_entry)" ]; }
_act_cli() { _cli_entry > venv/bin/astryx && chmod 755 venv/bin/astryx; }
# <<< cli entry

# >>> dispatcher link
# The repo's `astryx` is a TRACKED symlink to the RELATIVE `venv/bin/astryx` (the CLI, above). Rewriting it to an
# absolute path dirtied the tree on every run and put a host path one `git add -A` away from a commit (seed #38930).
# Relative, and only when it doesn't already point there (the PATH link in ~/.local/bin stays absolute: it lives
# outside the repo). Only where a REAL init.sh sits in this directory, i.e. in the checkout itself.
_link_dispatcher() { [ -f init.sh ] && [ ! -L init.sh ] || return 0
  [ "$(readlink astryx 2>/dev/null)" = "venv/bin/astryx" ] || ln -sfn venv/bin/astryx astryx 2>/dev/null; }
# <<< dispatcher link

# >>> path link
# `astryx` on PATH: ~/.local/bin/astryx -> this checkout's CLI (venv/bin/astryx), but ONLY where nothing else owns the
# name. A pip/pipx install puts its own console script there (plan-10224 S3), never replaced. Written when absent, or
# re-pointed when it is a link this script wrote, judged by the TARGET's content, never its path (a foreign
# `pip install astryx` in another project's venv is also */venv/bin/astryx): a launcher carrying $_CLI_MARK (another
# checkout's), or an init.sh (the link before the CLI was the one command). Anything else is left alone. Needs the
# cli-entry block above (_CLI_MARK). Oracle: tests/test_init_path_link.py.
_link_path() { local bin="$HOME/.local/bin" want="$PWD/venv/bin/astryx" cur t
  mkdir -p "$bin" 2>/dev/null || return 0
  if [ -L "$bin/astryx" ]; then
    cur=$(readlink "$bin/astryx")
    case "$cur" in /*) t=$cur ;; *) t="$bin/$cur" ;; esac
    if [ "$cur" != "$want" ]; then
      # ours (an init.sh, or a launcher carrying the marker) or dead (its target is gone: nobody's live command)
      case "$cur" in */init.sh|init.sh) ;; *) [ ! -e "$t" ] || grep -qxF "$_CLI_MARK" "$t" 2>/dev/null || return 0 ;; esac
      rm -f "$bin/astryx"
    fi
  elif [ -e "$bin/astryx" ]; then
    return 0
  fi
  [ -L "$bin/astryx" ] || { ln -s "$want" "$bin/astryx" 2>/dev/null || return 0
                            say "linked: astryx → this checkout's CLI (astryx --help, from anywhere)"; }
  case ":$PATH:" in *":$bin:"*) ;; *)
    say "$bin isn't on your PATH: add  export PATH=\"\$HOME/.local/bin:\$PATH\"  to your shell's rc file (until then: ./astryx)" ;;
  esac; }
# <<< path link

_chk_venv() { [ -d venv ]; }
# uv when present (fast, modern), python3 -m venv otherwise — SAME venv/ layout either
# way, so every unit/hook path (venv/bin/python) is identical regardless of the creator.
_act_venv() { say "python venv"
  if command -v uv >/dev/null; then uv venv venv --seed >/dev/null
  else python3 -m venv venv; fi; }

_chk_deps() { venv/bin/python src/astryx/core/deps.py check $(active_dep_groups) >/dev/null 2>&1; }
_act_deps() { local g; g=$(active_dep_groups); say "python deps ($g)"
  if command -v uv >/dev/null; then
    uv pip install -q --python venv/bin/python $(venv/bin/python src/astryx/core/deps.py install-list $g)
  else
    venv/bin/pip -q install $(venv/bin/python src/astryx/core/deps.py install-list $g)
  fi; }

_chk_chan() { [ -d channel/node_modules ]; }
_act_chan() { say "npm ci (channel server)"; (cd channel && npm ci --no-fund --no-audit >/dev/null); }

_chk_obs() { [ -d observatory/web/dist ] && [ -d canvas/web/dist ]; }
_act_obs() { say "building the observatory (the public portal on :8090) and canvas (its /canvas/ front door)"
  (cd observatory/web && npm ci --no-fund --no-audit >/dev/null && npm run build >/dev/null)
  (cd canvas/web && npm ci --no-fund --no-audit >/dev/null && npm run build >/dev/null); }

_chk_obskey() { grep -q '^OBS_KEY=' .env 2>/dev/null; }
_act_obskey() { echo "OBS_KEY=$(head -c 24 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 20)" | env_add; }

# https (scripts/https.sh): once an org is on https its plain ports are loopback-only, so a stopped Caddy is an org nobody
# reaches. Doctor starts the container again (docker's own restart policy covers crashes and reboots; this covers a stop)
# 0 on, 1 off, 2 the front's settings can't be read: "couldn't tell" is red, never "off" (abstractor-1 80698)
_https_on() { local f="$PWD/.env"   # org-home: one org's checkout is its home; in a cog the front's settings are the cog's
  [ ! -e "${ASTRYX_COG_REGISTRY:-/etc/astryx/cog.json}" ] || f=$(venv/bin/python src/astryx/orgs.py front-env) || return 2
  [ "$(sed -n 's/^ASTRYX_BIND=//p' "$f" 2>/dev/null | head -1)" = 127.0.0.1 ] && [ -f var/https/Caddyfile ]; }
_chk_https() { local on=0; _https_on || on=$?
  [ "$on" = 1 ] || { [ "$on" = 0 ] && [ "$(docker inspect -f '{{.State.Running}}' astryx-caddy 2>/dev/null)" = true ]; }; }
_act_https() { local on=0; _https_on || on=$?
  [ "$on" != 2 ] || { say "https: this host's front settings can't be read (said above): whether https is on is unknown"; return 1; }
  say "https: starting astryx-caddy again (the org's https front)"
  docker start astryx-caddy >/dev/null 2>&1 || scripts/https.sh; }

_chk_ident() { grep -q '^ASTRYX_ORG=' .env 2>/dev/null && grep -q '^ASTRYX_SECRET_KEY=' .env 2>/dev/null \
  && grep -q '^ASTRYX_URL=' .env 2>/dev/null; }
_act_ident() { org_identity; }

# units: the precondition is SET EQUALITY with the derived set, not "some unit exists".
# `ls units/astryx-*.service` was satisfied by ANY one unit, so once units/ was non-empty
# this node could never go red again — and adding backup + restore-verify to
# nucleus/runners.conf generated nothing, while doctor (which DOES derive the full set,
# below) reported the drift and told you to "rerun ./init.sh to regenerate". Rerunning
# could not fix it: the reconciler skipped the node it was telling you to re-run.
# A check cannot cover what it cannot OBSERVE — this one derives the expected set exactly
# the way doctor does, into a throwaway dir, and diffs. Cheap (units() only writes files).
_chk_units() {
  local gen rc=1
  gen=$(mktemp -d) || return 1
  if UNITS_DIR="$gen" units >/dev/null 2>&1; then
    diff <(cd "$gen" && ls | sort) <(cd units 2>/dev/null && ls | sort) >/dev/null 2>&1 && rc=0
  fi
  rm -rf "$gen"
  return "$rc"
}
_act_units() { units; }

_chk_law() { [ -f local.md ]; }
_act_law() { cp local.template.md local.md; say "created local.md from the template: your org's law (the seed drafts it with you)"; }

# login: NOT-actuatable boundary — the terminal observable is an AUTHENTICATED call
# succeeding (not reachability). A human logs in; halt-report, converge around it.
# env -u ASTRYX_AGENT: the probe's claude runs the Stop hook (hooks/step.py), which with an inherited agent name
# wrote a fake 'reply with exactly: ok' turn + steps to prod under the caller's name (a2 #53059); unnamed, it writes nothing.
# Green is rc 0 AND an answer: logged out, claude -p prints "Not logged in · Please run /login" on STDOUT and exits 1.
_chk_login() { local o; o=$(printf 'reply with exactly: ok' | env -u ASTRYX_AGENT timeout 30 claude -p --model haiku \
  --strict-mcp-config --tools "" 2>/dev/null) && [ -n "$o" ]; }

# >>> aruninit
# astryx's settings in the runtime's own config (arun.env, through `arun init`): the org's homes among the roots an
# agent's workspace may lie under (other orgs' roots kept: the runtime is the host's), and the hub's address. A hub the
# runtime has configured (environment or arun.env: arun_cfg) is kept; unconfigured (arun's DEFAULT) the hub moves to
# astryx's declared one, src/astryx/core/arun.py HUB_DEFAULT, because arun's default port is astryx's growbot port.
_astryx_hub() { venv/bin/python -c 'from urllib.parse import urlsplit; from astryx.core.arun import HUB_DEFAULT; print(urlsplit(HUB_DEFAULT).netloc)'; }
_chk_aruninit() { arun_cfg ARUN_HUB >/dev/null || return 1
  case ":$(arun_cfg ARUN_WORKSPACE_ROOTS):" in *":$PWD/homes:"*) ;; *) return 1 ;; esac; }
_act_aruninit() { local roots hub rc=0; arun_src ARUN_HUB >/dev/null || rc=$?
  [ "$rc" != 2 ] || { say "arun init: the runtime does not answer \`arun config\` (not installed, or older than 1.7.1)"; return 1; }
  roots=$(arun_cfg ARUN_WORKSPACE_ROOTS || true)
  hub=$(arun_cfg ARUN_HUB) || hub=$(_astryx_hub) || return 1
  mkdir -p homes; say "arun init: the org's homes ($PWD/homes) as a workspace root, the hub at $hub"
  _arun init --hub "$hub" --workspace-roots "${roots:+$roots:}$PWD/homes" >/dev/null; }
# <<< aruninit

# astryx's part of the runtime: two client tokens (the bridge's and the ears'), and the hub's address, into .env
_chk_aruntok() { grep -q '^ARUN_CLIENT_TOKEN=.' .env 2>/dev/null && grep -q '^ARUN_EAR_TOKEN=.' .env 2>/dev/null; }
_act_aruntok() { local t hub; say "arun: astryx's client tokens (the bridge's and the ears'), into .env"
  grep -q '^ARUN_CLIENT_TOKEN=.' .env || { t=$(_arun client astryx astryx) && [ -n "$t" ] && echo "ARUN_CLIENT_TOKEN=$t" | env_add; }
  grep -q '^ARUN_EAR_TOKEN=.' .env || { t=$(_arun client astryx astryx-ear) && [ -n "$t" ] && echo "ARUN_EAR_TOKEN=$t" | env_add; }
  # the hub is where the runtime is configured to listen (aruninit configures it): a configured ARUN_HUB_URL, else
  # arun's URL on the configured hub. Never arun's default (8470 is astryx's growbot port): unconfigured, nothing is written
  grep -q '^ARUN_HUB_URL=' .env || { hub=$(arun_cfg ARUN_HUB_URL) || { hub=$(arun_cfg ARUN_HUB) && hub="http://$hub/mcp"; }
    [ -n "$hub" ] && echo "ARUN_HUB_URL=$hub" | env_add; } || true; }

# seed: interior but NON-PERSISTENT (the body can crash) → re-checked & re-spawned every
# pass. spawn.sh is idempotent (has-session guard), so re-actuation is safe.
# A session is not a body: a claude that exits (logged out, at first boot) leaves its shell in the pane, which read as
# "the seed is up" and was never started again. The body is a claude process under the pane (launch_flags' reader).
_seed_shell_only() { local p; p=$(tmux display -p -t "=ax-seed:" '#{pane_pid}' 2>/dev/null) || return 1
  venv/bin/python -c 'import sys; from astryx.core.launch_flags import claude_argv; sys.exit(claude_argv(int(sys.argv[1])) is not None)' "$p"; }
_chk_seed() { tmux has-session -t "=ax-seed" 2>/dev/null && ! _seed_shell_only; }
_act_seed() {
  if _seed_shell_only; then say "the seed's pane holds no claude (it exited); starting it again"; tmux kill-session -t "=ax-seed"; fi
  say "spawning the seed"; scripts/spawn.sh seed >/dev/null; }

# initial prompt DELIVERED ON THE WIRE (a messages row → the doorbell), never send-keys.
_chk_prompt() { [ "$(psql_q -tAc "SELECT count(*) FROM messages WHERE to_agent='seed' AND from_agent='owner'" 2>/dev/null | tr -d '[:space:]')" != "0" ]; }
_act_prompt() { psql_q -c "INSERT INTO messages (from_agent,to_agent,intent,body) VALUES ('owner','seed','task','You have just been initialized and a new owner is here. Read onboard.md beside your charter and onboard them.')" >/dev/null; }

# pre-push privacy hook: ACTUATABLE + NON-PERSISTENT (.git/hooks isn't version-controlled,
# so a re-clone/reset drops it and privacy_gate reverts to running nowhere). Install it
# IDEMPOTENTLY from the TRACKED template (hooks/pre-push): re-entrant, install-if-missing-
# or-different (cmp byte-match), no-op if present-and-matching. Gives a fresh clone the
# privacy floor by DEFAULT. Same-uid DETECTION (--no-verify-bypassable, local) — NOT
# prevention; off-uid CI on workflow scope is the ceiling.
_chk_prehook() {
  [ -d .git ] || return 0        # not a git checkout (tarball deploy) → no hook to install
  [ -f .git/hooks/pre-push ] && [ -x .git/hooks/pre-push ] && cmp -s hooks/pre-push .git/hooks/pre-push \
    && [ -f .git/hooks/pre-commit ] && [ -x .git/hooks/pre-commit ] && cmp -s hooks/pre-commit .git/hooks/pre-commit
}
_act_prehook() {
  [ -d .git ] || return 0
  mkdir -p .git/hooks
  cp hooks/pre-push   .git/hooks/pre-push   && chmod +x .git/hooks/pre-push
  # pre-commit: auto-regenerates mcp/manifest.json when a server/registry is staged, so the
  # tool registry self-heals instead of drifting until someone runs scan.py by hand.
  cp hooks/pre-commit .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
}

# >>> trigger state
# "Is trigger N installed?" has ONE answer, src/astryx/core/trigger_names.py (plan-9853): the PULSE's registration semantics (a
# file's import closure, by NAME, under any agent and any filename, so an owner's copy named differently counts), minus
# the trigger tool's tombstones, with a LEGACY row (a python row no file defines) and anything it can't read statically
# reading DEFERRED. A node installs ONLY on absent. Deferred is never installed and never silent: doctor names it every
# run. An unreadable answer is not "absent" either: no install. `./init.sh --reinstall N` is the owner's override.
_trigger_state() { venv/bin/python -m astryx.core.trigger_names state "$1" --target seed; }
_trigger_chk() {
  local s; s=$(_trigger_state "$1" 2>/dev/null); s=${s%% *}
  [ "${_REINSTALL:-}" = "$1" ] && [ "$s" = deferred ] && return 1     # the owner chose: install it
  [ "$s" != absent ]
}
# <<< trigger state

# context-compact: a fresh org gets context hygiene from day one — a thin shim under the
# seed's triggers imports the TRACKED reference (src/astryx/pulse/shipped_triggers/), so the logic
# has one writer and `git pull` updates it. DEFERENTIAL: in a grown org agents author
# their own triggers, so if ANY agent already owns a context_compact the installer stands
# down (a duplicated actuator would double-send /compact — the cross-agent dedup law). "Owns" is by trigger NAME, any
# filename (_trigger_chk), and a retired one stays retired.
_chk_ccompact() { _trigger_chk context_compact; }
_act_ccompact() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write context_compact triggers/seed   # one source (shims.py)
  say "installed context-compact trigger (seed) — /compact for any session past 80% of its window"
}

# pr-review: the review half of the shipped self-healing loop (medic proposes via PR,
# a reviewer accepts/rejects — never the same mind). Installed under seed at founding;
# a grown org moves the seat (ours: steward). Deferential like ccompact: any existing
# pr_review stands the installer down.
_chk_prreview() { _trigger_chk pr_review; }
_act_prreview() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write pr_review triggers/seed   # one source (shims.py)
  say "installed pr-review trigger (seed) — open PRs / medic branches wake the reviewer"
}

# model cache: ACTUATABLE + NON-PERSISTENT (org prefetches; the OS can evict). Gated on
# media (a voice channel present) — prefetched UNDER the reconciler at init OR at later
# channel-enablement, IDENTICALLY, never on the message path (transcribe.py uses
# local_files_only=True, so it never fetches at runtime — the runtime-silent path the
# design forbids). Re-checked every pass → re-fetched if evicted. Needs the media deps.
_chk_model() {
  grep -q ' media ' <<<" $(active_dep_groups) " || return 0   # no voice channel → nothing to cache
  venv/bin/python -c 'from faster_whisper import WhisperModel; WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)' 2>/dev/null \
    && venv/bin/python -c 'import hashlib, sys; from astryx.hearing import voiceprint as v; sys.exit(0 if v.MODEL.is_file() and hashlib.sha256(v.MODEL.read_bytes()).hexdigest() == v.MODEL_SHA else 1)' 2>/dev/null \
    && venv/bin/python -c 'import hashlib, sys; from astryx.hearing import wake as w; sys.exit(0 if all((w.DIR / f).is_file() and hashlib.sha256((w.DIR / f).read_bytes()).hexdigest() == h for f, h in w.FILES.items()) else 1)' 2>/dev/null; }
_act_model() {
  say "prefetching the transcription model (once, under the reconciler — never on the message path)"
  venv/bin/python -c 'from faster_whisper import WhisperModel; WhisperModel("small", device="cpu", compute_type="int8")' >/dev/null 2>&1
  venv/bin/python -m astryx.hearing.voiceprint fetch >/dev/null 2>&1      # the Room's speaker model (sha-pinned)
  venv/bin/python -m astryx.hearing.wake fetch >/dev/null 2>&1; }         # the Room's wake word (sha-pinned)

# android (plan-8675): an OPT-IN phone for the agents (ANDROID_ENABLED=1). Off, or no KVM → nothing to do (green; doctor
# says which). The SDK licence is the operator's act, so it's a HALT node (yours to resolve) and never stalls the rest;
# android_setup.sh installs exact pinned archives, checksum-verified, user-locally (no Java, no sudo).
_android_rc() { local rc=0; scripts/android_setup.sh check >/dev/null 2>&1 || rc=$?; echo "$rc"; }
_chk_androidlic() { [ "$(_android_rc)" != 3 ]; }
_act_androidlic() { return 1; }
_chk_android() { case "$(_android_rc)" in 0|77|3) return 0 ;; *) return 1 ;; esac; }
_act_android() { say "android: installing the pinned SDK packages and the phone (ANDROID_ENABLED=1)"
  scripts/android_setup.sh install || true; }

# >>> phone sweep install
# phone_resume_sweep (plan-8675 S2, a3 C2): the detector for a phone RESUME near an agent's act on the owner's laptop
# ships as a reference trigger; this installs its live shim, but only where the org OPTED IN to phones
# (ANDROID_ENABLED=1). Deferential like ccompact: if any agent already owns a phone_resume_sweep, it stands down.
# The SAME source order as scripts/android_setup.sh (process env first, then .env): an org that opts in by env gets the
# detector with its phones, never the phones alone (a4 #48950 note 1: the other order fails open for a detector).
_android_on() { [ "${ANDROID_ENABLED:-$(grep -m1 '^ANDROID_ENABLED=' .env 2>/dev/null | cut -d= -f2-)}" = 1 ]; }
_chk_phonesweep() { _android_on || return 0; _trigger_chk phone_resume_sweep; }
_act_phonesweep() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write phone_resume_sweep triggers/seed   # one source (shims.py)
  say "installed the phone resume sweep (seed): flags a phone resume near an agent's act on your laptop"
}
# <<< phone sweep install

# >>> windows idle install
# windows_idle_stop (plan-8675 C5): stops an agent-STARTED Windows VM nobody has used for HANDS_WINDOWS_IDLE_S and frees
# the vm-slot. Installed only where this host HAS a Windows container (WINDOWS_CONTAINER, default `windows`), and
# deferentially: any agent already owning a windows_idle_stop stands it down.
_windows_here() { command -v docker >/dev/null 2>&1 && docker inspect "${WINDOWS_CONTAINER:-windows}" >/dev/null 2>&1; }
_chk_winidle() { _windows_here || return 0; _trigger_chk windows_idle_stop; }
_act_winidle() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write windows_idle_stop triggers/seed   # one source (shims.py)
  say "installed the Windows idle stop (seed): an agent-started Windows VM stops after HANDS_WINDOWS_IDLE_S idle"
}
# <<< windows idle install
# agent_heal (owner 10-12: "restart should be smooth and preferably automatic"): every minute, a resident whose tmux body
# died is respawned (crash-loop guarded) — the actuator behind agent_dark's alarm. Every org gets it; deferential like
# ccompact: any agent already owning an agent_heal stands the installer down.
_chk_agentheal() { _trigger_chk agent_heal; }
_act_agentheal() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write agent_heal triggers/seed   # one source (shims.py)
  say "installed agent heal (seed): a resident whose body dies is respawned within a minute"
}
# >>> org backup install
# org_backup (seed #61526): the org's daily dump and weekly restore-verify as pulse triggers (run_backup,
# run_restore_verify; the shipped module launches scripts/backup.sh and restore_verify.sh for its estate). A fresh one-org
# install otherwise schedules NO backup at all. Deferential by NAME, either one: an org owning run_backup or
# run_restore_verify under any agent (ours: triggers/steward/org_runners.py) stands the installer down, so it never gets a
# second. `--reinstall run_backup` (or run_restore_verify) is the owner's exit from a deferral, for the pair.
_chk_orgbackup() {
  case "${_REINSTALL:-}" in
    run_backup|run_restore_verify)
      _REINSTALL=run_backup _trigger_chk run_backup || _REINSTALL=run_restore_verify _trigger_chk run_restore_verify ;;
    *) _trigger_chk run_backup || _trigger_chk run_restore_verify ;;
  esac
}
_act_orgbackup() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write org_backup triggers/seed   # one source (shims.py)
  say "installed the org backup (seed): a daily dump into backups/ and a weekly restore-verify, alarmed when stale"
}
# <<< org backup install
# upstream_prs (goal 10224 S6, owner 10-14): in the org that IS the upstream astryx repo, each outside PR (new, or a new
# head) reaches medic once, its body fenced as DATA. Gated: origin == ASTRYX_UPSTREAM and ASTRYX_UPSTREAM_ROLE=upstream
# (env or .env; a plain clone has the same origin, so the role is the owner's declaration). Deferential like ccompact.
_upstream_here() { venv/bin/python -m astryx.core.upstream_pr --is-upstream >/dev/null 2>&1; }
_chk_upstreamprs() { _upstream_here || return 0; _trigger_chk upstream_prs; }
_act_upstreamprs() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write upstream_prs triggers/seed   # one source (shims.py)
  say "installed the upstream PR watch (seed): each outside PR to this repo reaches medic for triage"
}

# influence_nightly (owner 11-15: the floor's influence graph was empty on every org, because nothing scheduled
# influence/shell.py compute): every org gets it; deferential like ccompact.
_chk_influence() { _trigger_chk influence_nightly; }
_act_influence() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write influence_nightly triggers/seed   # one source (shims.py)
  say "installed the influence nightly (seed): the influence graph is computed daily, so the floor can draw it"
}

# usage_idle (medic 12485: an idle org read no limits, and the 00:55 wake was held nine hours by a stale 98%): every
# org gets it; deferential like ccompact.
_chk_usageidle() { _trigger_chk usage_idle; }
_act_usageidle() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write usage_idle triggers/seed   # one source (shims.py)
  say "installed the idle usage reading (seed): each login's limits are read when no turn has, so energy is never stale"
}
# connection_sweep (identity-channels P3): ends an agent's connect() connection when no one wrote for its idle time
_chk_connsweep() { _trigger_chk connection_sweep; }
_act_connsweep() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write connection_sweep triggers/seed   # one source (shims.py)
  say "installed the connection sweep (seed): a connection no one wrote in for its idle time ends, and its agent is told"
}

# late_failure_notice: tells an agent when a message it sent failed after its send stopped waiting ("still in flight")
_chk_latefail() { _trigger_chk late_failure_notice; }
_act_latefail() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write late_failure_notice triggers/seed   # one source (shims.py)
  say "installed the late failure notice (seed): an agent hears when a message it sent fails after its send stopped waiting"
}

# the host's own alarms: a filling disk, a timer that stopped (2026-08-30: both, unseen, six days dead), a signed-out channel
_chk_diskfilling() { _trigger_chk disk_filling; }
_act_diskfilling() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write disk_filling triggers/seed   # one source (shims.py)
  say "installed the disk watch (seed): it says when the disk passes 80, 90 and 95%"
}
_chk_timersfailing() { _trigger_chk timers_failing; }
_act_timersfailing() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write timers_failing triggers/seed   # one source (shims.py)
  say "installed the timer watch (seed): it names a host timer that stopped doing its work"
}
_chk_chanunlinked() { _trigger_chk channel_unlinked; }
_act_chanunlinked() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write channel_unlinked triggers/seed   # one source (shims.py)
  say "installed the channel watch (seed): the owner hears on his other channels when one is signed out"
}
_chk_chanparity() { _trigger_chk channel_parity; }
_act_chanparity() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write channel_parity triggers/seed   # one source (shims.py)
  say "installed the channel parity (seed): a message lost between a channel and the wire is named"
}
_chk_pluginwatch() { _trigger_chk plugin_unexplained; }
_act_pluginwatch() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write plugin_unexplained triggers/seed   # one source (shims.py)
  say "installed the plugin watch (seed): a plugin call nothing explains is named"
}
_chk_loginending() { _trigger_chk login_ending; }
_act_loginending() {
  mkdir -p triggers/seed
  venv/bin/python -m astryx.pulse.shipped_triggers.shims write login_ending triggers/seed   # one source (shims.py)
  say "installed the login watch (seed): the owner hears before the agents' Claude login ends"
}

# the precondition DAG, in dependency order (top depends on nothing).  name|class
RECONCILE_NODES=(
  "runtime|interior" "pg|interior" "pgready|wait" "schema|interior" "harden|interior" "hardencut|halt" "venv|interior" "deps|interior" "cli|interior"
  "peoplegate|interior" "derivedgraphs|interior" "geoschema|interior" "model|interior" "chan|interior" "obs|interior" "obskey|interior" "https|interior" "ident|interior"
  "aruninit|interior" "aruntok|interior"
  "units|interior" "law|interior" "prehook|interior" "ccompact|interior" "prreview|interior" "androidlic|halt"
  "android|interior" "phonesweep|interior" "winidle|interior" "agentheal|interior" "orgbackup|interior" "influence|interior" "usageidle|interior" "connsweep|interior" "latefail|interior" "diskfilling|interior" "timersfailing|interior" "chanunlinked|interior" "chanparity|interior" "pluginwatch|interior" "loginending|interior" "upstreamprs|interior" "login|halt"
  "seed|interior:login" "prompt|interior")

# >>> trigger reinstall
# The shipped triggers init.sh installs, name|node. `./init.sh --reinstall N` is the owner's exit from a DEFERRED name
# (doctor says when): it clears seed's tombstone for N (a creator of (seed, N) erases it, a3 BC-2) and installs N unless
# it is installed already or this host doesn't use it (the node's own gate).
TRIGGER_NODES=("context_compact|ccompact" "pr_review|prreview" "phone_resume_sweep|phonesweep" "windows_idle_stop|winidle" "agent_heal|agentheal" "run_backup|orgbackup" "run_restore_verify|orgbackup" "influence_nightly|influence" "usage_idle|usageidle" "connection_sweep|connsweep" "late_failure_notice|latefail" "disk_filling|diskfilling" "timers_failing|timersfailing" "channel_unlinked|chanunlinked" "channel_parity|chanparity" "plugin_unexplained|pluginwatch" "login_ending|loginending" "upstream_prs|upstreamprs")
# A node shared by several names (orgbackup: run_backup and run_restore_verify) stands down when ANY of them is not
# absent. "<name> <state…>" of the first such OTHER name of node $2, else rc 1 (a2 #61535: an absent name standing down
# for its sibling is not "not used on this host", and doctor must not read green for it).
_trigger_sibling() {
  local n=$1 node=$2 e s
  for e in "${TRIGGER_NODES[@]}"; do
    [ "${e##*|}" = "$node" ] && [ "${e%%|*}" != "$n" ] || continue
    s=$(_trigger_state "${e%%|*}" 2>/dev/null)
    [ "${s%% *}" != absent ] && { echo "${e%%|*} ${s}"; return 0; }
  done
  return 1
}
reinstall_trigger() {
  local n=$1 node="" e st sib
  for e in "${TRIGGER_NODES[@]}"; do [ "${e%%|*}" = "$n" ] && node=${e##*|}; done
  [ -n "$node" ] || die "--reinstall: '$n' is not a trigger init.sh installs (one of: ${TRIGGER_NODES[*]%%|*})"
  # the node's every name: one shim registers them all, so the owner's reinstall of one is of the pair (a2 #61535)
  for e in "${TRIGGER_NODES[@]}"; do [ "${e##*|}" = "$node" ] && rm -f "triggers/seed/.retired/${e%%|*}"; done
  if _REINSTALL=$n _chk_"$node"; then
    st=$(_trigger_state "$n" 2>&1)
    case "$st" in
      absent*) if sib=$(_trigger_sibling "$n" "$node"); then
                 say "$n: nothing installed: ${sib%% *} (the $node node's other name) is ${sib#* }, and one shim registers both"
               else say "$n: this host doesn't use it (the $node node's gate is off); nothing installed"; fi ;;
      *)       say "$n: nothing installed — ${st}" ;;
    esac
    return 0
  fi
  _act_"$node"
  say "$n: $(_trigger_state "$n" 2>&1)"
}
# <<< trigger reinstall

reconcile() {
  local maxpass=4 pass=0
  while :; do
    pass=$((pass + 1))
    local total=$((${#RECONCILE_NODES[@]} + 1)) green=1   # +1: tools, asserted below
    local interior_red=0 acted=0 boundary_red=""
    for entry in "${RECONCILE_NODES[@]}"; do
      local name=${entry%%|*} class=${entry##*|} after=""
      [[ $class == *:* ]] && { after=${class#*:}; class=${class%%:*}; }   # class:<node> = acts only once <node> is green
      if _chk_"$name" >/dev/null 2>&1; then green=$((green + 1)); continue; fi
      if [ -n "$after" ] && [[ " $boundary_red " == *" $after "* ]]; then boundary_red="$boundary_red $name(waits-on-$after)"; continue; fi
      case "$class" in
        interior)
          _act_"$name" || true
          if _chk_"$name" >/dev/null 2>&1; then green=$((green + 1)); acted=$((acted + 1))
          else interior_red=$((interior_red + 1)); fi ;;
        wait)
          local w=0
          until _chk_"$name" >/dev/null 2>&1 || [ "$w" -ge 60 ]; do w=$((w + 1)); sleep 2; done
          if _chk_"$name" >/dev/null 2>&1; then green=$((green + 1))
          else boundary_red="$boundary_red $name(transient-timeout)"; fi ;;
        halt) boundary_red="$boundary_red $name" ;;
      esac
    done
    say "reconcile pass $pass — $green/$total green"
    RECONCILE_BOUNDARY=$boundary_red
    if [ "$interior_red" -eq 0 ]; then
      [ -n "$boundary_red" ] && say "boundary (yours to resolve — the org can't drive these):$boundary_red"
      return 0
    fi
    if [ "$acted" -eq 0 ] || [ "$pass" -ge "$maxpass" ]; then
      say "setup stalled (interior nodes not converging) — see ./init.sh doctor"; return 1
    fi
  done
}

# ── maintainer referral — TRANSPARENT + OPT-IN + STATIC, never silent/baked-in ──
# local.md forbids growth-hacks / deception / anything that embarrasses Umair; a hidden
# monetization in an OSS installer is that exact line. So three guards, all asserted in
# CI (devtools/referral_guard.sh): shown ONLY interactively (a non-TTY default/CI/headless
# run never reaches it), default No, and the id below is a STATIC LITERAL — never fetched
# or env-templated, so the audited source IS the runtime value. Empty = OFF (the default);
# the maintainer opts IN by setting their own static referral code here.
REFERRAL_ID=""
referral_optin() {
  [ -t 0 ] || return 0              # not a TTY → default/non-interactive → NEVER prompt
  [ -n "$REFERRAL_ID" ] || return 0 # no code set → nothing to offer
  echo
  say "astryx is free & open-source. If you're creating a NEW Claude subscription you may"
  say "use the maintainer's referral — it credits the maintainer, costs you nothing, and is"
  say "entirely optional (the only monetization, opt-in by design)."
  printf '\033[36m[astryx]\033[0m   show the referral link? [y/N] '
  read -r _ans
  case "$_ans" in
    y|Y|yes|YES) say "  referral: https://claude.ai/referral/$REFERRAL_ID — thank you for supporting astryx." ;;
    *) say "  skipped — no referral." ;;
  esac
}

setup() {
  # tools are the hard halt-boundary: nothing converges without them.
  _chk_tools || die "not on PATH:$(_missing_tools) (need Claude Code>=2.1, node>=20, python3, tmux, and docker OR psql). ./init.sh doctor names each one's install line; a tool just installed in ~/.local/bin needs a new shell"
  reconcile || true
  # terminal green-gate: the doctor is the single source of truth for "done".
  echo; say "— doctor (the terminal green-gate) —"; "$0" doctor || true
  # PEOPLE BOOTSTRAP — generic, opt-in, and skipped silently when no channel is connected.
  # A new org's People lens is empty until something has read a channel, which reads as a
  # broken feature rather than an unstarted one. This does the first pass so the graph
  # exists on day one; seed's nightly people_sweep keeps it current thereafter.
  #
  # NOTE ON THE INTERMEDIATE FILES: there are none. Chat samples stream from the channel to
  # the classifier in memory and are never written to disk, so there is no transcript to
  # delete afterwards. Write-then-delete is the weaker design — a deleted file is
  # recoverable, can be captured by a backup that runs mid-pass, and lives in the page cache
  # meanwhile. A file never written has none of those problems. What lands on disk is
  # tier/personas.json: relationship LABELS, no message content.
  if [ -n "${WA_CLI:-}" ] && venv/bin/python -c "import sys" 2>/dev/null; then
    say "building the people graph from your connected channels (first pass)"
    venv/bin/python src/astryx/people/people.py  >/dev/null 2>&1 || true
    venv/bin/python src/astryx/people/persona.py >/dev/null 2>&1 || true
    # The labelling pass costs model calls, so it is bounded here and left for the nightly
    # sweep to extend. Failure is non-fatal: an unlabelled graph is still a useful graph.
    venv/bin/python src/astryx/people/persona_llm.py 25 >/dev/null 2>&1 || true
    say "people graph built — open the observatory Memory tab, People lens"
  fi
  referral_optin       # opt-in, interactive-only (see the function's CI-asserted guards)
  # `astryx` from anywhere — link the one dispatcher onto PATH (no file clutter, one surface).
  _link_dispatcher
  _link_path
  # NEXT STEPS: the ONE place a fresh owner reads what to do now (`astryx init` prints nothing after it; the seed's
  # onboard.md picks up from step 2). Unit NAMES derive from the generated units/ (never a hardcoded subset); install
  # by COPY to /etc (deploy.sh units), never a symlink into /home.
  local inst rt="" ru="${ARUN_HOME:-$HOME/.arun}/arun.service"
  inst=$(_enable_list units $(ls units 2>/dev/null))
  # the bridge (astryx-arun) talks to the runtime's hub: the runtime's own unit (arun init wrote it) goes in the same line
  # only a unit that names a non-root account (arun <=1.7.1 wrote none, and systemd then runs it as root)
  if [ -f units/astryx-arun.service ] && [ -f "$ru" ] && ! systemctl is-active --quiet arun 2>/dev/null; then
    if _runit_ok "$ru"; then rt="sudo install -m 644 $ru /etc/systemd/system/arun.service && "; inst=" arun.service$inst"
    else say "the runtime's unit ($ru) names no account (it would run as root): regenerate it with arun init (>=1.7.2)"; fi; fi
  echo; say "next:"
  say "  1. install the services (sudo, once; residents.service brings every agent back after a reboot):"
  say "       ${rt}sudo $PWD/scripts/deploy.sh units${inst:+ && sudo systemctl enable --now$inst}"
  if [[ " ${RECONCILE_BOUNDARY:-} " == *" login "* ]]; then
    say "  2. log in to Claude Code (yours: a human logs in once): run  claude  , follow /login, then quit it (/exit);"
    say "     then ./init.sh again (in $PWD): it starts the seed, which onboards you"
  elif _chk_seed; then
    say "  2. talk to the seed, which onboards you (your law, agents, channels, network, first goals):"
    say "       tmux attach -t ax-seed        # detach: Ctrl-b d"
  else
    say "  2. the seed isn't up yet: fix the ✗ lines above, then run ./init.sh again (it resumes where it stopped)"
  fi
  # >>> obs key: OBS_KEY is a CREDENTIAL: copied to the clipboard, never printed (stdout reaches logs and agent
  # contexts, seed #43278). tests/test_deploy_build.sh runs this block with a sentinel key.
  local key copied=""
  key=$(grep '^OBS_KEY=' .env 2>/dev/null | cut -d= -f2-)
  if   command -v wl-copy >/dev/null 2>&1; then printf '%s' "$key" | wl-copy 2>/dev/null && copied=1
  elif command -v xclip   >/dev/null 2>&1; then printf '%s' "$key" | xclip -selection clipboard 2>/dev/null && copied=1
  elif command -v pbcopy  >/dev/null 2>&1; then printf '%s' "$key" | pbcopy 2>/dev/null && copied=1; fi
  local web dom; dom=$(grep '^ASTRYX_DOMAIN=' .env 2>/dev/null | cut -d= -f2-)
  if [ -n "$dom" ]; then web="https://$dom"; elif _https_on 2>/dev/null; then web="https://localhost"; fi
  if [ -n "$web" ]; then
    say "  3. the observatory: $web/?key=<OBS_KEY>   (OBS_KEY in .env is a credential${copied:+; copied to your clipboard})"
  else
    say "  3. the observatory: http://localhost:8090/?key=<OBS_KEY>   (OBS_KEY in .env is a credential${copied:+; copied to your clipboard})"
    say "     on a server: ./init.sh https [domain] puts it, and federation, on https"
  fi
  # <<< obs key
  local ax=astryx; command -v astryx >/dev/null 2>&1 || ax=./astryx      # no ~/.local/bin on PATH: the repo's link
  say "  any time: $ax doctor (a fix for every ✗) · $ax status · $ax wall (watch the org think) · $ax --help"
}

# >>> org-serving: doctor serves ANY org of the cog (S7b): its estate reads are its HOME's ($ORGH), judged as a serving file's
if [ "${1:-}" = "doctor" ]; then
  # A DIAGNOSTIC MUST COMPLETE. Every check below is explicitly guarded (ok/bad + FAIL),
  # so errexit buys no safety here — it only TRUNCATES the report: a bare `x=$(ls … | head)`
  # or `for s in $(tmux ls …)` returns nonzero on a FRESH CLONE (no backups/, no .env, no
  # tmux server) and, under `set -eo pipefail`, aborted doctor mid-run at rc=2 — silently
  # hiding every check after it. The maintainer never saw it (their box has those files).
  # A doctor that stops early is the worst not-run: it reports nothing past the crash.
  set +e +o pipefail
  # in a cog (S7): `tmux` is the org's server (org_tmux.sh, from ASTRYX_HOME: the primary's named default socket, another
  # org's -L ax-<org>), never an inherited $TMUX's
  if [ -n "${DOCTOR_COG:-}" ]; then ROOT="$PWD"; . scripts/org_tmux.sh; fi
  # whose ESTATE (S7b): one org and the cog's primary, this checkout ($ORGH/x is x, by identity); another org of the cog,
  # its HOME. Only the estate moves (.env, local.md, bridges/, backups/): the code it runs is this checkout's.
  ORGH=${DOCTOR_ORGH:-$PWD}
  # the remedy that serves THIS org: ./init.sh reconciles one org's checkout (and the cog's primary); another org of the
  # cog is reconciled by cog_add_org (plan-10224 add-org-parity), which init.sh never is for it
  _fix="./init.sh"; [ -n "${DOCTOR_ORGH:-}" ] && _fix="venv/bin/python devtools/cog_add_org.py --reconcile $DOCTOR_ORG"
  dsn() { grep '^ASTRYX_DSN=' "$ORGH/.env" 2>/dev/null | cut -d= -f2-; }   # psql_q's (schema, harden): the org's DSN
  # a unit name list (stdin) → this org's units only. One org: all of them. In a cog, units/ and systemd hold every org's
  # @<org> files and the cog's own (the gateway, the front), which no org's derivation emits: the primary's are its
  # plain files, another org's its @<org> files (seed #61017 (a), for disk and systemd alike)
  _mine() { if [ -z "${DOCTOR_COG:-}" ]; then cat
            elif [ -z "${DOCTOR_ORGH:-}" ]; then grep -v '@' | grep -vE "^(${_cogstems:-^$})\."
            else grep -F "@$DOCTOR_ORG."; fi; }
  ok() { echo -e "  \033[32m✓\033[0m $*"; }
  bad() { echo -e "  \033[31m✗\033[0m $*"; FAIL=1; }
  warn() { echo -e "  \033[33m○\033[0m $*"; }
  FAIL=""
  # install hint per platform
  if command -v pacman >/dev/null; then PKG="sudo pacman -S"
  elif command -v apt >/dev/null; then PKG="sudo apt install"
  elif command -v brew >/dev/null; then PKG="brew install"
  else PKG="your package manager:"; fi
  # the package that holds each tool (node is `nodejs` everywhere but brew); docker from Docker's own script
  _nodepkg=nodejs; [ "$PKG" = "brew install" ] && _nodepkg=node
  command -v node >/dev/null && ok "node" || bad "node missing (need 20+) — $PKG $_nodepkg"
  for c in python3 tmux; do command -v "$c" >/dev/null && ok "$c" || bad "$c missing — $PKG $c"; done
  command -v docker >/dev/null && ok "docker" || bad "docker missing — curl -fsSL https://get.docker.com | sudo sh"
  command -v psql >/dev/null && ok "psql" || warn "psql not installed (optional: init.sh uses the postgres container's own)"
  # the runtime astryx is a client of: the pinned arun, its own doctor green (its server, database, harnesses, ports)
  if [ "$(_arun --version 2>/dev/null)" != "arun ${ARUN_VERSION#v}" ]; then
    bad "the runtime: arun ${ARUN_VERSION#v} is not installed ($(_arun --version 2>/dev/null || echo none)) — $_fix installs it"
  elif _arun doctor >/dev/null 2>&1; then ok "the runtime: arun ${ARUN_VERSION#v}, its doctor green"
  else bad "the runtime: arun ${ARUN_VERSION#v}, but \`arun doctor\` is red — run it and fix what it names"; fi
  command -v claude >/dev/null && ok "claude ($(claude --version 2>/dev/null | head -c 20))" \
    || bad "claude missing — curl -fsSL https://claude.ai/install.sh | bash   (then run claude once to log in)"
  # LOGIN (boundary node — 2×2 NOT-actuatable × NON-persistent): the terminal observable
  # is an AUTHENTICATED model call SUCCEEDING, not `claude` on PATH (present≠logged-in)
  # and not mere reachability (a reachable box with an EXPIRED token is the silent
  # login-shaped fresh-box break). Fail-closed haiku call, no tools/MCP. The org can't
  # actuate this (a human logs in) → re-probe every pass, halt-REPORT if down.
  if command -v claude >/dev/null; then
    # A fail-closed probe must still tell a TRANSIENT miss from a real auth rejection,
    # or it cries "token expired" on every timeout/throttle and the genuine expiry gets
    # waved off as noise. The observable stays "an authenticated call SUCCEEDS"; the exit
    # code disambiguates WHY a miss happened — timeout(1) exits 124 on no-response, a
    # rejected call exits fast and non-zero. Never assert a cause the probe cannot see.
    _login_err=$(mktemp); _login_rc=0
    _login_out=$(printf 'reply with exactly: ok' | env -u ASTRYX_AGENT timeout 30 claude -p --model haiku \
         --strict-mcp-config --tools "" 2>"$_login_err") || _login_rc=$?
    if [ "$_login_rc" -eq 0 ] && [ -n "$_login_out" ]; then
      ok "claude login: an authenticated model call succeeds"
    elif [ "$_login_rc" -eq 124 ]; then
      bad "claude did not respond within 30s — transient (network/throttle/load), NOT proven a login problem; re-run doctor to confirm"
    else
      bad "claude is not logged in, or its login was REJECTED ($( { head -1 "$_login_err"; printf '%s\n' "$_login_out"; } 2>/dev/null | grep -m1 .)) — run 'claude' once and log in (/login)"
    fi
    rm -f "$_login_err"
  fi
  # a fresh clone (never set up: no venv, no .env): every check below could only say "run ./init.sh", so say it once
  if [ ! -d venv ] && [ ! -f "$ORGH/.env" ]; then
    if [ -z "$FAIL" ]; then say "doctor: not set up yet. Next: ./init.sh"; exit 0; fi
    say "doctor: not set up yet. Fix the ✗ lines above (or let install.sh do it), then: ./init.sh"; exit 1
  fi
  if [ -f "$ORGH/.env" ]; then
    DSN=$(grep '^ASTRYX_DSN=' "$ORGH/.env" | cut -d= -f2-)
    psql_q -c 'SELECT 1' >/dev/null 2>&1 && ok "postgres reachable" || bad "postgres unreachable (docker start $PG_CONTAINER? the server is the runtime's: arun doctor)"
    # the client's one check of the server: the container every docker fallback names (scripts/pgcontainer.sh) is there,
    # and is the runtime's (its arun.env names it); the server's design is the runtime's doctor's, never astryx's
    if command -v docker >/dev/null && [ -n "$(docker ps -q --filter "name=^${PG_CONTAINER}\$" 2>/dev/null)" ]; then
      [ "$(arun_cfg ARUN_PG_CONTAINER || true)" = "$PG_CONTAINER" ] && ok "postgres container $PG_CONTAINER (the runtime's)" \
        || warn "postgres container $PG_CONTAINER runs, but the runtime has none configured as its own (ARUN_PG_CONTAINER: $(arun_cfg ARUN_PG_CONTAINER || echo unset))"
    elif command -v docker >/dev/null; then
      warn "no running container $PG_CONTAINER (scripts/pgcontainer.sh's name): a docker fallback (no host psql/pg_dump) would fail"
    fi
    # every org's database is LOCALHOST-ONLY (owner, 2026-10-10): any listener on the DSN's port
    # that isn't loopback is a database a LAN (or the world) can knock on. An instrument that can't
    # look must not report what it would have seen (a2 #42283): no ss listing → UNVERIFIED, never ok.
    _pgport=$(printf '%s' "$DSN" | sed -nE 's#^[a-z]+://[^@]*@[^:/]+:([0-9]+).*#\1#p'); _pgport=${_pgport:-5432}
    case "$(_pg_exposure "$_pgport")" in
      ok)          ok "postgres listens on localhost only (port $_pgport)" ;;
      unverified)  warn "postgres exposure UNVERIFIED: \`ss\` gave no listener table (not Linux, or ss missing)" ;;
      *)           bad "postgres port $_pgport is reachable beyond localhost: $(_pg_exposure "$_pgport" | cut -d' ' -f2-) — publish it as 127.0.0.1:$_pgport only" ;;
    esac
    _chk_schema && ok "schema applied (this database carries the current schema.sql's stamp)" \
      || bad "schema missing or STALE (schema.sql changed since its last apply) — rerun ./init.sh"
    if _cut=$(_cut_dbs 2>/dev/null); then                    # the harden node's HELD databases, named (a3 #33510)
      [ -z "$_cut" ] && ok "harden: no database is held back by a role that connects only through PUBLIC"
      while IFS='|' read -r _d _rs; do
        [ -n "$_d" ] && bad "harden HELD $_d: login role(s) $_rs connect only through PUBLIC, so the REVOKE would cut them — GRANT CONNECT ON DATABASE \"$_d\" TO $_rs; then rerun ./init.sh"
      done <<< "$_cut"
    fi
  else
    bad ".env missing — run ./init.sh"
  fi
  [ -f "$ORGH/local.md" ] && ok "local.md exists" || bad "local.md missing — the owner's law; run ./init.sh"
  # every org of the cog under its OWN federation name (10224 NAMES): a peer addresses an org by it, so two orgs holding
  # one name are one address. orgs.py reads each HOME's ASTRYX_ORG line, never a DSN or key (the census region holds)
  if [ -n "${DOCTOR_COG:-}" ]; then
    _dn=$(venv/bin/python src/astryx/orgs.py dupnames 2>&1); _dnrc=$?
    case $_dnrc in
      0) ok "every org of the cog has its own federation name"
         # config.read_env said a skipped line (file:line, never its value): every reader skips it, so name it here
         # only read_env's own lines under that label (a2 #61867 A-1): any other stderr is not a skipped line
         _dnw=$(printf '%s\n' "$_dn" | sed -n 's/^config\.read_env: /        /p')
         [ -n "$_dnw" ] && { warn "an org's .env has a line that is not UTF-8 (every reader skips it; fix the line):"
                             printf '%s\n' "$_dnw"; } ;;
      1) bad "orgs of this cog SHARE a federation name (one address to every peer): rename one (its HOME's .env ASTRYX_ORG; peers that introduced it must re-introduce):"
         printf '%s\n' "$_dn" | sed 's/^/        /' ;;
      *) warn "federation names UNVERIFIED: $(printf '%s' "$_dn" | tail -1)" ;;
    esac
  fi
  # this org's agents' login and its BILLING, in words (plan-10224 ORGAUTH): a metered API key is used only when the
  # .env opts in (ASTRYX_ORG_LOGIN), and a key set without it is named here, never its value
  _ol=$(ASTRYX_HOME="$ORGH" venv/bin/python src/astryx/core/runtime_env.py --org-words 2>&1); _olrc=$?
  case $_olrc in
    0) ok "$(printf '%s\n' "$_ol" | head -1)" ;;
    1) warn "$(printf '%s\n' "$_ol" | head -1): every agent with no base_url of its own bills per token" ;;
    3) bad "$(printf '%s\n' "$_ol" | head -1): no launcher for that CLI here, so spawn refuses (this org's .env ASTRYX_ORG_CLI)" ;;
    *) warn "this org's login UNVERIFIED: $(printf '%s' "$_ol" | tail -1)" ;;
  esac
  printf '%s\n' "$_ol" | sed -n 's/^note: /        /p' | while IFS= read -r _n; do warn "login:$_n"; done
  # every live resident body carries the flags the org depends on (owner 10-14): the wire's channel flag (without it
  # the doorbell is dropped silently) and its charter's permission mode (bypassPermissions, or default for relay)
  _lf=$("${PY:-venv/bin/python}" -m astryx.core.launch_flags 2>&1); _lf_rc=$?
  case $_lf_rc in
    0)  ok "every resident body runs with the wire's channel flag and its charter's permission mode" ;;
    77) warn "launch flags NOT PROVEN: $(printf '%s' "$_lf" | tail -1)"; printf '%s\n' "$_lf" | command grep '^  ?' ;;
    *)  bad "a resident body is missing a launch flag ($(printf '%s' "$_lf" | tail -1)):"; printf '%s\n' "$_lf" | command grep -E '^  (✗|\?)' ;;
  esac
  # android (plan-8675, opt-in): the setup script's own check is the observable
  _arc=0; _amsg=$(scripts/android_setup.sh check 2>&1) || _arc=$?
  case "$_arc" in
    0)  ok "android: $_amsg" ;;
    77) warn "android: $_amsg" ;;
    *)  bad "android: $_amsg" ;;
  esac
  # >>> trigger doctor
  # shipped triggers (plan-9853): the ONE helper's answer per name, every run. Deferred is loud and standing.
  if [ -x venv/bin/python ]; then
    for _te in "${TRIGGER_NODES[@]}"; do
      _tn=${_te%%|*}; _tnode=${_te##*|}
      _ts=$(_trigger_state "$_tn" 2>&1); _tk=${_ts%% *}
      case "$_tk" in
        installed) ok "trigger $_tn installed (${_ts#installed })" ;;
        retired)   ok "trigger $_tn retired (${_ts#retired })" ;;
        absent)    if _chk_"$_tnode" >/dev/null 2>&1; then
                     if _ts2=$(_trigger_sibling "$_tn" "$_tnode"); then
                       case "${_ts2#* }" in
                         installed*) warn "trigger $_tn absent, and ${_ts2%% *} (the same node's other name) is ${_ts2#* }: the shipped shim would register a second ${_ts2%% *}, so define $_tn beside it there" ;;
                         *)          warn "trigger $_tn absent, and ${_ts2%% *} (the same node's other name) is ${_ts2#* }: nothing installs it until ./init.sh --reinstall $_tn (the pair)" ;;
                       esac
                     else ok "trigger $_tn: not used on this host"; fi
                   else bad "trigger $_tn absent: ${_fix:-./init.sh} installs it"; fi ;;
        deferred)  warn "trigger $_tn DEFERRED, so init.sh won't install it: ${_ts#deferred }" ;;
        *)         bad "trigger $_tn: src/astryx/core/trigger_names.py gave no answer: ${_ts:0:200}" ;;
      esac
    done
  fi
  # <<< trigger doctor
  # deps: assert FROM the manifest (same authority install uses) — core + this org's
  # active groups must all IMPORT (the terminal observable, not a hand-list), AND the
  # AST coverage assert must find no undeclared third-party import (catches the next
  # faster_whisper — a function-local import a grep would miss).
  if [ -d venv ]; then
    DGROUPS=$(active_dep_groups "$ORGH")
    venv/bin/python src/astryx/core/deps.py check $DGROUPS >/dev/null 2>&1 \
      && ok "python deps ($DGROUPS import OK)" \
      || bad "python deps missing — rerun ./init.sh  (venv/bin/python src/astryx/core/deps.py check $DGROUPS)"
    venv/bin/python src/astryx/core/deps.py coverage >/dev/null 2>&1 \
      && ok "dep manifest covers every import" \
      || bad "UNDECLARED third-party import — add it to src/astryx/data/deps.conf (venv/bin/python src/astryx/core/deps.py coverage)"
    # media TERMINAL observable: real in-process decode, not `import av` — a half-broken
    # wheel imports fine and decodes nothing, which is the silent-None-on-first-voice gap.
    if grep -q ' media ' <<<" $DGROUPS "; then
      venv/bin/python src/astryx/core/media_probe.py >/dev/null 2>&1 \
        && ok "media: in-process decode works (libav, no ffmpeg shell-out)" \
        || bad "media stack can't decode — voice notes would SILENTLY drop (src/astryx/core/media_probe.py)"
      # the transcription MODEL is a separate node from decode: cached (loads offline) or
      # the first voice note is a silent None. Prefetched under the reconciler, not at runtime.
      venv/bin/python -c 'from faster_whisper import WhisperModel; WhisperModel("small", device="cpu", compute_type="int8", local_files_only=True)' 2>/dev/null \
        && ok "media: transcription model cached (loads offline)" \
        || bad "media: transcription model NOT cached — voice → silent None (prefetched by ./init.sh setup)"
    fi
  else
    bad "python venv missing — rerun ./init.sh"
  fi
  [ -d channel/node_modules ] && ok "channel deps" || bad "channel deps — rerun ./init.sh"
  [ -d observatory/web/dist ] && ok "observatory built" || bad "observatory not built — rerun ./init.sh"
  warn() { echo -e "  \033[33m○\033[0m $*"; }
  _wk=$(_wsl_kind)
  if [ -d /run/systemd/system ]; then
    ok "systemd available"
    # The unit checks are a bidirectional grade-3 reconciler: the expected set is
    # DERIVED live (regenerate from the four authorities), never read back from
    # units/ — so it proves completeness, not mere self-consistency.
    GEN=$(mktemp -d)
    UNITS_DIR="$GEN" units 2>/dev/null
    gen_list=$(cd "$GEN" && ls | sort)
    # units/ on disk, as THIS org's: in a cog it also holds every other org's @<org> files and the cog's own (the gateway,
    # the front), which the primary's derivation never emits; judged as its orphans they would read "regenerate would
    # DELETE it" (seed #61017 (a)). So in a cog the disk side is the primary's files only. One org: every file, as before.
    _cogstems=$(venv/bin/python -c 'import json; print("|".join(k for k, v in json.load(open("src/astryx/data/org_units.json"))["units"].items() if v["scope"] == "cog"))' 2>/dev/null)
    disk_list=$(cd units 2>/dev/null && ls | sort)   # org-home: units/ is the CHECKOUT's render dir, every org's (scoped by _mine)
    [ -n "${DOCTOR_COG:-}" ] && disk_list=$(echo "$disk_list" | _mine)
    # (i) generated_set ≡ units/ on disk — an orphan (on disk, not derived) or a
    # missing unit is the drift that hid telegram/discord/gateway/canopus-inbound.
    # (i-b) CONTENT (10224 UDRIFT): a unit on BOTH sides is compared byte for byte with its fresh render. A name match
    # with a stale body read "no drift", and a deploy installs that old body: names alone prove nothing about content.
    stale=""
    for u in $(comm -12 <(echo "$gen_list") <(echo "$disk_list")); do
      cmp -s "$GEN/$u" "units/$u" 2>/dev/null || stale="$stale $u"   # org-home: units/ is the CHECKOUT's render dir, every org's (scoped by _mine)
    done
    if diff <(echo "$gen_list") <(echo "$disk_list") >/dev/null 2>&1; then
      [ -z "$stale" ] && ok "units/ ≡ generated set ($(echo "$gen_list" | grep -c .) units, no drift). That is units/, not what systemd has installed"   # org-home: a message
    else
      orphans=$(comm -23 <(echo "$disk_list") <(echo "$gen_list"))
      missing=$(comm -13 <(echo "$disk_list") <(echo "$gen_list"))
      # A LIVE orphan is the footgun: the derived set emits no block for it, so the naive
      # remedy "rerun ./init.sh to regenerate" (+ a deploy) would DELETE a RUNNING service —
      # geoloc/senses were the live case, and regenerating would take perception + location
      # intake down. So prescribe the regenerate ONLY when no active unit would be dropped; a
      # live orphan routes to manual reconciliation instead. Scope: the MESSAGE, never a mutation.
      live_orphans=""
      for u in $orphans; do
        systemctl is-active --quiet "$u" 2>/dev/null && live_orphans="$live_orphans $u"
      done
      if [ -n "$live_orphans" ]; then
        bad "units/ has drifted AND an orphan is a LIVE service — do NOT 'rerun ./init.sh to regenerate': the derivation emits no block for these, so a regenerate + deploy would DELETE the running unit(s) and take the service down. Reconcile by hand — declare it in the generator, or retire the service deliberately:"
      else
        bad "units/ has drifted from the generated set — rerun ./init.sh to regenerate:"
      fi
      for u in $orphans; do
        case " $live_orphans " in
          *" $u "*) echo "        orphan — LIVE (active), regenerate would DELETE it: $u" ;;
          *)        echo "        orphan (on disk, nothing generates it): $u" ;;
        esac
      done
      echo "$missing" | grep . | sed 's/^/        missing (derived but not on disk): /'
    fi
    if [ -n "$stale" ]; then
      bad "units/ content is STALE: a unit's name matches but its body differs from the fresh render, so a deploy installs the old one: ${DOCTOR_ORGH:+ASTRYX_HOME=$ORGH }./init.sh units, then sudo ./scripts/deploy.sh units:"
      for u in $stale; do echo "        stale (the name matches, the body differs): $u"; done
    fi
    # (ii) every derived unit is ENABLED (survives reboot) — a present-but-disabled
    # unit is the invisible-dead-service footgun; residents.service enabled IS the
    # reboot-safety guarantee. Timer-driven oneshot .service units carry no [Install]
    # and read as "static" (fine); it's the .timer that must be enabled.
    _units_state $gen_list
    [ -n "$wrongly_on" ] && bad "units declared NOT enabled are enabled (a host service for a remote body):$wrongly_on"
    [ -n "$off_missing" ] && bad "declared installed-but-disabled units are NOT installed (sudo ./scripts/deploy.sh units):$off_missing"
    [ -n "$off_ok" ] && ok "declared installed-but-disabled:$off_ok"
    if [ -z "$notenabled" ]; then ok "every derived unit enabled/static (reboot-safe)"
    else bad "derived units NOT installed/enabled (won't survive a reboot):$notenabled"
         # INSTALL BY COPY, never symlink: on a host where /home is a separate mount,
         # /etc/systemd/system/<u> → /home/... dangles at boot (units load before /home
         # mounts) and the org orphans — the 2026-07-23 incident. deploy.sh's `units`
         # mode is the one cp idiom; static oneshots ride the cp, the [Install]-bearing
         # units are enabled BY NAME against the /etc copy (root fs, never dangles).
         inst=$(_enable_list "$GEN" $notenabled)
         warn "install: sudo ./scripts/deploy.sh units   (cp units → /etc + daemon-reload)"
         [ -n "$inst" ] && warn "enable:  sudo systemctl enable --now$inst"
    fi
    # (iii) reverse — no astryx unit systemd knows that the derivation did NOT
    # produce (an undeclared runner/service: the blind spot that started plan-17).
    undeclared=""
    for u in $(systemctl list-unit-files --no-legend 'astryx-*.service' 'astryx-*.timer' 2>/dev/null | awk '{print $1}' | _mine); do
      grep -qx "$u" <<<"$gen_list" || undeclared="$undeclared $u"
    done
    [ -z "$undeclared" ] && ok "no undeclared astryx units (nothing runs off-book)" \
      || bad "astryx units systemd knows but NOTHING generates (undeclared):$undeclared"
    rm -rf "$GEN"
  elif [ "$(uname -s 2>/dev/null)" = Darwin ]; then
    # macOS has launchd, not systemd. Generated plists are a TODO (goal 10224 S3); until then the pulse rides cron.
    warn "macOS: no systemd; services run under launchd (~/Library/LaunchAgents/*.plist). astryx does not generate plists yet (TODO, goal 10224 S3)."
    warn "  until then, the pulse via cron:  * * * * * $PWD/venv/bin/python $PWD/src/astryx/pulse/pulse.py"
  elif [ "$_wk" = no ]; then
    bad "no systemd as PID 1 (PID 1 is $(_pid1)) — astryx's services and the pulse are systemd units"
  fi
  # ── platform: WSL (goal 10224 S3) ── every probe guarded; a WSL box with no systemd gets the exact fix.
  if [ "$_wk" != no ]; then
    if [ "$_wk" = wsl1 ]; then
      bad "WSL1 detected — astryx needs WSL2. From Windows PowerShell: wsl --set-version ${WSL_DISTRO_NAME:-Ubuntu} 2"
    else
      ok "WSL2 (${WSL_DISTRO_NAME:-distro unnamed})"
    fi
    if [ "$(_pid1)" = systemd ]; then
      ok "WSL: systemd is PID 1"
    else
      bad "WSL: systemd is NOT PID 1 (PID 1 is $(_pid1)). Fix inside WSL:  printf '[boot]\\\\nsystemd=true\\\\n' | sudo tee /etc/wsl.conf"
      warn "  then from Windows PowerShell:  wsl --shutdown   (and reopen the distro)"
    fi
    if command -v docker >/dev/null && timeout 10 docker info >/dev/null 2>&1; then
      ok "WSL: docker is reachable"
    else
      bad "WSL: docker is NOT reachable — either start docker-ce inside WSL (sudo systemctl enable --now docker; add yourself: sudo usermod -aG docker $USER) or turn on Docker Desktop → Settings → Resources → WSL integration for this distro"
    fi
    warn "WSL: when Windows sleeps, the org sleeps. For an always-on org, keep the machine awake (Power settings → Sleep: Never) or use a Linux host."
  fi
  # the address containers reach this host by (wacli's webhook → the whatsapp bridge). It must be an address this host
  # holds, since the bridge binds it: a Docker Desktop answer (host.docker.internal) may not be bindable from inside WSL.
  _dhip=$(_docker_host_ip "$ORGH/.env")
  if grep -q "inet $_dhip/" <<<"$(ip -4 addr 2>/dev/null)"; then
    ok "docker host address $_dhip (held by this host; override with ASTRYX_DOCKER_HOST_IP in .env)"
  elif command -v ip >/dev/null; then
    warn "docker host address $_dhip is not an address of this host — the whatsapp bridge can't bind it; set ASTRYX_DOCKER_HOST_IP in .env if you use whatsapp"
  else
    warn "docker host address $_dhip (unverified: no \`ip\` to check it is local)"
  fi
  # (iii, cont.) every running body maps to a charter — a ax-* tmux session with no
  # charter is an orphan mind (the resolution goes through the ONE resolver).
  orphanbody=""
  for s in $(tmux ls 2>/dev/null | sed -n 's/^ax-\([^:]*\):.*/\1/p'); do   # org-home: tmux is org_tmux.sh's (the org's server) in a cog; one org, the default
    venv/bin/python src/astryx/core/charter.py "$s" >/dev/null 2>&1 || orphanbody="$orphanbody $s"
  done
  [ -z "$orphanbody" ] && ok "every ax-* tmux body maps to a charter" \
    || bad "tmux bodies with no charter (orphan minds):$orphanbody"
  # (iv) routing reconciler (grade-3 FLOOR, permanent): every ENABLED route targets
  # an agent that resolves in the roster — a route to a departed/mistyped agent is
  # the mis-route class (a bare name that matched the wrong contact). The EXTERNAL
  # leg (does the JID/chat still exist on the platform) needs the platform API and
  # stays a live reconciler; this is the org-authored half we CAN assert offline.
  routebad=""
  routes_err=$(mktemp)
  if routes_on=$(venv/bin/python -m astryx.core.routes agents --estate "$ORGH" 2>"$routes_err"); then
    while read -r ch a; do                                # the owner's enabled routes, from the route table
      [ -z "$a" ] && continue
      venv/bin/python src/astryx/core/charter.py "$a" >/dev/null 2>&1 || routebad="$routebad $ch→$a"
    done <<< "$routes_on"
    [ -z "$routebad" ] && ok "every enabled route targets a real agent" \
      || bad "enabled routes to UNKNOWN agents (mis-route risk):$routebad"
  else
    # the error's NAME alone: its message can quote the DSN, password and all (a1 80652). The command shows it by hand
    bad "routes not checked, the route table can't be read: $(grep -oE '^([a-z_]+(\.[A-Za-z_]+)+|[A-Za-z]+(Error|Exception))(:|$)' "$routes_err" | tail -1 | tr -d :) (run: venv/bin/python -m astryx.core.routes agents --estate $ORGH)"
  fi
  rm -f "$routes_err"
  # the org's shared tables judged by their ONE authorities (src/astryx/cli.py org_checks: the routes by the bridges'
  # own validator, .env for a key held twice). Called, not copied: this is the one doctor, `astryx doctor` runs it.
  if [ -x venv/bin/python ]; then
    venv/bin/python -c 'import sys; from astryx import cli; sys.exit(1 if cli.org_checks(cli.Ctx(sys.argv[1])) else 0)' \
      "$ORGH" || FAIL=1
  fi
  # durability: the org's whole state is one docker volume — a recent dump is the only
  # thing that makes "production ready" true. Terminal observable = a fresh backup on
  # disk (reads local file mtimes only, never the dump's PII content). Red if stale/absent.
  newest_bk=$(ls -1t "$ORGH"/backups/astryx-*.dump 2>/dev/null | head -1)
  if [ -z "$newest_bk" ]; then
    if [ -n "${DOCTOR_ORGH:-}" ]; then
      bad "NO database backup — org state is a single docker volume ($_fix installs its org_backup trigger; one now: ASTRYX_HOME=$ORGH scripts/backup.sh)"
    else
      bad "NO database backup — org state is a single docker volume (one now: ./scripts/backup.sh; then daily by the run_backup trigger, which the pulse runs once the services are installed)"
    fi
  elif [ "$(( $(date +%s) - $(stat -c %Y "$newest_bk") ))" -gt 90000 ]; then
    bad "database backup STALE (>25h): ${newest_bk##*/} — is the pulse (astryx-pulse.timer) running, and its run_backup trigger firing?"
  else
    ok "database backup fresh (${newest_bk##*/}, <25h)"
  fi
  # restore-verify: a fresh dump that won't pg_restore is backup THEATER — this asserts
  # the newest dump was proven-restorable recently (weekly), so a silently-unrestorable
  # backup goes RED instead of freshness-green. Reads the stamp only (never restores here).
  # >>> restore stamp
  if [ -f "$ORGH/backups/.last-restore-ok" ]; then
    # Read the OUTCOME first, then the age. A stamp whose freshness was the only thing
    # checked reported "proven-restorable" for 8 days after verification began failing,
    # because a failing run left the previous success's stamp untouched. Only a stamp that
    # reads OK is green: a FAILED one, one we cannot read (root's 0600 stamp read by a
    # non-root doctor read as empty, and went green over a FAILED run, 11-20) or any other
    # content is not evidence — detector polarity.
    stamp=$(cat "$ORGH/backups/.last-restore-ok" 2>/dev/null) \
      || stamp="UNREADABLE as $(id -un) (written by $(stat -c %U "$ORGH/backups/.last-restore-ok"))"
    if [ "${stamp%% *}" = "FAILED" ]; then
      bad "backup restore-verify FAILED on its last run (${stamp#FAILED }) — the newest dump does NOT restore"
    elif [ "${stamp%% *}" != "OK" ]; then
      bad "backup restore-verify outcome unknown: backups/.last-restore-ok reads '${stamp:0:80}' — not proof the dump restores"
    elif [ "$(( $(date +%s) - $(stat -c %Y "$ORGH/backups/.last-restore-ok") ))" -gt 691200 ]; then
      bad "backup restore-verify STALE (>8d): a dump may have stopped restoring (scripts/restore_verify.sh)"
    else
      ok "backup restore-verified ($stamp, <8d — proven-restorable)"
    fi
  elif [ -n "$newest_bk" ]; then
    warn "backup never restore-verified — run scripts/restore_verify.sh (a dump you can't restore is a hope, not a backup)"
  fi
  # <<< restore stamp
  # A2A card (plan-20): assert the SERVED /.well-known/agent-card.json exposes EXACTLY the
  # public roster (== the fail-closed tier oracle) with zero tier-private agents, signed with
  # the introduce key. Runs against the live gateway on the SERVED bytes — the grade-1 check
  # that a new public endpoint can't silently leak a tier-private agent to the world.
  if [ -d venv ]; then
    # another org of the cog answers at /o/<its FEDERATION name> (its .env's ASTRYX_ORG, what node.public_url writes into
    # peers), never its registry key (seed #61496); card_assert judges it against that org's own key (ASTRYX_HOME)
    _door=""; [ -n "${DOCTOR_ORGH:-}" ] && _door="/o/$(grep -m1 '^ASTRYX_ORG=' "$ORGH/.env" 2>/dev/null | cut -d= -f2-)"
    rc=0; venv/bin/python src/astryx/federation/card_assert.py "http://127.0.0.1:8845$_door" >/dev/null 2>&1 || rc=$?
    if [ "$rc" = 0 ]; then ok "A2A card: roster ≡ public oracle, zero tier-private, signed"
    elif [ "$rc" = 2 ]; then warn "A2A card not served yet — gateway not redeployed with plan-20"
    else bad "A2A card LEAK/mismatch — tier-private agent or wrong key on the PUBLIC card (src/astryx/federation/card_assert.py :8845)"; fi
  fi
  # pre-push privacy hook installed & matching the tracked template (built-vs-live: the
  # gate must actually RUN on push, not just exist — a re-clone drops the un-versioned hook).
  if [ -d .git ]; then
    if [ -f .git/hooks/pre-push ] && cmp -s hooks/pre-push .git/hooks/pre-push 2>/dev/null; then
      ok "pre-push privacy hook installed (same-uid detection; off-uid CI is the ceiling)"
    else
      bad "pre-push privacy hook missing/stale — privacy_gate won't run on push (./init.sh installs it)"
    fi
  fi
  tmux has-session -t =ax-seed 2>/dev/null && ok "seed resident alive" || warn "seed not resident — scripts/spawn.sh seed"   # org-home: org_tmux.sh's tmux in a cog
  # rc like a standard tool: 0 healthy, 1 when any ✗ was printed (FAIL), 3 a refusal (the org-home guard above)
  [ -z "$FAIL" ] && { say "doctor: healthy"; exit 0; }
  say "doctor: fix the ✗ lines above, then run it again (a line that starts with sudo is yours to run)"
  exit 1
fi
# <<< org-serving

if [ "${1:-}" = "whatsapp" ] || [ "${1:-}" = "channels" ]; then
  command -v docker >/dev/null || die "whatsapp surface needs docker (wacli container)"
  grep -q '^WA_WEBHOOK_SECRET=' .env 2>/dev/null || {
    echo "WA_WEBHOOK_SECRET=$(head -c 32 /dev/urandom | sha256sum | cut -d' ' -f1)" | env_add
    say "generated WA_WEBHOOK_SECRET in .env"; }
  grep -q '^WA_CLI=' .env 2>/dev/null || echo "WA_CLI=docker exec wacli-sync wacli" | env_add
  say "route your WhatsApp chats on the Floor's Channels rail once the bridge runs (routes are rows, not a file)"
  units
  # The secret is never PRINTED (stdout reaches logs and agent contexts): the docker line reads it from .env
  # when the human runs it.
  say "wacli does the WhatsApp side and it runs IN DOCKER (native installs misbehave; this is opinionated):"
  say "  git clone https://github.com/openclaw/wacli && cd wacli"
  say "  docker build -t astryx/wacli ."
  say "  docker run -it --rm -v $PWD/wacli-data:/data astryx/wacli auth      # scan the QR"
  say "  docker run -d --name wacli-sync --restart unless-stopped -v $PWD/wacli-data:/data astryx/wacli \\"
  say "    sync --follow --download-media --webhook http://$(_docker_host_ip):8477/hook \\"
  say "    --webhook-secret \"\$(sed -n 's/^WA_WEBHOOK_SECRET=//p' '$PWD/.env')\" --webhook-allow-private"
  grep -q '^WA_DATA_HOST=' .env || echo "WA_DATA_HOST=$PWD/wacli-data" | env_add
  say "then install the bridge (cp to /etc, not symlink — /home may be a separate mount):"
  say "  sudo ./scripts/deploy.sh units && sudo systemctl enable --now astryx-whatsapp.service"
  exit 0
fi

# --- dispatch (doctor + channels handled above) -----------------------------
# The setup script's own verbs, for `./init.sh <verb>`. `astryx` is the Python CLI (>>> cli entry), never this script.
case "${1:-setup}" in
  setup|"") setup ;;
  wall)     exec scripts/wall.sh ;;
  # connect attaches READ-ONLY (-r): a resident's only input is the wire, never
  # send-keys — read-only preserves that invariant while you watch it think.
  connect)  a=${2:?usage: ./init.sh connect <agent>}; exec tmux attach -r -t "=ax-$a" ;;
  join)     u=${2:?usage: ./init.sh join <peer-url>}; exec venv/bin/python src/astryx/federation/introduce.py "$u" ;;
  # https puts the org on https: a Caddy container in front of the observatory and the gateway (scripts/https.sh)
  https)    shift; exec scripts/https.sh "$@" ;;
  # units writes this org's systemd unit FILES into units/ (or UNITS_DIR) and nothing else: no install, no start.
  # In a cog it serves the org ASTRYX_HOME names (none carried: the cog's own units), S3f S2.
  units)    units; say "units: wrote ${UNITS_DIR:-units}/ ($(ls "${UNITS_DIR:-units}" | wc -l) files); installing them is a sudo step" ;;
  --reinstall|reinstall) reinstall_trigger "${2:?usage: ./init.sh --reinstall <trigger>}" ;;
  *) die "unknown command '$1' — ./init.sh [setup|doctor|wall|connect <agent>|channels|join <url>|https [domain]|units|--reinstall <trigger>]; day to day: astryx --help" ;;
esac
