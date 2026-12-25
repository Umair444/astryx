"""Oracle for the shipped channel parity (pulse/shipped_triggers/channel_parity.py).

  J  the join, pure: heard and sent, both directions; ours, in flight, before the floor, past the read's reach: never
  W  on a fixture database with the real intake and routes: a stranger on a closed chat, a mention-only route and a
     disabled one are not losses; a lost message is named once, by count and time and never by its words or its chat; a
     channel that doesn't answer is unknown; since the flip, never before it

Run: venv/bin/python tests/test_channel_parity.py · Exit 0 · 1 · 77 (no fixture database: W is not run)"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.plugins import reads, store  # noqa: E402
from astryx.plugins.gateway import Unanswered  # noqa: E402
from astryx.pulse.shipped_triggers import channel_parity as P  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    FAILS.extend([] if ok else [name])


NOW = datetime.now(timezone.utc)


def ago(hours):
    return NOW - timedelta(hours=hours)


def msg(i, hours, mine=False, text="words nobody may repeat", sender="ann1"):
    return {"id": i, "at": ago(hours).isoformat(), "from_me": mine, "sender": None if mine else sender, "sender_name": None,
            "text": text, "media": None}


def join(history, heard=(), sent=(), taken=lambda m: True, floor=ago(48), ceiling=ago(0.75)):
    return P.lost(history, set(heard), list(sent), taken, floor, ceiling)


def row(i, hours, ids):
    return {"id": i, "from_agent": "cook", "ts": ago(hours), "ids": ids}


arm("J a person's message with no row is lost; one with a row is not", list(join([msg("a", 2), msg("b", 3)], ["b"])) == ["a"])
arm("J one lost in the middle is seen though later ones landed", list(join([msg("a", 2), msg("b", 3), msg("c", 4)], ["a", "c"])) == ["b"])
arm("J our own, one still in flight, one before the floor, and one the intake drops are no loss",
    not join([msg("a", 2, mine=True), msg("b", 0.1), msg("c", 60)]) and not join([msg("d", 2)], taken=lambda m: False))
got = join([msg("a", 2, mine=True)], sent=[row(7, 2, ["a"]), row(8, 3, ["x"]), row(9, 3, ["a", "y"])])
arm("J a sent row the platform doesn't hold is lost, any part of it", sorted(got) == ["x", "y"] and got["x"][0] == "sent", got)
arm("J the platform's copy counts only when it says we wrote it", list(join([msg("a", 2)], heard=["a"], sent=[row(7, 2, ["a"])])) == ["a"])
full = [msg(str(n), 1 + n / 100, mine=True) for n in range(P.DEPTH)]
arm("J a full read vouches only for what it reaches", not join(full, sent=[row(7, 30, ["old"])])
    and list(join(full[:-1], sent=[row(7, 30, ["old"])])) == ["old"])

try:
    import psycopg
    from astryx.security.sqlguard.fixture import fixture_db
    fxcm = fixture_db()
    fx = fxcm.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    sys.exit(1 if FAILS else 77)
try:
    os.environ["ASTRYX_DSN"] = fx["dsn"]  # org-home: fixture-bound: the test BINDS its fixture DSN here (a write)
    from astryx.core import channels
    from astryx.pulse.pulse_run import Ctx
    man = json.loads((REPO / "tests/fixtures/plugins/echo/astryx-plugin.json").read_text())
    entry = {"id": "echo", "manifest": man, "enabled": True, "installed": ago(48).strftime("%Y-%m-%dT%H:%M:%SZ")}
    [echo] = channels.table((), [entry])[0]
    channels.plugins = lambda: (echo,)
    store.read = lambda *a: [entry]
    reads.sources = lambda *a: [reads.Source("echo", {})]
    chats = {}

    async def history(_src, chat, _limit):
        if chats[chat] is None:
            raise Unanswered("history: ConnectError")
        return chats[chat]
    reads.history = history
    with psycopg.connect(fx["dsn"], autocommit=True) as c:
        def route(chat, **rule):
            c.execute("INSERT INTO route (channel, chat, agent, purpose, rule, opened_by, opened) VALUES "
                      "('echo', %s, 'cook', 'standing', %s, 'owner', %s)", (chat, json.dumps({"enabled": True, **rule}), ago(72)))
            chats[chat] = []

        def wire(chat, frm, org, hours, **delivery):
            c.execute("INSERT INTO messages (from_agent, from_org, to_agent, thread, body, status, ts, delivery) VALUES "
                      "(%s, %s, 'cook', %s, 'b', 'delivered', %s, %s)", (frm, org, f"ec:{chat}", ago(hours), json.dumps(delivery)))

        route("u-open", open=True)
        route("u-shut", open=False)
        route("g-tagged", open=True, wake="tagged")
        route("u-off", enabled=False, open=True)
        chats["u-open"] = [msg("in1", 2), msg("out1", 3, mine=True)]
        wire("u-open", "ec-ann1", "echo", 2, inbound_id="in1")
        wire("u-open", "cook", "local", 3, message_id="out1")
        chats["u-shut"] = [msg("s1", 2)]
        chats["g-tagged"] = [msg("t1", 2)]
        chats["u-off"] = [msg("o1", 2)]
        ctx = Ctx({})
        arm("W all there; a stranger on a closed chat, a mention-only route and a disabled one are no loss",
            P.channel_parity(ctx) is None and ctx.state["last"] is None, ctx.state)
        c.execute("INSERT INTO identity (wire_name) VALUES ('owner') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO identity_handle (channel, account, identity_id) SELECT 'echo', 'own1', id FROM identity WHERE "
                  "wire_name = 'owner'")
        chats["u-shut"].append(msg("s2", 2, sender="own1"))
        wire("u-open", "cook", "local", 4, message_id="ghost", message_ids=["ghost"])
        said = P.channel_parity(ctx) or ""
        arm("W the owner's lost word on a closed chat, and a send the platform never got, are named", "1 message(s) people wrote"
            in said and "1 message(s) sent" in said and "from cook" in said, said)
        arm("W ...never by a word of them, their chat or their sender", not any(x in said + json.dumps(ctx.state) for x in
            ("nobody may repeat", "u-shut", "u-open", "own1", "ann1")), said)
        arm("W ...once, until something else is lost", P.channel_parity(ctx) is None)
        chats["u-open"].append(msg("in2", 1))
        arm("W ...which is said at once", "2 message(s)" not in (more := P.channel_parity(ctx) or "") and more.count("people wrote") == 2, more)
        before = dict(ctx.state)
        chats.update({k: None for k in chats})
        arm("W a channel that doesn't answer is unknown: nothing said, nothing forgotten", P.channel_parity(ctx) is None
            and ctx.state == before)
        chats.update({k: [msg("in2", 1)] if k == "u-open" else [] for k in chats})
        entry["carries"] = ago(0.9).strftime("%Y-%m-%dT%H:%M:%SZ")
        fresh = Ctx({})
        arm("W nothing from before the plugin took the channel over counts", P.channel_parity(fresh) is None)
finally:
    fxcm.__exit__(None, None, None)

import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    import importlib
    importlib.reload(store)
    base = Path(d)
    store.install(man, base=base)
    on = store.set_carries("echo", True, base)["carries"]
    arm("F a new version doesn't flip the channel back", store.install({**man, "version": "9.9.9"}, base=base).get("carries") == on)
    arm("F the flip records when; undone, it leaves nothing", P.when(on) is not None and "carries" not in store.set_carries("echo", False, base), on)

print("ALL PASS" if not FAILS else f"FAIL ({len(FAILS)})")
sys.exit(1 if FAILS else 0)
