#!/usr/bin/env python3
"""Oracle: astryx.plugins.snapshot, what the backup keeps of the plugins and the proof that it comes back. Temp folders only.
scripts/backup.sh and the trigger that reads its stamp: tests/test_org_home.py H9, tests/test_org_backup.py.

  T  take: a link is never followed, a socket is skipped, an uninstalled plugin's kept data is in it, an installed plugin's
     absent data is named, modes stay the owner's
  V  verify: a good artifact proves each database; a torn one, one left out, a plugin left out, a lost token and a copy that
     kept the owner's acceptance are each wrong
Exit 0 pass · 1 fail."""
import json
import socket
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx.plugins import runtime, snapshot  # noqa: E402

fails = 0


def arm(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {detail}"))


def db(p: Path, *tables):
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    for t in tables:
        c.execute(f"CREATE TABLE {t} (x)")
        c.executemany(f"INSERT INTO {t} VALUES (?)", [("v" * 200,)] * 200)
    c.commit()
    c.close()


with tempfile.TemporaryDirectory(prefix="astryx-snap-") as td:
    t = Path(td)
    live = t / "plugins"
    entry = lambda pid: {"id": pid, "enabled": True, "accepted": {"pin": "x"}, "manifest": {"id": pid}}  # noqa: E731
    db(live / "wa" / "data" / "store" / "m.db", "chats", "messages")
    (live / "wa" / "data" / "note.txt").write_text("hello")
    (t / "outside").write_text("not the plugin's")
    (live / "wa" / "data" / "link").symlink_to(t / "outside")
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(live / "wa" / "data" / "p.sock"))
    db(live / "gone" / "data" / "old.db", "kept")                 # uninstalled: its data stays, and is backed up
    (live / "wa" / "secrets.json").write_text('{"token": "fx"}')
    (live / "bare").mkdir()
    (live / "bare" / "secrets.json").write_text("{}")
    (live / "installed.json").write_text(json.dumps({"plugins": [entry("wa"), entry("bare")], "home": "wa"}))

    print("T take")
    notes, missing = snapshot.take(t / "s", live)
    got = t / "s" / "plugins"
    arm("an installed plugin with no data folder is named, and nothing else is", missing == ["plugins/bare/data"], missing)
    arm("a link stays a link: what it points at is not in the copy", (got / "wa" / "data" / "link").is_symlink())
    arm("a socket is not copied, a plain file is", not (got / "wa" / "data" / "p.sock").exists()
        and (got / "wa" / "data" / "note.txt").read_text() == "hello")
    arm("an uninstalled plugin's kept data is in it", (got / "gone" / "data" / "old.db").is_file())
    arm("secrets and the list are 0600", all((got / f).stat().st_mode & 0o077 == 0 for f in ("installed.json", "wa/secrets.json")))
    kept = json.loads((got / "installed.json").read_text())
    arm("the copy can't go online by itself; the owner's channel choice is kept", kept["home"] == "wa"
        and not any(runtime.networked(r) for r in kept["plugins"]) and runtime.networked(entry("wa")), kept)

    print("V verify")
    (live / "bare" / "data").mkdir()

    def art(name, change=None):
        d = t / name
        snapshot.take(d, live)
        if change:
            change(d / "plugins")
        with tarfile.open(t / f"{name}.tgz", "w:gz") as a:
            a.add(d / "plugins", "plugins")
        return snapshot.verify(t / f"{name}.tgz", live)

    def tear(p):
        f = p / "wa" / "data" / "store" / "m.db"
        b = bytearray(f.read_bytes())
        b[8192:12288] = b"\x55" * 4096
        f.write_bytes(b)

    def accept(p):
        f = p / "installed.json"
        k = json.loads(f.read_text())
        k["plugins"][0]["accepted"] = {"pin": "x"}
        f.write_text(json.dumps(k))

    def accept_off(p):                       # switched off, its acceptance kept: online the moment someone switches it on
        accept(p)
        k = json.loads((p / "installed.json").read_text())
        k["plugins"][0]["enabled"] = False
        (p / "installed.json").write_text(json.dumps(k))

    ok, bad = art("good")
    arm("a good artifact: the database is proven, nothing is wrong", bad == [] and ok == ["wa: store/m.db opens whole, with every table"], (ok, bad))
    for name, change, word in (("torn", tear, "does not open whole"),
                               ("left", lambda p: (p / "wa" / "data" / "store" / "m.db").unlink(), "is not in this backup"),
                               ("none", lambda p: (p / "installed.json").write_text("{}"), "installed, and not in this backup"),
                               ("keys", lambda p: (p / "wa" / "secrets.json").write_text("{}"), "token is not in this backup"),
                               ("online", accept, "go online without him"), ("off", accept_off, "go online without him")):
        ok, bad = art(name, change)
        arm(f"{name}: wrong, and said ({word!r})", any(word in b for b in bad), (ok, bad))
    db(live / "wa" / "data" / "store" / "n.db", "later")
    ok, bad = snapshot.verify(t / "good.tgz", live)
    arm("a database the backup doesn't have is wrong", bad == ["wa: store/n.db is not in this backup"], bad)
    rows = json.loads((live / "installed.json").read_text())
    rows["plugins"].append({**entry("new"), "installed": "2999-01-01T00:00:00Z"})
    (live / "installed.json").write_text(json.dumps(rows))
    arm("a plugin installed since the backup is no loss", not [x for x in snapshot.verify(t / "good.tgz", live)[1] if "new" in x])
    arm("no scratch folder is left beside the artifact", not list(t.glob(".plugins-verify-*")))
    s.close()

print(f"{'FAIL' if fails else 'PASS'}: plugin snapshot ({fails} failing)")
sys.exit(1 if fails else 0)
