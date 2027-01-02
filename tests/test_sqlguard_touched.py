#!/usr/bin/env python3
"""Oracle: sqlguard's frozen list (abstractor-1 80625): a listed site is excused only while its function is the code that was
listed, and the list is frozen once. A temp repo and synthetic reports: no database, no run.

  F  the fingerprint: a parameter, a branch, a decorator, an inner function move it; a comment, a blank line, another function,
     the file's place of it don't; a lambda is its function's; every function the real inventory names has one
  E  enforce: an untouched listed site is quiet; its function edited, it is R-TOUCHED; a row with no digest is, once there is a baseline
  B  baseline: lists what is below RESPONSIVE and never what nobody searched; a second one is refused
  D  the debt: a listed site observed below its row's rung is R-FELL, as is a row whose rung isn't one; level, above and
     unsearched are quiet. admit takes the fallen one at the rung the run saw, and never one that didn't fall
  A  admit: takes a touched site again with a reason, and refuses an untouched listed one
Exit 0 pass · 1 fail."""
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
T = tempfile.TemporaryDirectory(prefix="sqlguard-touched-")
ROOT = Path(T.name)
subprocess.run(["git", "init", "-q", str(ROOT)], check=True)
os.environ["ASTRYX_SQLGUARD_ROOT"] = str(ROOT)
from astryx.security.sqlguard import enforce, ledger, touched  # noqa: E402

fails = 0
SEP = "\x1f"
CODE = '''import os
X = 1


class C:
    @staticmethod
    def m(c, a):
        # a note
        if a:
            return c.execute("select 1 from t")
        return sorted(a, key=lambda r: c.execute("select 2 from t"))


def other(c):
    return c.execute("select 3 from t")
'''


def arm(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {detail}"))


def write(text, rel="m.py"):
    (ROOT / rel).write_text(text)
    touched._spans.cache_clear()


def refused(f, *a):
    try:
        f(*a)
    except SystemExit as e:
        return str(e)
    return ""


M, LAM, OTH, MOD = (f"m.py::{q}{SEP}{s}" for q, s in (("C.m", "select 1 from t"), ("C.m.<locals>.<lambda>", "select 2 from t"),
                                                     ("other", "select 3 from t"), ("<module>", "select 4 from t")))
print("F the fingerprint")
write(CODE)
was = {k: touched.fingerprint(k) for k in (M, LAM, OTH, MOD)}
arm("found for a method, a lambda in it, a function and the module", all(was.values()) and was[M] == was[LAM] and len(set(was.values())) == 3, was)
for what, a, b in (("a parameter", "def m(c, a):", "def m(c, a=None):"), ("a branch", "if a:", "if not a:"),
                   ("a decorator", "@staticmethod", "@classmethod"), ("the inner lambda", 'key=lambda r:', 'key=lambda q:')):
    write(CODE.replace(a, b))
    arm(f"{what} moves it, and no other function's", touched.fingerprint(M) != was[M] and touched.fingerprint(OTH) == was[OTH])
write("# new first line\n" + CODE.replace("        # a note\n", "\n        # another note\n"))
arm("a comment, a blank line, its place in the file don't", {k: touched.fingerprint(k) for k in (M, OTH, MOD)} == {k: was[k] for k in (M, OTH, MOD)})
write(CODE.replace("X = 1", "X = 2"))
arm("the module's own code moves <module>'s alone", touched.fingerprint(MOD) != was[MOD] and touched.fingerprint(M) == was[M])
arm("a function that isn't there has none", touched.fingerprint(f"m.py::gone{SEP}x") is None and touched.fingerprint(f"no.py::f{SEP}x") is None)

STAMP = {"commit": "c" * 40}
ledger.evidence.stamp = lambda *a, **k: STAMP
ledger.evidence.compare = lambda a, b: []


def rep(**rungs):
    sites = {k: {"rung": r} for k, r in rungs.items()}
    return {"sites": sites, "covering": {}, "gates": {}, "extractors": {}, "blind": [], "run_not_searched": [], "stamp": STAMP}


def said(led, r, where="red"):
    """What enforce says there, each line as its rule and the site's function."""
    out = enforce.enforce("", ledger=led, dsn="postgresql://nobody@127.0.0.1:1/none", rep=r)
    return [x.split(" ", 1)[0] + " " + x.split("::", 1)[1].split(" ")[0].rstrip(":") for x in out[where] if "::" in x]


red = said


print("B baseline")
write(CODE)
d, lp = ROOT / "run", ROOT / "ledger.json"
d.mkdir()
R = rep(**{M: "UNEXECUTED", OTH: "RESPONSIVE", MOD: "NOT SEARCHED"})
(d / "report.json").write_text(json.dumps(R))
lp.write_text(json.dumps({"header": {}, "rows": {}, "covering": {}, "extractors": {}}))
n = ledger.baseline(str(d), lp)
led = json.loads(lp.read_text())
arm("lists the site below RESPONSIVE with its digest, never the RESPONSIVE or the unsearched one", n == 1 and list(led["rows"]) == [M]
    and led["rows"][M]["fn"] == was[M] and led["header"]["baseline"]["commit"] == "c" * 40, led)
arm("a second baseline is refused: new debt is admitted, with a reason", "the baseline is" in refused(ledger.baseline, str(d), lp))

print("E enforce")
arm("a listed site whose function is as it was: quiet", red(led, R) == [], red(led, R))
write(CODE.replace("if a:", "if not a:"))
arm("its function edited, its SQL the same: R-TOUCHED", red(led, R) == ["R-TOUCHED C.m"], red(led, R))
bare = json.loads(json.dumps(led))
bare["rows"][M].pop("fn")
arm("a row with no digest is R-TOUCHED once there is a baseline", red(bare, R) == ["R-TOUCHED C.m"], red(bare, R))
bare["header"].pop("baseline")
arm("...and as before without one", red(bare, R) == [], red(bare, R))
arm("a new site is still R-NEW", red(led, rep(**{f"m.py::other{SEP}select 9 from t": "UNEXECUTED", M: "RESPONSIVE"}))[0] == "R-NEW other")

print("A admit")
arm("the touched site is admitted again, with a reason", not refused(ledger.admit, str(d), ledger.privacy.label(M), "why", lp)
    and red(json.loads(lp.read_text()), R) == [], json.loads(lp.read_text())["rows"])
arm("an untouched listed one is refused", "already listed" in refused(ledger.admit, str(d), ledger.privacy.label(M), "why", lp))

print("D the debt")


def listed(debt, rung):
    """(what enforce says of a site listed at `debt` and observed at `rung`, what admit says, the debt then listed)."""
    r = rep(**{M: rung})
    lp.write_text(json.dumps({"header": {}, "covering": {}, "extractors": {},
                              "rows": {M: {"debt": debt, "reason": "seed", "fn": touched.fingerprint(M)}}}))
    (d / "report.json").write_text(json.dumps(r))
    said = red(json.loads(lp.read_text()), r)
    return said, refused(ledger.admit, str(d), ledger.privacy.label(M), "why", lp), json.loads(lp.read_text())["rows"][M]["debt"]


DDL = "EXECUTED/FIXTURE-DDL"
for debt, rung in (("EXECUTED", "UNEXECUTED"), ("EXECUTED", DDL), (DDL, "UNEXECUTED"), ("FIXTURE-DDL", DDL)):
    got = listed(debt, rung)
    arm(f"listed {debt}, observed {rung}: R-FELL, and admitted at what the run saw", got == (["R-FELL C.m"], "", rung), got)
for debt, rung in (("EXECUTED", "EXECUTED"), ("UNEXECUTED", "EXECUTED"), ("EXECUTED", "NOT SEARCHED"), ("NOT-SEARCHED-AT-SEED", "UNEXECUTED")):
    got = listed(debt, rung)
    arm(f"listed {debt}, observed {rung}: quiet, and not admitted again", got == ([], "refusing: already listed", debt), got)
led = {"header": {}, "covering": {}, "rows": {M: {"debt": "EXECUTED", "reason": "seed", "fn": touched.fingerprint(M)}},
       "extractors": {"tests/x.py": {"gates": ["gx"], "listed_since": datetime.date.today().isoformat()}}}
r = {**rep(**{M: DDL}), "covering": {M: ["gx"]}, "extractors": {"tests/x.py": ["gx"]}}
arm("a fall to FIXTURE-DDL that a listed extractor explains is reported, not red", (said(led, r), said(led, r, "report")) == ([], ["EX3 C.m"]),
    (said(led, r), said(led, r, "report")))
T.cleanup()

print("F on the real tree")
r = subprocess.run([sys.executable, "-W", "ignore", "-c", "import sys; sys.path.insert(0, 'src')\nfrom astryx.security.sqlguard import inventory, touched\n"
                    "f = list(inventory.build()['functions'])\nprint(len(f), [k for k in f if touched.fingerprint(k + chr(31)) is None])"],
                   cwd=REPO, capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "ASTRYX_SQLGUARD_ROOT"})
arm("every function the inventory names has a fingerprint", r.stdout.strip().endswith("[]") and int(r.stdout.split()[0] or 0) > 300, r.stdout[-600:] + r.stderr[-300:])
print(f"{'FAIL' if fails else 'PASS'}: sqlguard touched ({fails} failing)")
sys.exit(1 if fails else 0)
