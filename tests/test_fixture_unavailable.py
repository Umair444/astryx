#!/usr/bin/env python3
"""Oracle: a fixture gate with no database is NOT SEARCHED on a committed-only tree, BROKEN on a live host, and never a
traceback (seed #54113: on a CI runner with deps but no postgres, test_trigger_tombstone and test_wake_chokepoint raised
FixtureUnavailable uncaught, so tests.yml could not install deps).

The axis is SET: each gate runs in a copy of this tree's TRACKED files (so no .env, the fixture's only DSN source, and no
triggers/), with ASTRYX_DSN unset:
  U1 test_trigger_tombstone  → 77, says NOT SEARCHED, no traceback
  U2 test_wake_chokepoint    → 77, says NOT SEARCHED, no traceback
  U3 the same tree with triggers/ present (a LIVE host) → 1, says BROKEN (the control: 77 there would switch the
     guard off quietly)
  U4 the chokepoint with its A24 control already RED, no database, committed-only tree → 1, names it (a4 #55279:
     a real RED read as NOT SEARCHED on CI)
  U5 the admin DSN passed by env (ASTRYX_FIXTURE_ADMIN_DSN), still no .env → the gate RUNS, 0 (medic, seed #60093)
  U6 a FIXTURE DSN in that variable → 1, refused by name: it never becomes the admin, and never reads as 77
  U7 a present .env wins over that variable: it's the no-.env path only (steward #60156 A1)
  U8 a batch fixture whose admin connect fails leaves NO member, so the batch closes without a DSN (e52acd4: the
     never-created member made close() raise LookupError from an oracle's finally, masking its 77; seed #61038)
  U9 test_schema_parity, that finally's oracle, on a committed-only tree → 77, no traceback (CI's symptom)
  U10 gate_db, the one line a gate needs for all of this: 77 on a committed-only tree, 1 after a red arm or on a live host
ESTATE_SRC points at a mutant estate.py (tests/mutants_fixture_unavailable.py). Exit 0 pass · 1 fail · 77 not run (no psycopg).
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GATES = ("tests/test_trigger_tombstone.py", "tests/test_wake_chokepoint.py")
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


# The axis is deps PRESENT, database ABSENT (CI's runner). Without psycopg both gates stop at their own deps skip and
# never reach the fixture, so nothing here could be verified: say so (77), never a FAIL (pushed_tree_check's bare python3).
if subprocess.run([sys.executable, "-c", "import psycopg"], capture_output=True).returncode != 0:
    print(f"NOT RUN: {sys.executable} has no psycopg, so neither gate can reach its fixture. Nothing was verified here.")
    sys.exit(77)

ge = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
ls = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, env=ge)
if ls.returncode != 0:      # a `git archive` extract: no index to copy the committed-only tree from, so nothing to verify
    print(f"NOT RUN: {REPO} is not a git checkout, so there's no tracked set to build the test tree from. Nothing was verified here.")
    sys.exit(77)
tracked = ls.stdout
with tempfile.TemporaryDirectory(prefix="fxu-") as td:
    tree = Path(td) / "tree"
    for rel in tracked.decode(errors="replace").split("\0"):
        src = REPO / rel
        if rel and src.is_file() and not src.is_symlink():
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tree / rel)
    if os.environ.get("ESTATE_SRC"):                            # a mutant estate.py (tests/mutants_fixture_unavailable.py)
        shutil.copy2(os.environ["ESTATE_SRC"], tree / "src/astryx/security/sqlguard/estate.py")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("ASTRYX_DSN", "ASTRYX_SQLGUARD", "ASTRYX_FIXTURE_ADMIN_DSN", "ASTRYX_TEST_DSN", "GIT_")) and k != "ESTATE_SRC"}

    def run(gate, extra=None):
        r = subprocess.run([sys.executable, str(tree / gate)], cwd=tree, env={**env, **(extra or {})},
                           capture_output=True, text=True, timeout=300)
        return r.returncode, r.stdout + r.stderr

    check("the copy is a committed-only tree (no .env, no triggers/)",
          not (tree / ".env").exists() and not (tree / "triggers").exists())
    for n, gate in enumerate(GATES, 1):
        rc, out = run(gate)
        check(f"U{n} {gate} with no database on a committed-only tree → 77, NOT SEARCHED, no traceback",
              rc == 77 and "NOT SEARCHED" in out and "Traceback" not in out, f"rc {rc}: {out[-300:]}")
    # U4: a gate that graded an arm RED before asking for the fixture is RED (1), never NOT SEARCHED, on CI's tree too.
    # The copied chokepoint's own A24 counter is broken (count every say as durable), so its pre-fixture control fails.
    wake = tree / "tests/test_wake_chokepoint.py"
    orig = wake.read_text()
    sig = "def is_durable_say(node) -> bool:\n"
    check("U4 premise: the chokepoint's A24 counter is where this arm breaks it", orig.count(sig) == 1)
    wake.write_text(orig.replace(sig, sig + "    return True\n"))
    rc, out = run("tests/test_wake_chokepoint.py")
    wake.write_text(orig)
    check("U4 control: the broken counter fails the A24 control (the arm reaches the line it claims)",
          "FAIL  A24 control" in out, out[-300:])
    check("U4 an arm already RED, then no database, on a committed-only tree → 1, names it, no traceback",
          rc == 1 and "RED before the fixture" in out and "A24 control" in out.split("RED before the fixture")[-1]
          and "Traceback" not in out, f"rc {rc}: {out[-300:]}")
    # U5/U6: the admin DSN passed by env, ASTRYX_FIXTURE_ADMIN_DSN (a worktree holds no .env, and the live one is never
    # linked into it, seed #59548). U6 first: a fixture DSN there is refused loud (1, named), never used as the admin.
    rc, out = run(GATES[0], {"ASTRYX_FIXTURE_ADMIN_DSN": "postgresql://nobody@127.0.0.1:1/astryx_fx_nobody"})
    check("U6 a fixture DSN in ASTRYX_FIXTURE_ADMIN_DSN, no .env → 1, refused by name, never 77",
          rc == 1 and "ASTRYX_FIXTURE_ADMIN_DSN names a fixture database" in out, f"rc {rc}: {out[-300:]}")
    admin = subprocess.run([sys.executable, str(REPO / "src/astryx/config.py"), "get", "ASTRYX_DSN"], cwd=REPO,
                           capture_output=True, text=True).stdout.strip()   # the ONE resolver: env first, then the .env
    if admin:
        rc, out = run(GATES[0], {"ASTRYX_FIXTURE_ADMIN_DSN": admin})
        check(f"U5 {GATES[0]} with the admin DSN by env and no .env → it RUNS (0), not NOT SEARCHED",
              rc == 0 and "NOT SEARCHED" not in out, f"rc {rc}: {out[-300:]}")
    else:
        print("  NOTE  U5 not run: no admin DSN on this host (the U6 refusal above still decides its half)")
    # U7: a present .env wins over the variable (steward #60156 A1: a stale export must not re-point a live tree's
    # admin). Asked of live_dsn() itself, with placeholder DSNs on port 1: no database is touched, no real DSN is copied.
    (tree / ".env").write_text("ASTRYX_DSN=postgresql://u7@127.0.0.1:1/from_the_file\n")
    try:
        r = subprocess.run([sys.executable, "-c", "from astryx.security.sqlguard import fixture; print(fixture.live_dsn())"],
                           cwd=tree, env={**env, "PYTHONPATH": str(tree / "src"),
                                          "ASTRYX_FIXTURE_ADMIN_DSN": "postgresql://u7@127.0.0.1:1/from_the_variable"},
                           capture_output=True, text=True, timeout=60)
    finally:
        (tree / ".env").unlink()
    check("U7 a present .env wins over ASTRYX_FIXTURE_ADMIN_DSN (the variable is the no-.env path only)",
          r.stdout.strip().endswith("/from_the_file"), f"rc {r.returncode}: {(r.stdout + r.stderr)[-300:]}")
    # U8/U9 (seed #61038, steward #61051): pinned here so a revert of e52acd4 goes red at land, not first in public CI
    r = subprocess.run([sys.executable, "-c",
                        "from astryx.security.sqlguard import fixture as F\n"
                        "B = F.Batch()\n"
                        "try:\n"
                        "    with F.fixture_db(lifetime='batch', batch=B): pass\n"
                        "except F.FixtureUnavailable: pass\n"
                        "print('members', len(B.members)); B.close(); print('closed')"],
                       cwd=tree, env={**env, "PYTHONPATH": str(tree / "src")}, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    check("U8 a batch fixture whose admin connect failed leaves no member, and the batch closes with no DSN",
          r.returncode == 0 and "members 0" in out and "closed" in out and "Traceback" not in out,
          f"rc {r.returncode}: {out[-300:]}")
    rc, out = run("tests/test_schema_parity.py")
    check("U9 tests/test_schema_parity.py with no database on a committed-only tree → 77, NOT SEARCHED, no traceback",
          rc == 77 and "NOT SEARCHED" in out and "Traceback" not in out, f"rc {rc}: {out[-300:]}")
    asks = lambda failed: subprocess.run([sys.executable, "-c", "from astryx.security.sqlguard.fixture import gate_db\n"   # noqa: E731
                                          f"with gate_db('g', {failed!r}): print('ran')"], cwd=tree, capture_output=True, text=True,
                                         env={**env, "PYTHONPATH": str(tree / "src")}, timeout=60)
    said = lambda r: (r.returncode, "ran" in r.stdout, "Traceback" in r.stderr)   # noqa: E731
    clone, after_red = said(asks([])), asks(["the red arm"])
    check("U10 gate_db with no database on a committed-only tree → 77, no traceback", clone == (77, False, False), clone)
    check("U10 …after a red arm → 1, naming it", said(after_red) == (1, False, False) and "the red arm" in after_red.stdout, after_red.stdout[-300:])
    (tree / "triggers").mkdir()
    check("U10 …on a live host → 1", said(asks([])) == (1, False, False), said(asks([])))
    for gate in GATES:
        rc, out = run(gate)
        check(f"U3 {gate} with no database on a LIVE host (triggers/ present) → 1, BROKEN",
              rc == 1 and "BROKEN" in out and "Traceback" not in out, f"rc {rc}: {out[-300:]}")

print()
print("PASS: a fixture gate with no database is 77 on a committed-only tree and 1 on a live host" if not fails
      else f"FAIL ({len(fails)}): " + "; ".join(fails))
sys.exit(1 if fails else 0)
