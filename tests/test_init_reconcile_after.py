#!/usr/bin/env python3
"""Oracle: init.sh's reconciler holds a node behind the boundary it needs, and the units' account is never empty.

  R1 a halt node red (login), a node marked `interior:login` (seed) is not acted: it is reported as waiting on it,
     and the pass still ends rc 0 (a boundary is the human's, not a stall)
  R2 the halt node green: the same node is acted
  R3 USER unset (docker exec, cron, some sudo): init.sh's preamble names the account (an empty User= wrote empty units)
  R4 the seed node judges the body, not the session: a pane whose claude exited (its shell left) is red; a pane
     running claude is green (a private tmux server; skipped without tmux or the venv)
"""
import os
import shutil
import tempfile
import re
import subprocess
import sys
from pathlib import Path

INIT = Path(__file__).resolve().parent.parent / "init.sh"
src = INIT.read_text()
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


m = re.search(r"^reconcile\(\) \{.*?^\}$", src, re.S | re.M)
check("R0 reconcile() is defined", m is not None)
nodes = re.search(r"^RECONCILE_NODES=\((.*?)\)", src, re.S | re.M)
check("R0 the seed acts only once login is green", nodes is not None and '"seed|interior:login"' in nodes.group(1))


def run(login_ok):
    prog = f"""say() {{ echo "$*"; }}
{m.group(0)}
RECONCILE_NODES=("login|halt" "seed|interior:login")
_chk_login() {{ {'true' if login_ok else 'false'}; }}
_chk_seed() {{ [ -e "$T/seed" ]; }}
_act_seed() {{ echo acted >> "$T/acts"; : > "$T/seed"; }}
T=$(mktemp -d); reconcile; rc=$?; cat "$T/acts" 2>/dev/null; echo "BOUNDARY=[$RECONCILE_BOUNDARY]"; rm -rf "$T"; exit $rc"""
    return subprocess.run(["bash", "-c", prog], capture_output=True, text=True, timeout=30)


if m:
    r = run(False)
    check("R1 login red: the seed is not acted", "acted" not in r.stdout, r.stdout)
    check("R1 ...it is named as waiting on login", "seed(waits-on-login)" in r.stdout and " login" in r.stdout, r.stdout)
    check("R1 ...and the pass ends rc 0", r.returncode == 0, f"rc {r.returncode} {r.stdout[-200:]}")
    r = run(True)
    check("R2 login green: the seed is acted", "acted" in r.stdout and r.returncode == 0, r.stdout)

pre = src.split("# >>> self dir", 1)[0]
r = subprocess.run(["env", "-u", "USER", "bash", "-c", pre.replace("set -euo pipefail", "set -eu") + '\necho "U=$USER"'],
                   capture_output=True, text=True, timeout=30)
check("R3 USER unset: the preamble names the account", re.search(r"^U=\S+$", r.stdout, re.M) is not None,
      r.stdout + r.stderr)

sm = re.search(r"^_seed_shell_only\(\) \{.*?^_chk_seed\(\) \{[^\n]*\}$", src, re.S | re.M)
check("R4 _seed_shell_only and _chk_seed are defined", sm is not None)
venv = INIT.parent / "venv" / "bin" / "python"
if sm and shutil.which("tmux") and venv.exists():
    def seed(cmd):
        """_chk_seed's run over an ax-seed holding `cmd`, on a server of its own: one restarted on a socket meets the old
        one still going down ("server exited unexpectedly", 2 runs in 3)."""
        with tempfile.TemporaryDirectory() as td:
            env = {k: v for k, v in os.environ.items() if k != "TMUX"} | {"TMUX_TMPDIR": td}
            try:
                subprocess.run(["tmux", "new-session", "-d", "-s", "ax-seed", *cmd], env=env, check=True)   # org-home: a private server (TMUX_TMPDIR is this call's)
                return subprocess.run(["bash", "-c", sm.group(0) + "\nsleep 1; _chk_seed"], cwd=INIT.parent, env=env,
                                      capture_output=True, text=True, timeout=60)
            finally:
                subprocess.run(["tmux", "kill-server"], env=env, capture_output=True)   # org-home: a private server (TMUX_TMPDIR is this call's)
    r = seed([])
    check("R4 a pane holding only its shell is red", r.returncode != 0, r.stderr[-200:])
    r = seed(["bash -c 'exec -a claude sleep 30'"])
    check("R4 a pane running claude is green", r.returncode == 0, r.stderr[-200:])
else:
    print("  SKIP  R4 (no tmux or no venv here)")

# R5 the runtime's unit rides the sudo line only when it names a non-root account (arun <=1.7.1 wrote no User=)
um = re.search(r"^_runit_ok\(\) \{.*$", src, re.M)
check("R5 _runit_ok is defined, and the sudo line is gated on it", um is not None and '_runit_ok "$ru"' in src)
if um:
    with tempfile.TemporaryDirectory() as td:
        for body, want in (("[Service]\nUser=alice\n", 0), ("[Service]\nExecStart=/x\n", 1), ("[Service]\nUser=root\n", 1),
                           ("[Service]\nUser=\n", 1)):
            f = Path(td) / "u"; f.write_text(body)
            r = subprocess.run(["bash", "-c", um.group(0) + f'\n_runit_ok "{f}"'], capture_output=True, timeout=30)
            check(f"R5 {body.splitlines()[1]!r}: {'installs' if want == 0 else 'refused'}", (r.returncode == 0) == (want == 0))

print(f"\n{'FAIL' if fails else 'PASS'}: reconcile waits on its boundary; units name an account ({len(fails)} failing)")
sys.exit(1 if fails else 0)
