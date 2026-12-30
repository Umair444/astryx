#!/usr/bin/env python3
"""Oracle: the observatory's retire kills ONLY the named agent's tmux session (a3 #44075).

A bare `-t ax-<agent>` falls back to prefix/fnmatch matching when that session is gone, so the kill could take another
resident whose name extends it (abstractor-1 → abstractor-1x, p1 → p1-…). A PRIVATE tmux server (TMUX_TMPDIR in a temp
dir) holds the sessions, so no resident's real session is ever reachable from this test.
  the exact form kills nothing when only a prefix-match lives; the bare form does (the measured hazard, as a control);
  and retire passes the exact form
Exit 0 pass · 1 fail · 77 no tmux.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


if not shutil.which("tmux"):
    print("  SKIP  no tmux on PATH — VERIFIED NOTHING")
    sys.exit(77)

td = tempfile.mkdtemp(prefix="retire_tmux_")
os.environ["TMUX_TMPDIR"] = td                    # a private server: the real residents' sessions are unreachable
os.environ.pop("TMUX", None)


def tm(*a):
    return subprocess.run(["tmux", *a], capture_output=True, text=True, timeout=10)   # org-home: a private server (TMUX_TMPDIR above)


try:
    tm("new-session", "-d", "-s", "ax-zzp1x", "cat")
    r = tm("kill-session", "-t", "=ax-zzp1")
    check("the exact form `kill-session -t =ax-zzp1` with only ax-zzp1x alive kills NOTHING",
          r.returncode != 0 and tm("has-session", "-t", "=ax-zzp1x").returncode == 0, r.stderr)
    # ONE prefix match plus an unrelated session (a3's measured shape; two prefix matches would be ambiguous → refused)
    tm("new-session", "-d", "-s", "ax-unrelated", "cat")
    tm("kill-session", "-t", "ax-zzp1")          # the bare form: the measured hazard (a control, on the private server)
    check("CONTROL: the bare form `kill-session -t ax-zzp1` DOES kill the one prefix-matching session (ax-zzp1x)",
          tm("has-session", "-t", "=ax-zzp1x").returncode != 0 and tm("has-session", "-t", "=ax-unrelated").returncode == 0)
    obs = (REPO / "observatory" / "api" / "main.py").read_text()
    check("the observatory's retire passes the exact target (=ax-<name>), never the bare one",
          '"kill-session", "-t", f"=ax-{name}"' in obs and '"kill-session", "-t", f"ax-{name}"' not in obs)
finally:
    tm("kill-server")
    shutil.rmtree(td, ignore_errors=True)

print(f"\n{'ALL PASS' if not fails else f'FAIL: {len(fails)} arm(s)'}")
sys.exit(1 if fails else 0)
