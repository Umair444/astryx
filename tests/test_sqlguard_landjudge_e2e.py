#!/usr/bin/env python3
"""The land judge, run for real: a range that adds a SQL site, on top of TODAY's tree, graded by a real oracle on a real
fixture database. (test_sqlguard_landjudge.py holds its decisions one by one; until 12-26 this seat replayed an October commit,
which today's shim could no longer run in. A range built on HEAD can't age.)

A --shared clone of this repo (no write to it), A = HEAD:
  R1 B  = A + a module with one query, and an oracle that runs it over no row: REFUSED, naming the site; its trace is kept
  R2 B+ = B + the arm that gives the query a row too: PASS; its trace dir is gone
  R3 the costs are measured and printed
The clone has no .env (never linked): the admin DSN is resolved here and handed to the children by env, never printed.
Exit 0 pass · 1 fail · 77 no fixture DB or no .git (nothing verified)."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.security.sqlguard import landjudge as lj  # noqa: E402

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
MODULE, ORACLE, SITE = "src/astryx/zz_landjudge.py", "tests/test_zz_landjudge.py", "src/astryx/zz_landjudge.py::titles"
CODE = '''def titles(conn, state):
    return conn.execute("SELECT title FROM goals WHERE state = %s ORDER BY id", (state,)).fetchall()
'''
ORACLE_CODE = '''import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import psycopg
from astryx import zz_landjudge
from astryx.security.sqlguard.fixture import fixture_db
with fixture_db() as db, psycopg.connect(db["url"], autocommit=True) as c:
    assert zz_landjudge.titles(c, "open") == []
'''
ARM = '''    c.execute("INSERT INTO goals (title, owner, state) VALUES ('one', 'seed', 'open')")
    assert zz_landjudge.titles(c, "open") == [("one",)]
'''
fails = []


def arm(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {detail}"))
    if not ok:
        fails.append(name)


def git(r, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null", *a], cwd=r,
                          env=ENV, capture_output=True, text=True, check=True).stdout.strip()


def main() -> int:
    if not (REPO / ".git").exists():
        print("NOT SEARCHED: no .git (an extract): no range to build")
        return 77
    try:
        from astryx.security.sqlguard.fixture import live_dsn
        os.environ["ASTRYX_FIXTURE_ADMIN_DSN"] = live_dsn()      # the clone has no .env; children inherit it
    except Exception as e:                                       # noqa: BLE001
        print(f"NOT SEARCHED: no fixture admin DSN ({type(e).__name__}): the oracle needs the fixture DB")
        return 77
    with tempfile.TemporaryDirectory(prefix="lj-e2e-") as td:
        os.environ["TMPDIR"] = tempfile.tempdir = td             # the judge's work and traces land here, and go with it
        c = Path(td) / "c"
        subprocess.run(["git", "clone", "-q", "--shared", str(REPO), str(c)], env=ENV, check=True)
        a = git(c, "rev-parse", "HEAD")

        def judged(msg):
            git(c, "add", "-A")
            git(c, "commit", "-qm", msg)
            for d in Path(td).glob("landjudge-trace-*"):
                shutil.rmtree(d)
            lines = []
            rc = lj.land_judge(a, git(c, "rev-parse", "HEAD"), c, [ORACLE], log=lines.append)
            print("\n".join(f"    | {x}"[:300] for x in lines))
            return rc, lines, list(Path(td).glob("landjudge-trace-*"))

        (c / MODULE).write_text(CODE)
        (c / ORACLE).write_text(ORACLE_CODE)
        rc, lines, kept = judged("a query, driven over no row")
        named = [x for x in lines if f"R-NEW-introduced {SITE}" in x]
        arm("R1 a query its oracle never gives a row is REFUSED, by name", rc == 1 and len(named) == 1
            and any("land judge: REFUSED" in x for x in lines), f"rc={rc} {lines[-3:]}")
        arm("R1 ...and its trace is kept, to reproduce it from", len(kept) == 1, kept)
        with (c / ORACLE).open("a") as f:
            f.write(ARM)
        rc, lines, kept = judged("the arm that gives it one")
        arm("R2 driven over no row and over one, it PASSES", rc == 0 and "land judge: PASS" in lines[-1], f"rc={rc} {lines[-3:]}")
        arm("R2 ...and its trace is gone (removed on green)", not kept, kept)
        arm("R3 the costs are printed", any("cost (D8)" in x for x in lines), lines)
    print("PASS: the land judge on a real range (0 failing)" if not fails else f"FAIL: {len(fails)} arm(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
