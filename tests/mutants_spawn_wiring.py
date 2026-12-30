"""Authored mutants for scripts/spawn.sh's goal-4227 wiring (the registry door + the tool nudge),
run by devtools/mutation_probe.py.

    venv/bin/python devtools/mutation_probe.py tests/mutants_spawn_wiring.py

Each is a plausible way the wiring breaks while the file still looks right: the nudge moved into usage.py's group,
or given usage.py's longer timeout. (Who gets which tool server is mcp/registry.json's: tests/mutants_mcp_servers.py.) The Q mutants each remove ONE --render guard: a
render that writes the DB, starts tmux, refuses a live agent, writes the REAL home, loosens its
permissions, or can land a token inside the repo. The oracle runs spawn.sh against shims, so
even a guard-less mutant starts nothing real.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

SUBJECT = REPO / "scripts" / "spawn.sh"
ORACLE = REPO / "tests" / "test_spawn_wiring.py"
ENV = "SPAWN_SRC"

MUTANTS = {
    # Same group as usage.py: the nudge then shares usage.py's entry, the layout a4 excluded (W1).
    "P3 the nudge shares usage.py's group":
        ('"timeout": 15 } ] },\n      { "hooks": [\n      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/nudge.py"',
         '"timeout": 15 },\n      { "type": "command", "command": "$ROOT/venv/bin/python $ROOT/hooks/nudge.py"'),
    "P4 the nudge gets usage.py's timeout":
        ('hooks/nudge.py", "timeout": 3 }', 'hooks/nudge.py", "timeout": 15 }'),

    "P5 no resident compacts itself":
        (', "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "80"', ''),

    "Q1 render writes the heartbeat trigger row":
        ('[ -z "$RENDER" ] && psql "$DSN" -qc "INSERT INTO triggers (agent, name, schedule, kind, next_fire)\n',
         'psql "$DSN" -qc "INSERT INTO triggers (agent, name, schedule, kind, next_fire)\n'),
    "Q2 render stops at 'already resident'":
        ('if [ -z "$RENDER" ] && tmux has-session -t "=$SESS"', 'if tmux has-session -t "=$SESS"'),
    "Q3 render falls through to the body (tmux, claude, boot row)":
        ('if [ -n "$RENDER" ]; then echo "$AGENT rendered into $HOME_D (no side effects)"; exit 0; fi',
         'true'),
    "Q4 render writes the REAL home":
        ('[ -n "$RENDER" ] && HOME_D="$OUT"', 'true'),
    "Q5 render without umask 077":
        ('  umask 077\n', ''),
    "Q6 render into the repo allowed":
        ('    "$(realpath -m "$ROOT")"/*|"$(realpath -m "$ORGH")"/*) echo "spawn --render: <outdir> must be outside the repo and the org\'s HOME ($OUT)"; exit 1;;',
         '    /nonexistent-zz/*) exit 1;;'),
    "Q7 render runs the live-body pgrep guard":
        ('if [ -z "$RENDER" ] && [ -z "$ARUN_RES" ] && ! tmux has-session -t "=ax-$AGENT"', 'if [ -z "$ARUN_RES" ] && ! tmux has-session -t "=ax-$AGENT"'),
    # Create, THEN check: a refused render still leaves a directory inside the repo.
    "Q8 outdir created before the inside-repo check":
        ('  umask 077\n  OUT="$(realpath -m "$OUT")"', '  umask 077\n  mkdir -p "$OUT"\n  OUT="$(realpath -m "$OUT")"'),

    # The pre-fix shape, exactly: no existence check and `mkdir -p`. (Removing only the check
    # is masked by the plain mkdir, which also refuses an existing dir: two layers.)
    # An existing outdir accepted: render truncates what's there (the owner's ~/.claude/settings.json
    # via `--render seed ~`) and the dir keeps its own permissions (abstractor-4, review #4).
    "Q9 an existing outdir accepted":
        ('  [ -e "$OUT" ] && { echo "spawn --render: <outdir> must not exist; render creates it fresh ($OUT)"; exit 1; }\n  mkdir "$OUT"',
         '  mkdir -p "$OUT"'),
}
