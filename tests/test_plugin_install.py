#!/usr/bin/env python3
"""Oracle: installing a plugin (src/astryx/plugins/install.py): fetch, plan, store; nothing of it runs with a network
before the owner accepts it.

  I1 PATH      a folder installs OFF and NOT ACCEPTED, its origin recorded, its code copied; again: refused (same version)
  I2 REFUSED   a process plugin from outside (a sideload) is refused by plan; no manifest: refused; a link out: refused
  I3 REVIEW    a container started for review has no network at all; turned on, the org's network
  I4 GIT       (network) a repository at its pinned commit: the pin is where it came from, not what it says
Exit 0 · 1."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src")]
TMP = Path(tempfile.mkdtemp(prefix="pinst-"))
os.environ["ASTRYX_PLUGINS_DIR"] = str(TMP / "p")
from astryx.plugins import install as I, runtime, store  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


ECHO = REPO / "tests/fixtures/plugins/echo"
base = TMP / "p"

print("I1 PATH")
out = I.install({"path": str(ECHO)}, "org", base=base, start=False, estate=REPO)
e = store.get("echo", base)
arm("a folder installs, off and not accepted, its origin recorded", out.get("ok") and e and not e.get("enabled")
    and not e.get("accepted") and e.get("origin") == "org", out)
arm("its code is in its code folder", (runtime.code_dir("echo", base) / "server.py").is_file())
arm("a process plugin is never built; systemd starts it", not out.get("build") and "systemd" in out.get("note", ""), out)
again = I.install({"path": str(ECHO)}, "org", base=base, start=False, estate=REPO)
arm("the same version again is refused", not again.get("ok") and any("already installed" in w for w in again["why"]), again)
store.set_enabled("echo", True, base)
store.set_accepted("echo", {"pin": "p"}, base)
up = store.install({**store.get("echo", base)["manifest"], "version": "9.9.9"}, base=base)
arm("an update drops the acceptance: on, but the new code waits for the owner with no network", up["enabled"] and not up.get("accepted")
    and not runtime.networked(up) and not runtime.networked(store.get("echo", base)), up.keys())

print("I2 REFUSED")
store.uninstall("echo", base)
side = I.install({"path": str(ECHO)}, "sideload", base=base, start=False)
arm("a process plugin from outside is refused (a container or hosted, never a plain process)", not side.get("ok")
    and any("never as a plain process" in w for w in side["why"]) and store.get("echo", base) is None, side)
empty = TMP / "empty"
empty.mkdir()
try:
    I.install({"path": str(empty)}, "org", base=base, start=False, estate=TMP)
    arm("a folder with no manifest is refused", False)
except store.Invalid:
    arm("a folder with no manifest is refused", True)
linky = TMP / "linky"
shutil.copytree(ECHO, linky)
(linky / "escape").symlink_to("/etc/passwd")
(linky / "astryx-plugin.json").write_text(json.dumps({     # a container, so a sideload reaches the copy and its link
    "schema": 2, "id": "linky", "name": "Linky", "version": "1.0.0", "publisher": "t", "description": "x",
    "mcp": {"container": {"image": "linky"}}, "source": {"path": "."}, "tools": {"t": {"readonly": True}}}))
try:
    I.install({"path": str(linky)}, "sideload", base=base, start=False, build=False, estate=TMP)
    arm("a plugin carrying a link out is refused", False)
except store.Invalid as x:
    arm("a plugin carrying a link out is refused", "link" in str(x), str(x))

print("I5 ORIGIN")
EST = Path("/srv/org")
OWN = {"https://github.com/acme/our-org.git"}
arm("O1: a foreign git repo asked as 'org' is a sideload", I.origin_for({"git": "https://evil.example/x", "commit": "a" * 40}, "org", EST, OWN) == "sideload")
arm("O1: the org's own remote is 'org' (.git and case aside)", I.origin_for({"git": "https://GitHub.com/acme/our-org", "commit": "a" * 40}, "org", EST, OWN) == "org")
arm("O1: a folder inside the estate may be 'org'; outside it, a sideload",
    I.origin_for({"path": "/srv/org/plugins-src/x"}, "org", EST, OWN) == "org" and I.origin_for({"path": "/tmp/x"}, "org", EST, OWN) == "sideload"
    and I.origin_for({"path": "/srv/org-evil/x"}, "org", EST, OWN) == "sideload")
arm("O1: inside the estate but not committed (a stranger's repo cloned into a home) is a sideload",
    I.origin_for({"path": "/srv/org/homes/cook/x"}, "org", EST, OWN, committed=False) == "sideload")
arm("O1: the echo fixture is committed and clean in this checkout", I.committed(ECHO), ECHO)
arm("O1: 'repo' or 'catalog' can't be asked for at all", I.origin_for({"path": "/srv/org/x"}, "repo", EST, OWN) == "sideload"
    and I.origin_for({"git": "https://x/y", "commit": "a" * 40}, "catalog", EST, OWN) == "sideload")

print("I3 REVIEW")
C = {"id": "wa", "manifest": {"schema": 2, "id": "wa", "mcp": {"container": {"image": "x/y"}}, "source": {"path": "."}}}
net = lambda **e: (a := runtime.run_argv("o", {**C, **e}, base))[a.index("--network") + 1]  # noqa: E731
OK = {"pin": "p"}
r, live = runtime.run_argv("o", C, base), runtime.run_argv("o", {**C, "enabled": True, "accepted": OK}, base)
arm("only on AND accepted has a network: installed, on alone, accepted alone, and updated while on have none",
    [net(), net(enabled=True), net(accepted=OK), net(enabled=True, accepted={})] == ["none"] * 4
    and net(enabled=True, accepted=OK) == runtime.network_name("o"))
arm("either way: read-only, every capability dropped, core's folder read-only",
    all("--read-only" in a and "ALL" in a and any(x.endswith(":/astryx:ro") for x in a) for a in (r, live)))

print("I4 GIT")
try:
    g = I.install({"git": "https://github.com/Umair444/astryx-whatsapp", "commit": "411e3837672c7ed8bd740224d07956480a6f13ad"},
                  "sideload", base=TMP / "g", start=False, build=False)
except Exception as x:  # noqa: BLE001 — no network here: not run, never passed
    print(f"  NOT RUN: the clone failed ({type(x).__name__})")
else:
    w = store.get("whatsapp", TMP / "g")
    arm("the pin is where it was fetched from (git + commit), not the path its manifest says",
        w and w["manifest"]["source"] == {"git": "https://github.com/Umair444/astryx-whatsapp",
                                          "commit": "411e3837672c7ed8bd740224d07956480a6f13ad"}, (g, w and w["manifest"].get("source")))
    arm("an unverified sideload says so", any("unverified" in x for x in g.get("warnings", [])), g)

shutil.rmtree(TMP, ignore_errors=True)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
