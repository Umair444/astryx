#!/usr/bin/env python3
"""Oracle: every bwrap sandbox starts from the host's own system folders (src/astryx/security/jail.py).
  J1 a link beside /usr is made as the host's is: Arch's /lib64 -> usr/lib, Debian's -> usr/lib64; a real folder is bound
  J2 every file that starts bwrap takes its system folders from jail, and none writes a layout down
  J3 a program starts in it here (77 without bwrap, or where the host refuses it its namespaces)
Exit 0 · 1 · 77."""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx.security import jail  # noqa: E402

fails = []


def check(name, got, want):
    print(f"  {'PASS' if got == want else 'FAIL'}  {name}" + ("" if got == want else f"\n        got {got!r}, want {want!r}"))
    if got != want:
        fails.append(name)


def host(links, dirs=()):
    r = Path(tempfile.mkdtemp(prefix="jail-"))
    (r / "usr").mkdir()
    for d, to in links.items():
        (r / d).symlink_to(to)
    for d in dirs:
        (r / d).mkdir()
    return r


ARCH, DEB = host({"lib": "usr/lib", "lib64": "usr/lib"}), host({"lib": "usr/lib", "lib64": "usr/lib64"})
OLD = host({}, ["lib"])
check("J1 Arch", jail.system(ARCH)[3:], ["--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64"])
check("J1 Debian, Ubuntu", jail.system(DEB)[3:], ["--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64"])
check("J1 a host with /lib of its own", jail.system(OLD)[3:], ["--ro-bind", str(OLD / "lib"), "/lib"])
files = [f for f in subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split()
         if not f.startswith("tests/") and f != "src/astryx/security/jail.py" and (REPO / f).is_file()]
text = {f: (REPO / f).read_text(errors="replace") for f in files if f.endswith((".py", ".sh", ".mjs", ".ts")) or "." not in Path(f).name}
# a file that starts it names it as a command's first word, or looks it up to; one that only asks whether it runs binds "/" whole
starts = [f for f, s in text.items() if re.search(r"""\[["']bwrap["'],|\[bwrap,|(?m:^\s*(?:exec )?bwrap --)""", s)]
check("J2 every file that starts bwrap takes its folders from jail", [f for f in starts if "jail.system()" not in text[f]], [])
check("J2 …the three of 12-30 among them", {"mcp/docpdf/server.py", "src/astryx/hearing/hear_pool.py", "devtools/branch_check_sandbox.py"} <= set(starts), True)
check("J2 no file writes a layout down beside it", [f for f in starts if re.search(r"""["'/]lib(64|32)?["']""", text[f])], [])
if not fails and (not shutil.which("bwrap") or subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"], capture_output=True).returncode):
    print("SKIP: no bwrap here, or this host refuses it its namespaces: J3 not run")
    sys.exit(77)
r = subprocess.run(["bwrap", *jail.system(), "--proc", "/proc", "--dev", "/dev", "--unshare-all", "/usr/bin/python3", "-c", "print('ran')"],
                   capture_output=True, text=True)
check("J3 a program starts in it", (r.stdout.strip(), r.returncode), ("ran", 0))
print(f"FAIL ({len(fails)})" if fails else "PASS")
sys.exit(1 if fails else 0)
