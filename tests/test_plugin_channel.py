#!/usr/bin/env python3
"""Oracle: channel plugins (src/astryx/plugins/channel.py, bridges/channels.py, docs/design/plugins.md §8).

  C1 PARSE     a plugin's event is checked: its kind, the account that wrote, the chat; nothing else is trusted
  C2 INGRESS   no route drops; a stranger on a closed chat is `closed` (a link reply may still pass), labelled by name;
               the owner is unlabelled; a reaction on a closed chat or a cleared one drops
  C3 TALLY     a vote replaces the voter's last; indices or texts; a bool is not an index; another channel's poll drops
  C4 EGRESS    a reply edits the bubble and falls back to a send; files only where the channel carries them; native
               polls are recorded, others go as text, signed
  C5 DOOR      core's channel door reaches its OWN channel's fixed calls without approval, nothing else; a moved pin
               still stops it
  C6 WIRE      (fixture DB, the echo plugin) inbound only over the plugin's own socket with its token; a message lands on
               the wire from the account's wire name; a stranger on a closed chat lands nothing; a reply goes out
               signed, on the ledger as core:channel; a poll is recorded and its vote comes back as a poll row; a dead
               platform marks the row dead; a moved pin stops delivery
Exit 0 · 1 · 77 (no fixture database: C6 is not run)."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_plugin_channel", REPO, deps=("asyncpg", "mcp", "httpx", "uvicorn"), env=False)

from astryx.core.channels import Channel  # noqa: E402
from astryx.plugins import channel as C, decide as D, manifest as M  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


ECHO = Channel("echo", "Echo", person="ec", thread="ec", group=r"g-[a-z0-9]+", dm=r"u-[a-z0-9-]+", plugin="echo",
               caps=("edit", "unsend", "typing", "react", "poll", "media", "inbound"), markup="markdown")
BARE = Channel("bare", "Bare", person="br", thread="br", group="", dm=r".+", plugin="bare", caps=())

print("C1 PARSE")
ok = lambda ev: C.parse(ev)[0]  # noqa: E731
arm("an unknown kind is refused", ok({"event": "hack", "chat": "u-a", "sender": {"id": "a"}}) is None)
arm("no sender is refused", ok({"event": "message", "chat": "u-a", "text": "hi"}) is None)
arm("a sender id with a space is refused", ok({"event": "message", "chat": "u-a", "sender": {"id": "a b"}}) is None)
arm("a message with no chat is refused", ok({"event": "message", "sender": {"id": "a"}}) is None)
arm("a vote needs no chat (its poll names it)", ok({"event": "poll_vote", "sender": {"id": "a"}, "poll_id": "p1"}) is not None)
arm("a plugin can't name the sender: 'from'/'who' are not read",
    "who" not in ok({"event": "message", "chat": "u-a", "sender": {"id": "a"}, "who": "owner", "from": "owner"}))
arm("at most ten media", len(ok({"event": "message", "chat": "u-a", "sender": {"id": "a"}, "media": [{}] * 50})["media"]) == 10)

print("C2 INGRESS")
ev = ok({"event": "message", "chat": "u-ann", "sender": {"id": "ann1", "name": "Ann"}, "text": "hi",
         "reply_to": {"id": "m7"}})
arm("no route drops", C.ingress(ev, ECHO, None, "ec-ann1") == {"do": "drop", "why": "no route"})
d = C.ingress(ev, ECHO, {"agent": "cook", "open": False}, "ec-ann1")
arm("a stranger on a closed chat is closed, labelled by name", d["do"] == "message" and d["closed"] and d["label"] == "Ann: "
    and d["thread"] == "ec:u-ann" and d["meta"]["reply_to_id"] == "m7", d)
d = C.ingress(ev, ECHO, {"agent": "cook", "open": False}, "owner")
arm("the owner is never closed and never labelled", not d["closed"] and d["label"] == "", d)
arm("an open chat lets a stranger in", not C.ingress(ev, ECHO, {"agent": "cook", "open": True}, "ec-ann1")["closed"])
re_ = ok({"event": "reaction", "chat": "u-ann", "sender": {"id": "ann1"}, "emoji": "👍", "message_id": "m1"})
arm("a stranger's reaction drops, even on an open chat", C.ingress(re_, ECHO, {"agent": "cook", "open": True}, "ec-ann1")["do"] == "drop")
q = {**ev, "chat": "g-team"}
arm("a mention-only route drops what isn't addressed to us", C.ingress(q, ECHO, {"agent": "cook", "open": True, "wake": "tagged"}, "owner")["do"] == "drop")
arm("... and lets in what is", C.ingress({**q, "addressed": True}, ECHO, {"agent": "cook", "open": True, "wake": "tagged"}, "owner")["do"] == "message")
arm("only a literal true is addressed", ok({"event": "message", "chat": "g", "sender": {"id": "a"}, "text": "x", "addressed": "yes"})["addressed"] is False)
arm("a reaction from the owner passes", C.ingress(re_, ECHO, {"agent": "cook"}, "owner")["do"] == "reaction")
arm("a cleared reaction drops", C.ingress({**re_, "emoji": ""}, ECHO, {"agent": "cook"}, "owner")["do"] == "drop")
arm("an empty message drops", C.ingress({**ev, "text": ""}, ECHO, {"agent": "cook"}, "owner")["do"] == "drop")
arm("a row says which platform message it came from, in a field of its own (message_id names one WE sent)",
    C.ingress({**ev, "message_id": "m9"}, ECHO, {"agent": "cook", "open": True}, "owner")["meta"].get("inbound_id") == "m9"
    and "message_id" not in d["meta"])
twin = json.loads(json.dumps(ev))
C.ingress(ev, ECHO, {"agent": "cook", "open": True}, "ec-ann1")
arm("the intake only decides: asked again (channel_parity does), it has changed nothing it was given", ev == twin)
arm("an unlinked account's wire name carries no '@'", C.fallback(ECHO, "acct.7@chat.example") == "ec-acct.7")

print("C3 TALLY")
POLL = {"chat": "ec:g-1", "options": json.dumps(["yes", "no"]), "votes": json.dumps(
    {"voters": [{"jid": "ann1", "name": "Ann", "selected": ["no"]}, {"jid": "bob", "name": "Bob", "selected": ["no"]}]})}
t = C.tally(POLL, ECHO, "ann1", "Ann", [0], "now")
arm("a vote replaces the voter's last", t["agg"] == {"yes": 1, "no": 1} and t["change"] == "Ann → yes", t)
arm("an option's text counts", C.tally(POLL, ECHO, "cy", "Cy", ["yes"], "now")["agg"]["yes"] == 1)
arm("a bool is not an index", C.tally(POLL, ECHO, "cy", "Cy", [True], "now")["agg"] == {"yes": 0, "no": 2})
arm("an empty selection retracts", C.tally(POLL, ECHO, "bob", "Bob", [], "now")["change"] == "Bob → (retracted)")
arm("another channel's poll drops", C.tally({**POLL, "chat": "wa:1@g.us"}, ECHO, "a", "A", [0], "now")["do"] == "drop")
WAC = Channel("whatsapp", "WhatsApp", person="wa", thread="wa", group=r".+@g\.us", dm=r".+@(s\.whatsapp\.net|lid)", plugin="whatsapp")
t = C.tally({**POLL, "chat": "team7@g.us"}, WAC, "ann1", "Ann", [0], "now")
arm("W4: a poll the bridge stored with a bare chat still counts after the flip, on its wa: thread", t["do"] == "vote"
    and t["chat"] == "wa:team7@g.us", t)
arm("W4: a bare chat of another channel's shape is not ours", C.tally({**POLL, "chat": "-100123"}, WAC, "a", "A", [0], "now")["do"] == "drop")

print("C4 EGRESS")
T = lambda row, home=False: C.target(row, ECHO, home)  # noqa: E731
arm("target: its thread's chat", T({"thread": "ec:g-1", "to_agent": "owner"}) == ("chat", "g-1"))
arm("target: its person's chat, un-threaded or on an auto-minted t- thread",
    T({"thread": None, "to_agent": "ec-u-ann"}) == ("chat", "u-ann") and T({"thread": "t-9", "to_agent": "ec-u-ann"}) == ("chat", "u-ann"))
arm("target: a person of ours on another surface's thread is that surface's", T({"thread": "wa:1@g.us", "to_agent": "ec-u-ann"})[0] == "skip")
WA = Channel("whatsapp", "WhatsApp", person="wa", thread="wa", group=r".+@g\.us", dm=r".+@(s\.whatsapp\.net|lid)", plugin="whatsapp")
wa_name = C.fallback(WA, "acct7@s.whatsapp.net")
arm("Z1: an unlinked WhatsApp person's minted name, un-threaded or on t-, rings the home doorbell (the bridge's way)",
    C.target({"thread": "t-abc", "to_agent": wa_name}, WA, True) == ("doorbell", None)
    and C.target({"thread": "", "to_agent": wa_name}, WA, True) == ("doorbell", None))
arm("Z1: ... and is left pending, never refused, on a lane that isn't home", C.target({"thread": "t-abc", "to_agent": wa_name}, WA)[0] == "skip")
arm("Z1: a wa:<jid> thread still goes to its chat", C.target({"thread": "wa:team7@g.us", "to_agent": wa_name}, WA, True) == ("chat", "team7@g.us"))
arm("target: a chat id of neither shape is refused, never handed to the platform",
    T({"thread": "ec:owner", "to_agent": "owner"})[0] == "refuse" and T({"thread": "ec:u-ann; x", "to_agent": "owner"})[0] == "refuse")
arm("target: the owner's un-threaded row rings the HOME channel's doorbell only",
    T({"thread": None, "to_agent": "owner"}, True) == ("doorbell", None) and T({"thread": "t-1", "to_agent": "owner"}, True)[0] == "doorbell"
    and T({"thread": None, "to_agent": "owner"})[0] == "skip")
arm("target: a named internal thread is never guessed onto a chat, home or not",
    T({"thread": "memory-proposals", "to_agent": "owner"}, True)[0] == "skip" and T({"thread": "obs:estate-1", "to_agent": "owner"}, True)[0] == "skip")
sign = lambda line: "~cook\n" + line  # noqa: E731
st = C.egress("hello", [], [], ECHO, "u-ann", "m5", sign)
arm("a reply edits the bubble, falling back to a send", st[0]["call"] == "edit" and st[0]["args"]["message_id"] == "m5"
    and st[0].get("else", {}).get("call") == "send", st)
arm("no bubble: a send", C.egress("hello", [], [], ECHO, "u-ann", None, sign)[0]["call"] == "send")
arm("no edit capability: a send even with a bubble", C.egress("hello", [], [], BARE, "x", "m5", sign)[0]["call"] == "send")
st = C.egress("", ["/a.png"], [("Lunch?", ["yes", "no"], 1)], ECHO, "g-1", None, sign)
arm("a file is read by the host; a native poll is recorded", st == [{"file": "/a.png"}, {
    "call": "poll", "args": {"chat": "g-1", "question": "Lunch?", "options": ["yes", "no"], "multi": 1}, "part": "poll",
    "record": ("Lunch?", ["yes", "no"], 1)}], st)
st = C.egress("", ["/a.png"], [("Lunch?", ["yes", "no"], 1)], BARE, "x", None, sign)
arm("no media: the file fails; no polls: the options as signed text", st[0]["fail"] == "file"
    and st[1]["args"]["text"] == "~cook\nLunch?\n1. yes\n2. no", st)
arm("a text past the limit is cut", len(C.egress("x" * 20000, [], [], ECHO, "g", None, sign)[0]["args"]["text"]) == C.TEXT_MAX)
arm("result_of reads structured and text answers", C.result_of({"structuredContent": {"message_id": "m1"}}) == {"message_id": "m1"}
    and C.result_of({"content": [{"type": "text", "text": '{"poll_id": "p"}'}]}) == {"poll_id": "p"}
    and C.result_of({"content": [{"type": "text", "text": "ok"}]}) == {})

good = {**man0} if (man0 := json.loads((REPO / "tests/fixtures/plugins/echo/astryx-plugin.json").read_text())) else {}
bad = lambda **kw: M.validate({**good, "channel": {**good["channel"], **kw}})  # noqa: E731
arm("edit_window: whole seconds from a minute to a week", not bad(edit_window=900) and bad(edit_window=5) and bad(edit_window="900")
    and bad(edit_window=True))
arm("tombstones: a bool, carried to the channel table", bad(tombstones="yes") and not bad(tombstones=True)
    and M.channel_fields({**good, "channel": {**good["channel"], "tombstones": True, "edit_window": 900}})["edit_window"] == 900)

arm("Y1: the wire's own prefixes are refused, as person or thread", all(bad(person=p) and bad(thread=p) for p in M.WIRE_OWN))
arm("Y1: each reserved prefix's minter still mints it",
    all(f'{p}:' in (REPO / f).read_text() or f'{p}-' in (REPO / f).read_text() for p, f in M.WIRE_OWN.items()),
    [p for p, f in M.WIRE_OWN.items() if f'{p}:' not in (REPO / f).read_text() and f'{p}-' not in (REPO / f).read_text()])
arm("Y1: a container sees core's folder read-only, never writable", any(
    a.endswith(":/astryx:ro") for a in __import__("astryx.plugins.runtime", fromlist=["x"]).run_argv(
        "o", {"id": "echo", "manifest": {**good, "schema": 2, "mcp": {"container": {"image": "x/y", "digest": "sha256:" + "a" * 64}}}},
        Path("/p"))))

print("C5 DOOR")
core = {"entity": "core:channel", "agent": "core", "via": "channel", "channel_of": "echo"}
tool = {"plugin": "echo", "name": "send", "class": "send", "hash": "h", "args": {"chat": "u", "text": "x"},
        "params": ["chat", "text", "file"]}
arm("core's channel door sends without approval", D.admit(core, tool, {"echo"}, {"echo": "h"}, {}, {}, {})["do"] == "call")
arm("an agent's send on the same tool needs approval (control)",
    D.admit({**core, "entity": "agent:cook", "via": "agent"}, tool, {"echo"}, {"echo": "h"}, {}, {}, {})["do"] == "approve")
arm("another channel's door is denied", D.admit({**core, "channel_of": "shop"}, tool, {"echo"}, {"echo": "h"}, {}, {}, {})["do"] == "deny")
arm("a tool that isn't a channel call is denied",
    D.admit(core, {**tool, "name": "place_order"}, {"echo"}, {"echo": "h"}, {}, {}, {})["do"] == "deny")
arm("a moved pin still stops it", D.admit(core, tool, {"echo"}, {"echo": "other"}, {}, {}, {}).get("code") == "pin")
arm("an undeclared argument is still denied",
    D.admit(core, {**tool, "args": {"chat": "u", "evil": 1}}, {"echo"}, {"echo": "h"}, {}, {}, {})["do"] == "deny")
arm("the channel calls are the manifest's fixed set", set(M.CHANNEL_TOOLS) == {"send", "edit", "unsend", "typing", "react", "poll"})

print("C7 LIVE CENSUS")
live = os.environ.get("ASTRYX_FIXTURE_ADMIN_DSN", "")
if live:
    import psycopg
    from astryx.core.channels import BUILTIN
    with psycopg.connect(live) as cx:
        seen = {r[0] for r in cx.execute(
            "SELECT substring(thread from '^([a-z]{2,4}):') FROM messages WHERE thread ~ '^[a-z]{2,4}:' AND status <> 'abandoned' "
            "UNION SELECT substring(to_agent from '^([a-z]{2,4})-') FROM messages WHERE to_agent ~ '^[a-z]{2,4}-' "
            "AND coalesce(to_org, 'local') = 'local' AND status <> 'abandoned'").fetchall()}
    held = {c.person for c in BUILTIN} | {c.thread for c in BUILTIN} | set(M.WIRE_OWN)
    arm("Y1: every 2-4 letter prefix on the live wire is a channel's or the wire's own (so validate refuses it)",
        seen <= held, sorted(seen - held))
else:
    print("  NOT RUN: no live DSN")

print("C6 WIRE")
try:
    from astryx.security.sqlguard.fixture import fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
    sys.exit(1 if FAILS else 77)

tmp = Path(tempfile.mkdtemp(prefix="chan-", dir="/tmp"))     # a unix socket path must stay short
base = tmp / "p"
os.environ.update(ASTRYX_PLUGINS_DIR=str(base), ASTRYX_DSN=db["url"])
from astryx.plugins import gateway as G, runtime, store  # noqa: E402
man = json.loads((REPO / "tests/fixtures/plugins/echo/astryx-plugin.json").read_text())
entry = store.install(man, base=base)
runtime.unpack("echo", REPO / "tests/fixtures/plugins/echo", base)
env = runtime.env_of(entry, base)
sock = Path(env["ASTRYX_PLUGIN_SOCKET"])
sock.parent.mkdir(parents=True, exist_ok=True)
# own-env: the plugin's own env, as core gives it (runtime.env_of), is what this oracle tests; it never reads the registry
srv = subprocess.Popen([sys.executable, str(runtime.code_dir("echo", base) / "server.py")],
                       env={**env, "PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(sys.path)})
CALLS = runtime.data_dir("echo", base) / "calls.jsonl"


def calls():
    return [json.loads(x) for x in CALLS.read_text().splitlines()] if CALLS.exists() else []


try:
    deadline = time.monotonic() + 30
    while not sock.exists():
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the echo plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    async def main():
        import asyncpg
        import httpx
        import uvicorn
        async with G.session(G.transport(entry, sock)) as s:
            pin = (await G.pin_now(s, G._tools(await s.list_tools())))[0]
        store.put({**entry, "enabled": True, "accepted": {"pin": pin, "classes": dict.fromkeys(M.CHANNEL_TOOLS, "send")}}, base)
        import importlib
        import astryx.core.channels
        importlib.reload(astryx.core.channels)          # the channel table is read at import: again, after the install
        import bridges.channels as H
        H.pool = await asyncpg.create_pool(db["url"], min_size=1, max_size=4)
        pool = H.pool
        lane = H.lanes(base)[0]
        await pool.execute("INSERT INTO identity (wire_name) VALUES ('owner') ON CONFLICT DO NOTHING")
        await pool.execute("INSERT INTO identity_handle (channel, account, identity_id) SELECT 'echo', 'own1', id "
                           "FROM identity WHERE wire_name = 'owner'")
        from astryx.core import routes
        await routes.put(pool, "echo", [{"chat": "u-ann", "agent": "cook", "enabled": True, "open": True},
                                        {"chat": "g-shut", "agent": "cook", "enabled": True, "open": False},
                                        {"chat": "u-broken", "agent": "cook", "enabled": True, "open": True}],
                         await routes.version(pool, "echo"))
        await lane.book.refresh(pool)
        import socket as so
        tcp = so.create_server(("127.0.0.1", 0))
        import types
        broken = types.SimpleNamespace(name="broken", inbound_sock=tmp / "brk" / "inbound.sock", down="")
        broken.inbound_sock.mkdir(parents=True)        # what a plugin could leave at its socket path
        got = H.inbound_sockets([broken, lane])
        arm("Y2: a lane whose socket path is a directory is down, loudly; the next lane still binds",
            len(got) == 1 and broken.down and str(lane.inbound_sock) in H.LANES, (len(got), broken.down))
        u = got[0]
        arm("Y2: the inbound socket is in core's folder, not the plugin's data", lane.inbound_sock.parent.name == "core"
            and runtime.data_dir("echo", base) not in lane.inbound_sock.parents)
        server = uvicorn.Server(uvicorn.Config(H.app, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[tcp, u]))
        while not server.started:
            await asyncio.sleep(0.05)
        uds = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(lane.inbound_sock)), base_url="http://core")
        auth = {"authorization": f"Bearer {lane.token}"}

        async def post(ev, headers=auth):
            return await uds.post("/in", json=ev, headers=headers)

        msg = {"event": "message", "chat": "u-ann", "sender": {"id": "ann1", "name": "Ann"}, "text": "a biryani please",
               "message_id": "in-1"}
        r = await post(msg, {"authorization": "Bearer wrong"})
        arm("a wrong token is refused", r.status_code == 403, r.status_code)
        async with httpx.AsyncClient() as h:
            r2 = await h.post(f"http://127.0.0.1:{tcp.getsockname()[1]}/in", json=msg, headers=auth)
        arm("the token over loopback TCP is refused: only the plugin's socket names a lane", r2.status_code == 403, r2.status_code)
        arm("a malformed event is 400", (await post({"event": "message"})).status_code == 400)
        r = await post(msg)
        row = await pool.fetchrow("SELECT from_agent, to_agent, thread, body FROM messages WHERE thread = 'ec:u-ann'")
        arm("a message lands from the account's wire name, labelled, to the route's agent",
            r.status_code == 200 and row and row["from_agent"] == "ec-ann1" and row["to_agent"] == "cook"
            and row["body"] == "Ann: a biryani please", (r.status_code, r.text, dict(row or {})))
        kept = await pool.fetchval("SELECT delivery->>'inbound_id' FROM messages WHERE thread = 'ec:u-ann'")
        arm("...keeping the platform's id of the message (channel_parity joins on it)", kept == "in-1", kept)
        r = await post({**msg, "chat": "g-shut", "text": "let me in"})
        n = await pool.fetchval("SELECT count(*) FROM messages WHERE thread = 'ec:g-shut'")
        arm("a stranger on a closed chat lands nothing", r.json().get("dropped") == "closed chat" and n == 0, (r.text, n))
        r = await post({**msg, "chat": "g-shut", "sender": {"id": "own1", "name": "Me"}, "text": "status?"})
        row = await pool.fetchrow("SELECT from_agent, body FROM messages WHERE thread = 'ec:g-shut'")
        arm("the owner's own account on a closed chat lands as owner, unlabelled",
            row and row["from_agent"] == "owner" and row["body"] == "status?", (r.text, dict(row or {})))
        r = await post({**msg, "chat": "u-nobody"})
        arm("a chat with no route drops", r.json().get("dropped") == "no route", r.text)

        async def reply(body, chat="u-ann"):
            rid = await pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES "
                                      "('cook', 'owner', $1, 'chat', $2) RETURNING id", f"ec:{chat}", body)
            got = await pool.fetchrow(f"SELECT * FROM messages WHERE id = $1 AND ({lane.claim})", rid)
            arm(f"the lane claims its row ({chat})", got is not None)
            await lane.deliver(got)
            return await pool.fetchrow("SELECT status, delivery FROM messages WHERE id = $1", rid)

        st = await reply("on its way [[poll: Spicy? | yes | no]]")
        sent = [c for c in calls() if c["tool"] == "send" and c["chat"] == "u-ann"]
        arm("a reply goes out signed", st["status"] == "delivered" and sent and sent[-1]["text"].startswith("\u25b8 **cook**\n")
            and "on its way" in sent[-1]["text"], (dict(st), sent[-1:]))
        poll = await pool.fetchrow("SELECT msg_id, chat, agent FROM polls WHERE chat = 'ec:u-ann'")
        arm("its native poll is recorded for its agent", poll and poll["agent"] == "cook", dict(poll or {}))
        led = await pool.fetch("SELECT caller, via, tool, ok FROM plugin_calls WHERE plugin = 'echo'")
        arm("L3: every call is on the ledger through the channel door, charged to the agent it speaks for",
            led and all(x["caller"] == "agent:cook" and x["via"] == "channel" and x["ok"] for x in led), [dict(x) for x in led])
        await post({"event": "poll_vote", "sender": {"id": "ann1", "name": "Ann"}, "poll_id": poll["msg_id"], "selected": [0]})
        v = await pool.fetchrow("SELECT from_agent, to_agent, body FROM messages WHERE intent = 'poll' AND thread = 'ec:u-ann'")
        arm("a vote comes back to the poll's agent as a poll row", v and v["to_agent"] == "cook" and "Ann → yes" in v["body"],
            dict(v or {}))
        r = await post({"event": "poll_vote", "sender": {"id": "ann1", "name": "Ann"}, "poll_id": "nobody-asked", "selected": [0]})
        arm("a vote on a poll nobody recorded is dropped", "dropped" in r.json()
            and await pool.fetchval("SELECT count(*) FROM messages WHERE intent = 'poll'") == 1, r.text)
        await pool.execute("INSERT INTO limits (entity, calls_day, set_by) VALUES ('agent:cook', 0, 'owner')")
        n0 = len(calls())
        st = await reply("over the limit")
        arm("L3: an agent at its calls limit can't speak on the channel either; nothing reaches the plugin",
            st["status"] == "dead" and len(calls()) == n0 and "calls for today" in str(st["delivery"]), (dict(st), len(calls()) - n0))
        await pool.execute("DELETE FROM limits")
        st = await reply("hello", chat="u-broken")
        arm("a platform that is down marks the row dead", st["status"] == "dead", dict(st))
        rid = await pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES "
                                  "('cook', 'owner', 'ec:owner', 'chat', 'x') RETURNING id")
        await lane.deliver(await pool.fetchrow("SELECT * FROM messages WHERE id = $1", rid))
        st = await pool.fetchrow("SELECT status, delivery FROM messages WHERE id = $1", rid)
        arm("a chat id of neither shape: the row is dead with the reason, nothing sent", st["status"] == "dead"
            and "isn't one of echo's chat ids" in st["delivery"], dict(st))
        bell = "SELECT * FROM messages WHERE id = $1 AND ({})"
        rid = await pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES "
                                  "('pulse-witness', 'owner', NULL, 'chat', 'the org is dark') RETURNING id")
        arm("a lane that isn't home doesn't claim the owner's doorbell", await pool.fetchrow(bell.format(lane.claim), rid) is None)
        store.set_home("echo", base)
        await routes.put(pool, "echo", [*(await routes.standing(pool, "echo")),
                                        {"chat": "u-own", "agent": "seed", "enabled": True, "home": True}],
                         await routes.version(pool, "echo"))
        home = H.lanes(base)[0]
        await home.book.refresh(pool)
        row = await pool.fetchrow(bell.format(home.claim), rid)
        await home.deliver(row)
        st = await pool.fetchrow("SELECT status FROM messages WHERE id = $1", rid)
        arm("the home lane rings the doorbell on seed's home route", row is not None and st["status"] == "delivered"
            and calls()[-1]["chat"] == "u-own" and "the org is dark" in calls()[-1]["text"], (dict(st), calls()[-1:]))
        sent_id = calls()[-1]
        await pool.execute("UPDATE messages SET delivery = jsonb_build_object('message_id', 'mx1') WHERE thread = 'ec:u-ann' "
                           "AND from_agent = 'cook' AND body LIKE 'on its way%'")
        before = await pool.fetchval("SELECT count(*) FROM messages WHERE intent = 'reaction'")
        r = await post({"event": "reaction", "chat": "u-ann", "sender": {"id": "ann1"}, "emoji": "👍", "message_id": "mx1"})
        r2 = await post({"event": "reaction", "chat": "u-ann", "sender": {"id": "own1"}, "emoji": "👍", "message_id": "nope"})
        r3 = await post({"event": "reaction", "chat": "u-ann", "sender": {"id": "own1"}, "emoji": "👍", "message_id": "mx1"})
        after = await pool.fetchval("SELECT count(*) FROM messages WHERE intent = 'reaction'")
        arm("a reaction: a stranger's drops, the owner's on no agent's message drops, the owner's on cook's lands once",
            "dropped" in r.json() and "dropped" in r2.json() and "dropped" not in r3.json() and after - before == 1,
            (r.text, r2.text, r3.text, after - before, sent_id))
        H.ALL[:] = [home]
        await H.ring("the pulse is down")
        rung = await pool.fetch("SELECT thread, body FROM messages WHERE from_agent = 'pulse-witness' ORDER BY id DESC LIMIT 1")
        arm("W: the witness rings by the wire, on the chat where the seed reaches the owner", [tuple(r) for r in rung]
            == [("ec:u-own", "the pulse is down")], [tuple(r) for r in rung])

        class Gone:
            def __getattr__(self, _):
                raise ConnectionError("postgres is gone")
        n, led = len(calls()), await pool.fetchval("SELECT count(*) FROM plugin_calls")
        H.pool = Gone()
        try:
            await H.ring("the database is gone")
            blind = "read"
            try:
                await H.clock()
            except ConnectionError:
                blind = "unreadable"
        finally:
            H.pool = pool
        arm("W: with no database it goes straight to the plugin, to the same chat", len(calls()) == n + 1
            and (calls()[-1]["chat"], calls()[-1]["text"]) == ("u-own", "the database is gone") and blind == "unreadable", calls()[-1:])
        arm("W: ...and the ledger is owed it until the database is back", len(H.OWED) == 1
            and await pool.fetchval("SELECT count(*) FROM plugin_calls") == led)
        await H.clock()
        row = await pool.fetchrow("SELECT caller, tool, ok FROM plugin_calls ORDER BY id DESC LIMIT 1")
        arm("W: ...then it is written, once", tuple(row) == ("core:alarm", "send", True) and not H.OWED
            and await pool.fetchval("SELECT count(*) FROM plugin_calls") == led + 1, dict(row))
        n = len(calls())
        good = lane.entry
        store.put({**good, "accepted": {**good["accepted"], "pin": "0" * 64}}, base)
        st = await reply("after a rug pull")
        arm("a moved pin stops delivery: nothing reaches the plugin, the row is dead", st["status"] == "dead"
            and len(calls()) == n, (dict(st), len(calls()) - n))
        H.pool = Gone()
        try:
            await H.ring("the database is gone")
            rang = "reached"
        except G.CallFailed as e:
            rang = str(e)
        finally:
            H.pool = pool
        arm("W: a moved pin stops that ring too, and says nobody was reached (so it is tried again)", "nobody was reached" in rang
            and len(calls()) == n and not H.OWED, rang)
        store.put(good, base)
        rode = asyncio.Event()

        async def rider():
            rode.set()
        from bridges.common import listen
        tap = asyncio.create_task(listen("postgresql://nobody@127.0.0.1:1/none", "true", None, None, on_idle=rider))
        try:
            await asyncio.wait_for(rode.wait(), 10)
        except asyncio.TimeoutError:
            pass
        tap.cancel()
        arm("W: a rider rides on while the database can't be reached", rode.is_set())
        from bridges.providers import registry
        registry._providers.clear()
        prov = registry.providers()["echo"]
        found, typed = await registry.search_contacts("ann", ["echo"]), await registry.search_contacts("15559", ["echo"], typed=True)
        arm("P: contacts come back ready to write to; a number is looked up only when a person typed it, and one with no "
            "account has no handle", [(c.handle, c.number) for c in found] == [("echo:u-ann", "15550001")]
            and await registry.search_contacts("15559", ["echo"]) == [] and [(c.handle, c.label) for c in typed] == [("", "+15559")],
            (found, typed))
        arm("P: a handle resolves to its own contact only", (await registry.resolve("echo:u-ann")).label == "Ann"
            and await registry.resolve("echo:u-bob") is None)
        at = "@" + "s.whatsapp.net"
        who = [await registry.resolve(f"echo:{h}") for h in (f"15550002{at}", f"15550002:7{at}", "880000000000077@" + "lid", f"1555000{at}")]
        arm("P: a phone's handle is the person the platform knows under another id, device or not; part of a number is nobody",
            [c and c.label for c in who] == ["Bo", "Bo", "Bo", None], who)
        arm("P: chats are people and groups", [(c.handle, c.kind) for c in await registry.list_chats(["echo"])]
            == [("echo:u-ann", "dm"), ("echo:g-shut", "group")])
        ok = await registry.send("echo:u-ann", "linked")
        led = await pool.fetchrow("SELECT caller, via, tool, ok FROM plugin_calls ORDER BY id DESC LIMIT 1")
        arm("P: a send goes through the gateway as core's channel door, on the ledger", ok.ok and ok.message_id
            and calls()[-1]["text"] == "linked" and tuple(led) == ("core:channel", "channel", "send", True), (ok, dict(led)))
        n, bad = len(calls()), await registry.send("echo:Ann", "hi")
        filed = await registry.send("echo:u-ann", files=("/tmp/x.png",))
        arm("P: a file isn't sent from here, and says so", not filed.ok and "files" in filed.error and len(calls()) == n, filed)
        arm("P: a name is no chat id: refused, nothing sent", not bad.ok and "chat ids" in bad.error and len(calls()) == n, bad)
        store.put({**store.get("echo", base), "accepted": {}}, base)
        off = await registry.send("echo:u-ann", "hi")
        try:
            unread = await prov.search_contacts("ann")
        except G.Unanswered as e:
            unread = str(e)
        arm("P: once the owner's acceptance is gone, neither reads nor sends", not off.ok and len(calls()) == n
            and "review" in unread, (off, unread))
        server.should_exit = True
        await task
        await uds.aclose()
        await pool.close()

    asyncio.run(main())
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
