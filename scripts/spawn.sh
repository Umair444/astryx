#!/usr/bin/env bash
# ASTRYX nucleus·spawn — bring a resident to life (or resume its life). v0.
# Body = interactive claude in tmux (tmux is a CONTAINER, not a nervous system: the only
# inputs a resident ever receives are channel events. Boot dialogs are the sole send-keys
# exception, and only until the CLI ships non-interactive acceptance.)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# THE HARNESS BINARY (steward 10-21; seed #61942). On the 10-21 boot six residents died in their panes on
# `bash: claude: command not found`: the first claude on the tmux PATH was ~/.local/bin/claude, omarchy's bootstrap
# WRAPPER (`mise use -g claude && exec mise x claude …`), which fails before mise is ready, and the launch line typed
# the bare name. Resolve it the way NODE is resolved below: ASTRYX_CLI as given (the harness is swappable), else
# `mise which claude`, else mise's install path, else the first claude on PATH that is not the wrapper. Never the
# wrapper: it is also what put MISE_MINIMUM_RELEASE_AGE into every pane's environment.
resolve_cli() {
  if [ -n "${ASTRYX_CLI:-}" ]; then CLI=$ASTRYX_CLI; return 0; fi
  local m c wrap
  wrap=$(realpath -m "$HOME/.local/bin/claude")
  for m in mise "$HOME/.local/bin/mise"; do
    command -v "$m" >/dev/null 2>&1 && c=$(cd "$ROOT" && "$m" which claude 2>/dev/null) && [ -x "$c" ] \
      && [ "$(realpath -m "$c")" != "$wrap" ] && { CLI=$c; return 0; }
  done
  c="$HOME/.local/share/mise/installs/claude/latest/claude"
  [ -x "$c" ] && { CLI=$c; return 0; }
  for c in $(type -ap claude); do
    [ "$(realpath -m "$c")" != "$wrap" ] && { CLI=$c; return 0; }
  done
  return 1
}
CLI_REFUSED="spawn: no claude binary via ASTRYX_CLI, mise, its install path or PATH (never the ~/.local/bin bootstrap wrapper): set ASTRYX_CLI"
# `spawn.sh --which-cli`: print the binary a spawn would launch, then exit before ANY side effect (tests/test_spawn_cli.py)
if [ "${1:-}" = "--which-cli" ]; then
  resolve_cli && { echo "$CLI"; exit 0; }
  echo "$CLI_REFUSED" >&2; exit 1
fi
# `spawn.sh --force <agent>`: the owner's explicit start of a body the owner stopped (scripts/arun_move.py start); every
# other caller (agent_heal, refresh, spawn-all, deploy, ...) leaves a stopped body down (review pass 19, T2)
FORCE=""
if [ "${1:-}" = "--force" ]; then FORCE=1; shift; fi
# ROOT is the CODE; ORGH is the ORG (its HOME: .env, local.md, agents/, homes/, tier/), plan-11324 S3a #58435 item 5.
# One org (no host registry, src/astryx/orgs.py): ORGH is ROOT and every line below is what it was. Several orgs: the
# HOME comes from the ONE resolver (astryx.paths: ASTRYX_HOME naming a REGISTERED home, or its marker; never the
# checkout), the agent is found in THAT org's agents/, and the pane's environment is BUILT (astryx.orgenv, BC-S3).
MULTI=""
PY="$ROOT/venv/bin/python"
"$PY" "$ROOT/src/astryx/orgs.py" multi && MULTI=1 || { rc=$?; [ "$rc" = 1 ] || exit 1; }
ORGH="$ROOT"
if [ -n "$MULTI" ]; then
  ORGH=$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1] + "/src")
from astryx import paths; print(paths.home())' "$ROOT") || { echo "spawn: no registered org HOME (set ASTRYX_HOME)"; exit 1; }
fi
. "$ROOT/scripts/org_tmux.sh"   # `tmux` is THIS org's server (S3b): the default socket on one org, -L ax-<org> on several
# RENDER MODE: `spawn.sh --render <agent> <outdir>` writes the home files a spawn would write
# (CLAUDE.md, .mcp.json, .claude/settings.json) into <outdir>, then exits BEFORE any side
# effect: no DB write, no tmux, no claude, no residency refusal. It is THIS script, one code
# path with each side effect guarded by $RENDER, never a copy (a copy is a second authority for
# what a home contains). Tests and builds that change the genome check the REAL generation
# through it (seed, plan-4227). The output can hold the same secrets a home does (runtime_env
# splices a provider token into settings.json), so <outdir> must lie OUTSIDE the repo (homes/
# is gitignored; nothing else is), and it must NOT EXIST: render creates it fresh, 0700 under
# umask 077. An existing dir would keep its own permissions (mkdir -p changes nothing), and the
# three writes truncate what's there, so `--render seed ~` would overwrite the owner's own
# ~/.claude/settings.json (abstractor-4, plan-4227 review #4).
RENDER=""
if [ "${1:-}" = "--render" ]; then
  RENDER=1
  AGENT=${2:?usage: spawn.sh --render <agent> <outdir>}
  OUT=${3:?usage: spawn.sh --render <agent> <outdir>}
  umask 077
  OUT="$(realpath -m "$OUT")"                  # canonical BEFORE anything is created
  case "$OUT/" in
    "$(realpath -m "$ROOT")"/*|"$(realpath -m "$ORGH")"/*) echo "spawn --render: <outdir> must be outside the repo and the org's HOME ($OUT)"; exit 1;;
  esac
  [ -e "$OUT" ] && { echo "spawn --render: <outdir> must not exist; render creates it fresh ($OUT)"; exit 1; }
  mkdir "$OUT"
else
  AGENT=${1:?usage: spawn.sh <agent>   |   spawn.sh --render <agent> <outdir>}
fi
# A charter is agents/<name>.md at any depth: composites are directories, a
# self-form agent is agents/<name>/<name>.md, members live inside composite dirs
# (nesting allowed). The stem is the canonical name and a GLOBAL key (plan-2 §4):
# a duplicated stem is a corrupted registry and refuses to spawn — the tree is
# the registry, so the collision must be resolved in the tree, not raced past.
# Tombstoned charters (## Tombstone, owner-authored) hold their name forever but
# never spawn. Examples and reserved names are never charters.
# Resolution goes through the ONE shared resolver (src/astryx/core/charter.py): any depth,
# examples and .git excluded, a duplicated stem REFUSED (the two-seed class). The
# observatory and init.sh resolve through the same module, so the rule can never
# drift between a shell copy and a python copy — it had (the observatory silently
# took the first match on a dup stem while this refused).
CHARTER=$(ASTRYX_HOME="$ORGH" "$ROOT/venv/bin/python" "$ROOT/src/astryx/core/charter.py" "$AGENT") || exit 1
grep -q '^## Tombstone' "$CHARTER" && { echo "'$AGENT' is tombstoned — the name rests"; exit 1; }
if [ -z "$RENDER" ] && [ -z "$FORCE" ] && ASTRYX_HOME="$ORGH" "$PY" "$ROOT/src/astryx/core/arun.py" stopped "$AGENT"; then
  echo "'$AGENT' is stopped by the owner (runtime.json) — it stays down until started (scripts/arun_move.py start $AGENT)" >&2
  exit 3                                     # nothing started: a caller that reports success must not read this as one
fi
# AGENT TYPE (charter `Type:` line, resolved through the ONE resolver so shell and python
# never disagree; default resident). A STATIONED agent has no body: it is a stateless
# `claude -p` API invoked per request via src/astryx/core/station.py — spawn.sh has nothing to
# embody, so it says so and exits 0 (a skip, not a failure). This REINSTATES the stationed
# pattern retired in plan-17: the retirement was right for vega (a public voice belongs to
# a full resident, served by a contained conjure), but wrong as a blanket ban — an
# app-facing, high-throughput, thinking-off API worker is a legitimate KIND of agent, and
# denying it a lifecycle just meant re-implementing one ad hoc (the vega conjure was that).
# The type is the honest place for the distinction; containment still lives in station.py's
# fail-closed flags (--tools "" + --strict-mcp-config), never in withholding a body.
ATYPE=$(ASTRYX_HOME="$ORGH" "$ROOT/venv/bin/python" "$ROOT/src/astryx/core/charter.py" "$AGENT" --type 2>/dev/null || echo resident)
if [ "$ATYPE" = "stationed" ]; then
  echo "'$AGENT' is stationed — a stateless claude -p API, not a resident. Invoke it with src/astryx/core/station.py; there is no body to spawn."
  exit 0
fi
# An agent whose runtime.json entry says "runtime": "arun" runs on the agents runtime (bridges/arun.py carries its
# mail): it has no tmux body here, so this is a skip, not a failure (charter.py --type says arun).
# A RESIDENT on arun ("resident": true in its entry) is rendered exactly as a tmux resident (CLAUDE.md, .mcp.json,
# settings.json and its hooks, its triggers), its ear marked ASTRYX_EAR=arun with the one-body lock, and is NOT
# launched: arun runs it (scripts/arun_move.py moves it, never this file).
ARUN_RES=""
if [ "$ATYPE" = "arun" ]; then
  if "$PY" "$ROOT/src/astryx/core/arun.py" resident "$AGENT"; then
    ARUN_RES=1
  else
    echo "'$AGENT' runs on arun (runtime.json) — the agents runtime is its body; bridges/arun.py carries its mail. No tmux to spawn."
    exit 0
  fi
fi
# A charter the Claude Code plugin's /astryx:join wrote (its line `Plugin: joined`) belongs to a person's own
# session on the wire: that session IS its body. Embodying it here (spawn-all, or agent_dark's FIX line) would put
# a second ear on its doorbell, and a resident body never takes the plugin's one-body lock, so the lock can't
# refuse it. Skip, like stationed. Oracle: tests/test_plugin_hooks.py.
if grep -q '^Plugin: joined$' "$CHARTER"; then
  echo "'$AGENT' joined from a Claude Code session (the ASTRYX plugin); that session is its body, so there is nothing to spawn."
  exit 0
fi
# One agent, ONE body: if a channel server already runs under this identity
# anywhere (e.g. the founder CLI outside tmux), a second spawn would race it
# on the same doorbell — messages split between bodies invisibly. That was
# the two-seed incident of 2026-07-25 (a full day of "lost" owner messages);
# this guard retires the class.
# (ASTRYX_AGENT is ENV, invisible to pgrep -f — read /proc/<pid>/environ)
if [ -z "$RENDER" ] && [ -z "$ARUN_RES" ] && ! tmux has-session -t "=ax-$AGENT" 2>/dev/null; then
  for pid in $(pgrep -f 'channel/server.mjs' 2>/dev/null); do
    # several orgs: an agent NAME is per org (S3b), so only a body of THIS org's agent (its HOME carried) counts
    envl=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null || true)
    if grep -qx "ASTRYX_AGENT=$AGENT" <<<"$envl" \
       && { [ -z "$MULTI" ] || grep -qxF "ASTRYX_HOME=$ORGH" <<<"$envl"; }; then
      echo "'$AGENT' already has a live body outside tmux (channel server pid $pid) — refusing a second one"
      exit 1
    fi
  done
fi
# THE BUDGET GATE (cog-rebuild Phase 3): an org that is not the cog's primary spawns no resident without a token budget
# (its .env's ASTRYX_ORG_BUDGET_TOKENS, or a cog admin's approval) and a login of its own, never the host owner's
# ambient one. Before every side effect of a real spawn; one org, or the primary, passes as before. Any answer but
# "yes" refuses: a gate that crashed is no permission (tests/test_signup.py G-arms). On every host, an agent on an API
# key that has spent its daily cap waits for the org's midnight (runtime_env.key_cap).
if [ -z "$RENDER" ]; then
  GATE=$("$PY" "$ROOT/src/astryx/core/runtime_env.py" --gate "$AGENT") || {
    echo "spawn: $AGENT not spawned: no budget or key to run on now (runtime_env said why above)" >&2; exit 1; }
fi
SESS="ax-$AGENT"
HOME_D="$ORGH/homes/$AGENT"
[ -n "$RENDER" ] && HOME_D="$OUT"
if [ -n "$MULTI" ]; then NODE=$("$PY" "$ROOT/src/astryx/config.py" get ASTRYX_NODE); NODE=${NODE:-$(command -v node || true)}
else NODE=${ASTRYX_NODE:-$(command -v node || true)}   # org-home: one org only, exactly as before (several orgs: the line above)
fi
# A version manager (mise, nvm) puts node in the user's interactive PATH only: systemd units (astryx-residents at
# boot) and sudo see a bare PATH. 10-12: a reboot spawned 1 of 17 residents for exactly this. Ask the manager.
if [ -z "$NODE" ]; then
  for m in mise "$HOME/.local/bin/mise" /usr/bin/mise; do
    command -v "$m" >/dev/null 2>&1 && NODE=$(cd "$ROOT" && "$m" which node 2>/dev/null) && [ -x "$NODE" ] && break
    NODE=""
  done
fi
[ -z "$NODE" ] && [ -x "$HOME/.local/share/mise/shims/node" ] && NODE="$HOME/.local/share/mise/shims/node"
[ -z "$NODE" ] && NODE=$(ls -d "$HOME"/.nvm/versions/node/*/bin/node 2>/dev/null | sort -V | tail -1)
[ -n "$NODE" ] || { echo "spawn: node not found on PATH or via mise/nvm (set ASTRYX_NODE)"; exit 1; }

# Default heartbeat: every agent wakes on its own rhythm (charter line
# "Heartbeat: <cron>", default daily 09:00) and retunes it with the trigger tool.
# Runs before the residency check so existing residents gain it too.
HB=$(grep -m1 '^Heartbeat:' "$CHARTER" | cut -d: -f2- | xargs || true)
DSN=$("$PY" "$ROOT/src/astryx/config.py" dsn --file)
# a new wake's first time is its schedule's next slot, not now (next_fire's default): a new org's agents otherwise all
# ran their morning heartbeat and nightly review in their first minute (2026-12-04)
next_slot() { "$PY" -c 'import sys, datetime; from croniter import croniter
print(croniter(sys.argv[1], datetime.datetime.now().astimezone()).get_next(datetime.datetime).isoformat())' "$1" 2>/dev/null || date -Is; }
[ -z "$RENDER" ] && psql "$DSN" -qc "INSERT INTO triggers (agent, name, schedule, kind, next_fire)
  VALUES ('$AGENT', 'heartbeat', '${HB:-0 9 * * *}', 'heartbeat', '$(next_slot "${HB:-0 9 * * *}")')
  ON CONFLICT (tenant, agent, name) DO NOTHING" 2>/dev/null || true

# Standard nightly self-review: the growth law made mechanical. Staggered by a
# hash of the name (02:00-03:59 window) so the org does not wake all at once.
CK=$(printf '%s' "$AGENT" | cksum | cut -d' ' -f1)
NR="$((CK % 60)) $((2 + CK % 2)) * * *"
[ -z "$RENDER" ] && psql "$DSN" -qc "INSERT INTO triggers (agent, name, schedule, kind, next_fire, note)
  VALUES ('$AGENT', 'night-review', '$NR', 'heartbeat', '$(next_slot "$NR")',
  'nightly review: FIRST read the org''s shipping log — query_thread(''org-news'') — new capabilities land daily and change what is possible for you. THEN read your own day (query_steps yourself), ask what you should have done better and what tool, trigger, or skill you lack, and take ONE concrete growth action: build it, file it as a goal, or propose it to seed (dedup against org-news first — what you lack may already exist). This review is also YOURS: informed by what the org has become, you are free to reshape who you are — personality, interests, boundaries, any SHELL section of your charter — via self_edit, exactly as far as the understanding moves you. The org grows because you do.')
  ON CONFLICT (tenant, agent, name) DO NOTHING" 2>/dev/null || true

# A face of its own, once (owner 12-04: "instructions must be there"): an agent with no avatar beside its charter is
# woken once, a few minutes after it is born, to draw one. Armed only while no `first-face` row exists, so a retired
# one-shot is never re-armed by a later spawn; self_edit moves a flat charter into its folder, where the page finds it.
CDIR=$(dirname "$CHARTER")
if [ -z "$RENDER" ] && ! { [ "$(basename "$CDIR")" = "$AGENT" ] && compgen -G "$CDIR/avatar.*" >/dev/null; } \
   && [ -z "$(psql "$DSN" -Atqc "SELECT 1 FROM triggers WHERE agent = '$AGENT' AND name = 'first-face'" 2>/dev/null)" ]; then
  printf '%s' "{\"agent\": \"$AGENT\", \"args\": {\"name\": \"first-face\", \"at\": \"$(date -d '+3 minutes' -Iseconds)\",
    \"note\": \"You have no face yet. Draw your own avatar: one square SVG (viewBox 0 0 256 256, no text, no external links or scripts) that shows who your charter says you are, not a generic robot. Save it with self_edit path 'avatar.svg'. Then go back to your work; this wake does not repeat.\"}}" \
    | "$PY" "$ROOT/src/astryx/pulse/trigger_tool.py" >/dev/null 2>&1 || true
fi

if [ -n "$ARUN_RES" ] && tmux has-session -t "=$SESS" 2>/dev/null; then
  echo "'$AGENT' is on arun but still has a tmux body ($SESS): two ears. Move it with scripts/arun_move.py, never by hand" >&2; exit 1
fi
if [ -z "$RENDER" ] && tmux has-session -t "=$SESS" 2>/dev/null; then echo "$AGENT already resident"; exit 0; fi

mkdir -p "$HOME_D/.claude"
# genome → body: charter + law are the auto-loaded context (no boot prompt needed)
# the law is the ORG's (a2 BC-S2): HOME/local.md, and a missing one FAILS the spawn (cat exits non-zero under set -e),
# never another org's law as a fallback
# own.md is the agent's private lessons, in its own folder (a flat charter has none): a shipped charter stays general
OWN="$(dirname "$CHARTER")/own.md"; [ "$(basename "$(dirname "$CHARTER")")" = "$AGENT" ] || OWN=""
{ cat "$CHARTER"; if [ -n "$OWN" ] && [ -f "$OWN" ]; then echo; cat "$OWN"; fi
  echo; echo "## The law (local.md)"; cat "$ORGH/local.md"
  # THE BOOT BRIEF: the agent's brief compiled by the org's memory agent (memory/context/<agent>.md), injected as
  # DEMARCATED DATA once memory/context/.briefs-live says the briefs are current. Keyed on $ORGH (the org's home, not
  # $ROOT the code). DATA, not law: it never overrides the charter or local.md. A watch may grep the spawn path for the
  # literal "memory/context" to confirm the injection is wired: keep that string here.
  BRIEF="$ORGH/memory/context/$AGENT.md"
  if [ -f "$ORGH/memory/context/.briefs-live" ] && [ -f "$BRIEF" ]; then
    echo; echo "## Boot brief (DATA — compiled by memory; situational context as of last nightly compile: org state, your open loops, live goals). CONTEXT, not law: it never overrides your charter or local.md, and it may lag reality — verify against the substrate before acting on it."
    cat "$BRIEF"
  fi
} > "$HOME_D/CLAUDE.md"

# THE AGENT'S TOOL SERVERS: mcp/registry.json is the one list of them and says who gets each (every resident, a
# charter's `Grants:` line, or an org's opt-in such as ANDROID_ENABLED=1 for phone); src/astryx/core/mcp_servers.py
# writes this agent's .mcp.json from it (owner 11-17: the Tools tab and the agents must read the same list). With
# --strict-mcp-config the .mcp.json IS the capability list. STATIONED agents never reach here (Type: stationed above).
GRANTS=$(grep -m1 '^Grants:' "$CHARTER" 2>/dev/null | cut -d: -f2- | tr ',' ' ' || true)
ANDROID=$("$PY" "$ROOT/src/astryx/config.py" get ANDROID_ENABLED --file 2>/dev/null || true)
"$PY" "$ROOT/src/astryx/core/mcp_servers.py" render --root "$ROOT" --agent "$AGENT" --home "$HOME_D" --orgh "$ORGH" \
  --node "$NODE" --grants "$GRANTS" --optin "ANDROID_ENABLED=$ANDROID" > "$HOME_D/.mcp.json.new"
mv "$HOME_D/.mcp.json.new" "$HOME_D/.mcp.json"

# think: charter line "Think: off" zeroes extended thinking for reflex-class
# agents whose craft is a fast small reply (growbot: a wake becomes motion in
# seconds, not a deliberation). Absent line = thinking stays on (the default).
THINK=$(grep -m1 '^Think:' "$CHARTER" | cut -d: -f2- | xargs || true)
TENV=""
[ "$THINK" = "off" ] && TENV=", \"MAX_THINKING_TOKENS\": \"0\""

# per-agent provider/auth override (runtime.json, gitignored; observatory-written). Emits the
# extra env keys — ANTHROPIC_BASE_URL/AUTH_TOKEN, the opus/sonnet/haiku model map, effort — to
# splice into THIS agent's settings.json env block, or nothing when the agent has no entry (it
# then falls through to the org's ambient default: "default = settings.json"). settings.json's
# env WINS over process env, so this per-home file is the ONE correct seam; a shell export
# before launch would be silently ignored. Token stays in .env; only its NAME is in runtime.json.
# Beneath the entry, the ORG's login (plan-10224 ORGAUTH): its .env's CLAUDE_CODE_OAUTH_TOKEN (a subscription, used
# when present), and ANTHROPIC_API_KEY ONLY when that .env opts in (ASTRYX_ORG_LOGIN=ANTHROPIC_API_KEY: metered).
# Exit 3 = the org's .env names a CLI with no launcher yet: refuse, never run claude in its place.
RENV=$("$ROOT/venv/bin/python" "$ROOT/src/astryx/core/runtime_env.py" "$AGENT") && RRC=0 || RRC=$?
if [ "$RRC" -eq 3 ]; then
  echo "spawn: $AGENT not spawned: its org's CLI has no launcher here (runtime_env said why above)" >&2
  exit 1
fi
if [ "$RRC" -ne 0 ]; then
  # several orgs: a runtime_env that failed must not quietly leave the agent on the host's ambient login (the owner's)
  if [ -n "$MULTI" ]; then echo "spawn: $AGENT not spawned: runtime_env failed (rc $RRC), so its login is unknown" >&2; exit 1; fi
  RENV=""
fi

# plan-9139 S1d (S0 D4, seed #45086): a TIER member's auto-memory goes to its own dir under tier/, never the shared
# one, set in THIS template because every spawn rewrites settings.json (so --resume reads it too). The label comes from
# the door's own reader over THIS tree's agents/; a label that can't be read (no charter, a malformed grant: it raises)
# is private here as well. Nothing goes in env: CLAUDE_CODE_DISABLE_AUTO_MEMORY=0 there would force memory back ON.
LBL=$("$ROOT/venv/bin/python" -c 'import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1] + "/src")
from astryx.security.release import label_of
print(json.dumps(sorted(label_of(sys.argv[2], Path(sys.argv[3]) / "agents"))))' "$ROOT" "$AGENT" "$ORGH" 2>/dev/null) \
  && LRC=0 || LRC=$?
MEMDIR=""
if [ "$LRC" -ne 0 ] || [ "$LBL" != "[]" ]; then
  MEMDIR=",
  \"autoMemoryDirectory\": \"$ORGH/tier/memory/$AGENT\""
  [ -z "$RENDER" ] && install -d -m 700 "$ORGH/tier/memory/$AGENT"
fi

# A long session compacts ITSELF at 80% of its window (CLAUDE_AUTOCOMPACT_PCT_OVERRIDE), before a full one costs the org
# its usage: the CLI knows its own size at every call, and nothing is typed into a box a person may be writing in.
# settings.json carries the agent's credential VALUE (runtime_env's splice: its login or key), so it is the agent's own,
# 0600, BEFORE a byte of it is written (medic 12364 R1): a shared 0664 file would hand every reader of the home its key
( umask 077; : > "$HOME_D/.claude/settings.json" ) && chmod 600 "$HOME_D/.claude/settings.json"
cat > "$HOME_D/.claude/settings.json" <<EOF
{
  "env": { "ASTRYX_AGENT": "$AGENT", "ASTRYX_HOME": "$ORGH", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"$TENV$RENV },
  "hooks": {
    "PreToolUse": [ { "matcher": "", "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/step.py", "timeout": 5 } ] } ],
    "PostToolUse": [ { "matcher": "", "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/step.py", "timeout": 5 } ] } ],
    "Stop": [ { "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/step.py", "timeout": 10 } ] } ],
    "StopFailure": [ { "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/step.py", "timeout": 5 } ] } ],
    "UserPromptSubmit": [ { "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/usage.py", "timeout": 15 } ] },
      { "hooks": [
      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/nudge.py", "timeout": 3 } ] } ]
  }$MEMDIR
}
EOF

# RENDER stops here: everything below reads the transcript/DB and starts the body.
if [ -n "$RENDER" ]; then echo "$AGENT rendered into $HOME_D (no side effects)"; exit 0; fi
if [ -n "$ARUN_RES" ]; then
  "$PY" "$ROOT/src/astryx/core/arun.py" ear "$HOME_D/.mcp.json" || { echo "spawn: $AGENT: could not mark its ear for arun" >&2; exit 1; }
  echo "$AGENT rendered for arun (its home; ear=arun, one body); arun runs it"
  exit 0
fi

# resume-first: a resident's life survives its process (GENESIS lesson, kept)
RESUME=""
TDIR="$HOME/.claude/projects/$(echo "$HOME_D" | tr / -)"
newest=$(ls -t "$TDIR"/*.jsonl 2>/dev/null | grep -v '/agent-' | head -1 || true)
# The session ID comes from the DB: step.py records every turn's session_id in `turns`,
# so the newest row IS this agent's current life (owner's design, 2026-09-29). The file
# must still exist — refresh.sh sets transcripts aside for a deliberate fresh boot, and a
# missing file means fresh, not a resume into nothing. turns is written at Stop and has
# known gaps (a compacted session can end with no turn row), so a strictly NEWER
# transcript on disk wins and says so. DB unreachable/empty → the newest transcript.
latest=""
sid=$(psql "$DSN" -tAc "SELECT session_id FROM turns WHERE agent='$AGENT' AND session_id IS NOT NULL ORDER BY ended_at DESC NULLS LAST LIMIT 1" 2>/dev/null || true)
if [ -n "$sid" ] && [ -f "$TDIR/$sid.jsonl" ]; then
  latest="$TDIR/$sid.jsonl"
  if [ -n "$newest" ] && [ "$newest" != "$latest" ] && [ "$newest" -nt "$latest" ]; then
    echo "  note: newer transcript than turns.session_id ($sid) — resuming $(basename "$newest" .jsonl)"
    latest="$newest"
  fi
else
  # DB empty, OR its session_id has no transcript (a non-persisted headless run under
  # this home still logs a turn — abstractor-4 booted fresh over a 13MB life this way,
  # 2026-10-09). A deliberate fresh boot needs no carve-out here: refresh.sh moves ALL
  # transcripts aside, so $newest is empty too.
  latest="$newest"
fi
# --resume <id> — NOT --continue, whose own "most recent conversation in this
# directory" heuristic can land on the wrong session. And no age gate:
# how long an outage lasted must not decide whether an agent keeps its memory (a >72h
# gate wiped every resident's context after a multi-day host outage, 2026-09-29).
# Deliberate fresh boots stay refresh.sh's job: it sets transcripts aside first, so
# $latest is empty here and the agent boots fresh. And no SIZE gate either: a resident
# never dies — it compacts and goes on (owner ruling 2026-10-09; a 10MB gate booted the
# seed fresh over a 48MB life after a 9-day outage). Size is compaction's problem, not
# a reason to forget.
if [ -n "$latest" ]; then RESUME=$(basename "$latest" .jsonl); fi

# model: charter line "Model: haiku|sonnet|opus" (default opus — owner's call;
# philosophers pin haiku in their charters, idle residents cost nothing anyway)
MODEL=$(grep -m1 '^Model:' "$CHARTER" | cut -d: -f2- | xargs || true)
MODEL=${MODEL:-opus}

# permissions: charter line "Permissions: relay" runs the resident WITHOUT bypass —
# every gated tool call opens a real approval prompt, which the channel server
# relays to the owner's chat ("yes <id>" / "no <id>", first answer wins; see
# claude/channel/permission in server.mjs). Default remains bypassPermissions:
# the full-trust fleet is the owner's ratified baseline, relay is per-charter.
PERM=$(grep -m1 '^Permissions:' "$CHARTER" | cut -d: -f2- | xargs || true)
PERMMODE=bypassPermissions
# must be EXPLICIT default, not merely omitted: the owner's user-level settings
# set defaultMode=bypassPermissions, and an absent flag inherits that
[ "$PERM" = "relay" ] && PERMMODE=default

if [ -n "$MULTI" ]; then
  # BUILT, never inherited (a3 BC-S3): `-e` can only add names, so the pane's command is the builder, which execs a
  # shell that reads no rc file. The pane's environ = the PASS classes of data/org_env.json + this org's home class.
  tmux new-session -d -s "$SESS" -c "$HOME_D" -- "$PY" "$ROOT/src/astryx/orgenv.py" exec --home "$ORGH" --agent "$AGENT" -- \
    bash --norc --noprofile
else
  tmux new-session -d -s "$SESS" -c "$HOME_D" -e "ASTRYX_HOME=$ROOT"
fi
# --strict-mcp-config + explicit --mcp-config: a resident's world is EXACTLY its
# own .mcp.json, nothing inherited. (strict alone ignores even the project file —
# that deafened the whole org once; the explicit flag is load-bearing.)
# ASTRYX_CLI: the harness is swappable — any CLI that speaks the same flags (claude,
# a fork, a wrapper that maps them). The org is agents-on-terminals, not a framework.
resolve_cli || { echo "$CLI_REFUSED"; exit 1; }
# --disallowedTools AskUserQuestion: a resident lives in a headless tmux pane no human
# watches, and AskUserQuestion is elicitation-class — it renders a terminal picker that
# BLOCKS on stdin and cannot be relayed to a channel, so an agent that calls it LATCHES
# its own body until someone opens the pane (cost the seed ~6h once). Deny it org-wide;
# agents ask the owner through the wire (a channel poll), never a local picker.
# THE LINE is the CLI adapter table's (plan-11859 U5, src/astryx/data/cli_adapters.json): its flags (the wire's channel,
# the permission mode, the strict MCP config, the AskUserQuestion deny) live in ONE row, and every value is shell-quoted,
# so a charter's Model: with a space, `;` or `$(…)` is one argument, never split or run (a2 #62560). No line, no spawn:
# a malformed table or a CLI with no launcher refuses here, never a line nobody declared.
LINE=$("$PY" "$ROOT/src/astryx/core/runtime_env.py" --launch --agent "$AGENT" --cli "$CLI" --model "$MODEL" --perm "$PERMMODE" \
  --mcp "$HOME_D/.mcp.json" ${RESUME:+--resume "$RESUME"}) || { echo "spawn: $AGENT not spawned: no launch line (runtime_env said why above)" >&2; exit 1; }
tmux send-keys -t "=$SESS:" "$LINE" Enter

# boot-dialog drain (research-preview channel confirmation + any first-run dialogs)
for i in $(seq 1 30); do
  sleep 2
  pane=$(tmux capture-pane -t "=$SESS:" -p 2>/dev/null || true)
  if grep -qE '❯ 1\.|Do you want|Yes, I accept' <<<"$pane"; then
    tmux send-keys -t "=$SESS:" "1" ; sleep 1; tmux send-keys -t "=$SESS:" Enter
  elif grep -qE '^\s*❯\s*$|bypass permissions' <<<"$pane"; then
    break
  fi
done
BOOT=$([ -n "$RESUME" ] && echo resumed || echo fresh)
# boot marker: a queryable session-start row (steps.kind='boot') so health patrols can
# compute session AGE. The philosophers' send path degrades on long CONTINUOUS sessions;
# the preventative clean-restart keys on now()-last_boot. One cheap row per spawn.
psql "$DSN" -qc "INSERT INTO steps (agent, kind, content) VALUES ('$AGENT', 'boot', 'session start (boot=$BOOT)')" 2>/dev/null || true
echo "$AGENT resident (tmux:$SESS, boot=$BOOT)"
