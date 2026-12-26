#!/usr/bin/env python3
"""Oracle: the reconciler (H3, docs/design/plugins.md §5): plugin_unexplained is empty after every legitimate kind of
call, and shows every forged one a process at the org's uid could write past the gateway.

  R1 HEALTHY   a read, an approved effect, an allowance effect (real calls through the gateway): nothing unexplained
  R2 FORGED    an effect with no basis; an approval basis whose row was never approved; one approved for another call;
               an allowance basis with no allowance; an approval consumed with no call: each one shows
Exit 0 · 1 · 77 (no fixture database)."""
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
gate("test_plugin_reconcile", REPO, deps=("asyncpg", "mcp"), env=False)

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


try:
    from astryx.security.sqlguard.fixture import fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    sys.exit(77)

from astryx.plugins import gateway as G  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="recon-", dir="/tmp"))
sock, log = tmp / "s.sock", tmp / "s.jsonl"
srv = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(sock), str(log)])
try:
    deadline = time.monotonic() + 30
    while not sock.exists():
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the shop plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    async def main():
        import asyncpg
        conn = await asyncpg.connect(db["url"])
        where = {"url": "http://localhost:8080/mcp", "uds": str(sock)}
        async with G.session(where) as s:
            pin = (await G.pin_now(s, G._tools(await s.list_tools())))[0]
        money = {"amount": "amount", "currency": "PKR", "minor_units": 2, "payee": "payee"}
        MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "t", "description": "x",
               "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
               "tools": {"get_menu": {"readonly": True}, "place_order": {"effect": "spend", "money": money}}}
        entry = {"id": "shop", "enabled": True, "manifest": MAN}
        cls = {"get_menu": "readonly", "place_order": "spend"}
        AG = {"entity": "agent:cook", "agent": "cook", "via": "agent"}
        run = lambda tool, args: G.run(conn, AG, entry, tool, args, where=where, classes=cls, pins={"shop": pin},  # noqa: E731
                                       grants={"shop"}, usage={}, tree={"agent:cook": {"parents": ["agents"]}, "agents": {"parents": ["org"]}})
        unexplained = lambda: conn.fetch("SELECT kind, basis, tool FROM plugin_unexplained ORDER BY kind, id")  # noqa: E731

        print("R1 HEALTHY")
        r = await run("get_menu", {"city": "x"})
        order = {"payee": "rider", "amount": 45000, "order": "o-1"}
        a = await run("place_order", order)
        await conn.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1", a["approval"])
        b = await run("place_order", order)
        await conn.execute("INSERT INTO plugin_allowances (plugin, tool, currency, cap_minor, set_by) VALUES "
                           "('shop', 'place_order', 'PKR', 1000000, 'owner')")
        d = await run("place_order", dict(order, order="o-2"))
        bases = [x["basis"] for x in await conn.fetch("SELECT basis FROM plugin_calls ORDER BY id")]
        arm("the gateway records what let each call run", [r["do"], b["do"], d["do"]] == ["call"] * 3
            and bases == ["read", "approval", "allowance"], (bases, r["do"], b["do"], d["do"]))
        got = await unexplained()
        arm("a read, an approved effect and an allowance effect leave nothing unexplained", got == [], [dict(x) for x in got])

        os.environ["ASTRYX_DSN"] = db["url"]  # org-home: fixture-bound: the test BINDS its fixture DSN here (a write)
        from astryx.pulse.pulse_run import Ctx
        from astryx.pulse.shipped_triggers.plugin_unexplained import plugin_unexplained as watch
        await conn.execute("INSERT INTO route (channel, chat, agent, purpose, rule, opened_by) VALUES ('telegram', '777', 'seed', "
                           "'standing', '{\"enabled\": true}', 'owner')")
        ctx = Ctx({})
        look = lambda: asyncio.to_thread(watch, ctx)  # noqa: E731
        arm("the watch: an honest ledger is silent", await look() is None and ctx.state["last"] is None, ctx.state)
        print("R2 FORGED (what a process at the org's uid could write past the gateway)")
        forge = "INSERT INTO plugin_calls (caller, via, plugin, tool, call_hash, approval, class, basis, ms, ok) VALUES " \
                "('agent:cook', 'agent', 'shop', 'place_order', $1, $2, 'spend', $3, 5, true) RETURNING id"
        await conn.fetchval(forge, "h1", None, None)
        arm("an effect with no basis shows", any(x["basis"] == "none" for x in await unexplained()))
        said = await look() or ""
        arm("the watch: it is named, with who and what, to be turned off first", "shop.place_order by agent:cook" in said
            and "basis: none" in said and "turn the plugin off" in said, said)
        arm("the watch: ...to the owner himself too: its own agent may be the one it names", [(w["to_agent"], w["thread"]) for w in
            ctx.wakes] == [("owner", "tg:777")] and "shop.place_order by agent:cook" in ctx.wakes[0]["body"], ctx.wakes)
        arm("the watch: ...once, not every five minutes", await look() is None and len(ctx.wakes) == 1)
        await conn.fetchval(forge, "h1b", None, None)
        arm("the watch: ...and at once for another", "(2)" in (await look() or ""))
        from astryx.pulse.shipped_triggers.plugin_unexplained import line
        import datetime
        arm("the watch: a row's own words can't swell the alarm", len(line({"kind": "call", "id": 1, "plugin": "x" * 9000,
            "tool": "y" * 9000, "caller": "z" * 9000, "ts": datetime.datetime.now().astimezone(), "basis": "none"})) < 400)
        await conn.execute("DELETE FROM plugin_calls WHERE call_hash IN ('h1', 'h1b')")
        await conn.execute("ALTER VIEW plugin_unexplained RENAME TO plugin_unexplained_gone")
        try:
            blind = await look()
        except Exception as e:  # noqa: BLE001
            blind = type(e).__name__
        await conn.execute("ALTER VIEW plugin_unexplained_gone RENAME TO plugin_unexplained")
        arm("the watch: a ledger it can't read is an error, never 'nothing wrong'", blind == "UndefinedTable", blind)
        pending = await conn.fetchval("INSERT INTO plugin_approvals (plugin, tool, call_hash, pin, card, asked_by) VALUES "
                                      "('shop', 'place_order', 'h2', $1, '[]', 'agent:cook') RETURNING id", pin)
        await conn.fetchval(forge, "h2", pending, "approval")
        arm("an approval basis whose row was never approved shows", any(x["basis"] == "approval" for x in await unexplained()))
        await conn.execute("UPDATE plugin_approvals SET approved_at = now(), used_at = now(), approved_by = 'owner', "
                           "call_hash = 'another' WHERE id = $1", pending)
        arm("... and one approved and used for ANOTHER call", any(x["basis"] == "approval" for x in await unexplained()))
        await conn.execute("DELETE FROM plugin_calls WHERE call_hash = 'h2'")
        arm("an approval consumed with no call recorded shows", any(x["kind"] == "approval" for x in await unexplained()))
        await conn.execute("DELETE FROM plugin_approvals WHERE id = $1", pending)
        await conn.execute("DELETE FROM plugin_allowances")
        await conn.fetchval(forge, "h3", None, "allowance")
        arm("an allowance basis with no allowance shows", any(x["basis"] == "allowance" for x in await unexplained()))
        await conn.execute("DELETE FROM plugin_calls WHERE call_hash = 'h3'")
        await conn.fetchval(forge, "h4", None, "read")
        arm("an effect claiming it was a read shows", any(x["basis"] == "read" for x in await unexplained()))
        await conn.close()

    asyncio.run(main())
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
