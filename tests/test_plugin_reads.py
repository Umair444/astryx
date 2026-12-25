"""Oracle for astryx.plugins.reads: core reads a channel plugin's contacts, chats and history.

  S  sources()  only a channel that declares `contacts`, is on and whose tools the owner accepted
  R  the reads, from a real MCP server on its own socket: the arguments arrive, pages are followed to the limit, a cursor
     that repeats ends the read, and an answer that is no list, or no answer at all, is Unanswered, never an empty list

Run: venv/bin/python tests/test_plugin_reads.py · Exit 0 · 1"""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from astryx.plugins import reads  # noqa: E402
from astryx.plugins.gateway import Unanswered  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    FAILS.extend([] if ok else [name])


def entry(caps=("inbound", "contacts"), channel=True, **state):
    man = {"schema": 2, "id": "book", "mcp": {"container": {"image": "x/y"}}}
    if channel:
        man["channel"] = {"title": "Book", "person": "bk", "thread": "bk", "capabilities": list(caps)}
    return {"id": "book", "manifest": man, "enabled": True, "accepted": {"pin": "p"}, **state}


arm("S a channel that shares contacts, on and accepted, is a source", reads.shares_contacts(entry()))
arm("S one the owner turned off is not", not reads.shares_contacts(entry(enabled=False)))
arm("S one whose tools wait for the owner is not", not reads.shares_contacts(entry(accepted={})))
arm("S a channel without `contacts` is not", not reads.shares_contacts(entry(caps=("inbound",))))
arm("S a plugin that is no channel is not", not reads.shares_contacts(entry(channel=False)))


async def refused(read) -> bool:
    try:
        await read
    except Unanswered:
        return True
    return False


async def over_the_socket(sock: Path, said: Path) -> None:
    src = reads.Source("book", {"url": "http://localhost:8080/mcp", "uds": str(sock)})
    end = time.monotonic() + 30
    while await refused(reads.contacts(src, "x")):
        assert time.monotonic() < end, "the fixture plugin never answered"
        await asyncio.sleep(0.1)
    ids = lambda rows: [r["id"] for r in rows]  # noqa: E731
    arm("R a search looks nothing up unless told to", (await reads.contacts(src, "ann"))[0]["name"] == "ann False")
    arm("R ...and does when a person typed it", (await reads.contacts(src, "ann", lookup=True))[0]["name"] == "ann True")
    arm("R history follows the pages to the end", ids(await reads.history(src, "c", 100)) == list("01234"))
    arm("R ...and stops at the limit", ids(await reads.history(src, "c", 3)) == list("012"))
    arm("R a cursor that repeats ends the read", len(await asyncio.wait_for(reads.history(src, "stuck", 50), 20)) == 2)
    good = {"id": "u-ann", "kind": "person", "name": "Ann", "last": None}
    for what, answer, ok in (("chats as promised are read", [good], True), ("an answer that is no list is no answer", None, False),
                             ("a row that is no object is no answer", [good, "x"], False),
                             ("a row without its kind is no answer", [good, {k: v for k, v in good.items() if k != "kind"}], False),
                             ("a row whose id is no text is no answer", [{**good, "id": 7}], False)):
        said.write_text(json.dumps({"chats": answer}))
        arm(f"R {what}", await refused(reads.chats(src)) is not ok)
    arm("R a plugin that is down is no answer", await refused(reads.chats(reads.Source("book", {**src.where, "uds": str(sock) + "x"}))))


with tempfile.TemporaryDirectory(prefix="ax-", dir="/tmp") as d:      # a unix socket's path is at most 107 characters
    sock, said = Path(d) / "s", Path(d) / "chats.json"
    server = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/book/server.py"), str(sock), str(said)])
    try:
        asyncio.run(over_the_socket(sock, said))
    finally:
        server.terminate()
        server.wait()

print("ALL PASS" if not FAILS else f"FAIL ({len(FAILS)})")
sys.exit(1 if FAILS else 0)
