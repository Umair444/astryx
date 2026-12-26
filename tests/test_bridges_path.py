"""Oracle: nothing runs with bridges/ itself on python's path. A bridge is named after its channel, so bridges/email.py stands in
for the standard library's `email` there, and httpx, asyncpg and most of the rest stop importing (the gateway, 2026-12-26). Every
service and test names a bridge through its package, from the repo root.

  B1 the hazard is real: such a name exists, and an import from inside bridges/ meets it
  B2 no unit, launcher or tracked python puts bridges/ on the path; the matcher sees each form it looks for

Run: venv/bin/python tests/test_bridges_path.py · Exit 0 · 1"""
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FAILS = []


def arm(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    FAILS.extend([] if ok else [name])


ON_PATH = re.compile(r"""WorkingDirectory=\S*/bridges\s*$ | start_svc\s+\S+\s+\S+\s+"\$ROOT/bridges"
                      | sys\.path\.(?:insert|append)\([^\n]*["'/]bridges["']\s*\) | cwd=[^,\n]*["'/]bridges["']
                      | PYTHONPATH[^\n]*["'/]bridges["'\s:]""", re.X | re.M)
taken = sorted(p.stem for p in (REPO / "bridges").glob("*.py") if p.stem in sys.stdlib_module_names)
r = subprocess.run([sys.executable, "-c", "import email.message"], cwd=REPO / "bridges", capture_output=True, text=True)
arm("B1 a bridge's name is a standard library module's, and wins from inside bridges/", taken == ["email"] and r.returncode != 0, (taken, r.returncode))
forms = ('WorkingDirectory=$PWD/bridges\n', 'start_svc g 1 "$ROOT/bridges" "x"\n', 'sys.path.insert(0, str(REPO / "bridges"))\n',
         'sys.path.insert(0, co + "/bridges")\n', 'subprocess.run(a, cwd=REPO / "bridges")\n', 'env["PYTHONPATH"] = str(REPO / "bridges")\n')
arm("B2 the matcher sees every form", all(ON_PATH.search(f) for f in forms), [f for f in forms if not ON_PATH.search(f)])
arm("B2 ...and no other use of the folder", not ON_PATH.search('for f in (REPO / "bridges").glob("*.py"):\nWorkingDirectory=$PWD\n'))
files = subprocess.run(["git", "ls-files", "*.py", "*.sh"], cwd=REPO, capture_output=True, text=True).stdout.split()
found = [f"{f}:{s[:m.start()].count(chr(10)) + 1}" for f in files if f != "tests/test_bridges_path.py"
         for s in [(REPO / f).read_text(errors="replace")] for m in ON_PATH.finditer(s)]
arm(f"B2 nothing puts bridges/ on the path ({len(files)} files)", len(files) > 300 and not found, found)
print("ALL PASS" if not FAILS else f"FAIL ({len(FAILS)})")
sys.exit(1 if FAILS else 0)
