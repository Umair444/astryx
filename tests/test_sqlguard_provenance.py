#!/usr/bin/env python3
"""Oracle: whose SQL a traced statement is, and which test builds a database of its own (sqlguard/judge.py). Pure records,
no database.
  P1 production code ran a text the inventory doesn't know → blind, also when a test called it
  P2 no production code on the stack → the oracle's own: a test's composed text, a frameless child program or lambda,
     and what a test hands the applier
  P3 a production text keeps its answer: owned → site; run by a test itself → direct
  P4 the census P2 rests on: no production function returns a driver call without awaiting it, so production SQL always has
     its own frame on the stack when it runs (direct returns only: a partial or a returned lambda would escape it)
  E1 a table a test's own statement creates names the test; one it hands the applier, or a statement that failed, doesn't
  E2 the database's name sorts it: fixture_db's (added to, so the whole-database stamp is spoiled) or the test's own
Exit 0 · 1."""
import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx.security.sqlguard import inventory, judge  # noqa: E402

fails = []


def check(name, got, want):
    print(f"  {'PASS' if got == want else 'FAIL'}  {name}" + ("" if got == want else f"\n        got {got!r}, want {want!r}"))
    if got != want:
        fails.append(name)


T, PROD, APPLY = ["tests/test_x.py", "main", 3], ["src/astryx/a.py", "f", 9], [judge.APPLIER, "fixture_db", 7]
FNS = {"src/astryx/a.py::g": {"sites": {"select 1 from goals"}, "unresolved": []}}


def kind(text, *frames):
    rec = {"t": text, "frames": list(frames)}
    got = judge.attribute(rec, FNS, {})[2]
    return "oracle" if got == "blind" and not judge.by_production(rec) else got


check("P1 production code, unknown text: blind", kind("select 9 from goals", PROD), "blind")
check("P1 …also when a test called it", kind("select 9 from goals", PROD, T), "blind")
check("P2 a test's own composed text", kind("select 9 from goals", T), "oracle")
check("P2 no frame at all: a child program, a lambda's coroutine", kind("select 9 from goals"), "oracle")
check("P2 what a test hands the applier", kind("insert into goals values (1)", APPLY, T), "oracle")
check("P3 an owned text is its site", kind("select 1 from goals", ["src/astryx/a.py", "g", 2], T), "site")
check("P3 a production text a test runs itself is direct", kind("select 1 from goals", T), "direct")


DRIVER = {"fetch", "fetchrow", "fetchval", "execute", "executemany"}
files = list(inventory._py_files(include_tests=False))          # production, as the guard itself lists it
returns = [(p.name, n.lineno, n.value.func.attr) for p in files for n in ast.walk(ast.parse(p.read_text(errors="replace")))
           if isinstance(n, ast.Return) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute)]
check("P4 no production function returns an un-awaited driver call", [r for r in returns if r[2] in DRIVER], [])
check("P4 …and the census looked", len(files) > 100 and len(returns) > 100, True)


def maker(*frames, ok=True):
    return judge.maker_of({"t": "create table messages (id int)", "ok": ok, "frames": list(frames)})


check("E1 a test's own CREATE, through production code too", maker(PROD, T), "tests/test_x.py")
check("E1 …never what it handed the applier", maker(APPLY, T), None)
check("E1 …nor one that failed", maker(PROD, T, ok=False), None)
check("E2 a fixture_db database", judge.in_fixture({"db": "astryx_fx_r1_ab"}), True)
check("E2 …any other is its own", [judge.in_fixture({"db": d}) for d in ("astryx_own_1", "astryx", None)], [False] * 3)

print(f"FAIL ({len(fails)})" if fails else "PASS")
sys.exit(1 if fails else 0)
