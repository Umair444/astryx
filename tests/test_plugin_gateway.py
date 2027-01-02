#!/usr/bin/env python3
"""Oracle: the plugin gateway (src/astryx/plugins/gateway.py, docs/design/plugins.md §5), on a real MCP server and a
fixture Postgres. What a pure fixture can't show is shown here: what reached the plugin, and the races.

  G1 DOOR      a read-only call reaches the plugin and closes its ledger row (ms, ok); an ungranted call and a
               changed tool list never reach it; an argument outside the schema never reaches it
  G2 APPROVE   a spend writes ONE approval row carrying core's own card (the call's 45,000.00, whatever a frame might
               draw) and reaches nothing; approved, the same call goes through once; the same call again is a new
               approval (single-use); a changed amount under that approval is a new approval
  G3 RACE      two identical calls on one approval row at once: exactly one reaches the plugin; two spends against one
               allowance that has room for one: exactly one reaches the plugin, and the allowance is spent once
  G4 FAILURE   a plugin error closes the ledger row ok=false and comes back as isError (a failure, never rows)
  G5 SECRET    the org's secret is cut from what comes back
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
gate("test_plugin_gateway", REPO, deps=("asyncpg", "mcp", "httpx", "uvicorn"), env=False)

import asyncpg  # noqa: E402
from astryx.plugins import decide as D, gateway as G  # noqa: E402
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "test", "description": "x",
       "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
       "tools": {"get_menu": {"readonly": True},
                 "place_order": {"effect": "spend", "shows": ["order"],
                                 "money": {"amount": "amount", "currency": "PKR", "minor_units": 2, "payee": "payee"}},
                 "slow_order": {"effect": "spend", "money": {"amount": "amount", "currency": "PKR", "minor_units": 2}},
                 "broken": {"readonly": True}}}
ENTRY = {"id": "shop", "manifest": MAN}
CLASSES = {"get_menu": "readonly", "place_order": "spend", "slow_order": "spend", "broken": "readonly"}
AGENT = {"entity": "agent:cook", "agent": "cook", "via": "agent"}
TREE = {"agent:cook": {"parent": "agents"}, "agents": {"parent": "org"}, "org": {"parent": None}}
ORDER = {"payee": "Daraz", "amount": 4500000, "order": "f-12"}


def reached(log: Path, tool: str) -> int:
    try:
        return sum(1 for ln in log.read_text().splitlines() if json.loads(ln)["tool"] == tool)
    except FileNotFoundError:
        return 0


async def main(dsn: str, sock: str, log: Path):
    where = {"url": "http://localhost:8080/mcp", "uds": sock}
    async with G.session(where) as s:
        listed = G._tools(await s.list_tools())
        PIN = {"shop": (await G.pin_now(s, listed))[0]}
    conn = await asyncpg.connect(dsn)

    def go(tool, args, c=None, **kw):
        a = dict(where=where, classes=CLASSES, pins=PIN, grants={"shop"}, tree=TREE)
        a.update(kw)
        return G.run(c or conn, AGENT, ENTRY, tool, args, **a)

    print("G1 DOOR")
    r = await go("get_menu", {"city": "Lahore"})
    row = await conn.fetchrow("SELECT * FROM plugin_calls ORDER BY id DESC LIMIT 1")
    arm("a read-only call reaches the plugin", r["do"] == "call" and reached(log, "get_menu") == 1
        and "biryani" in json.dumps(r["result"]), r)
    arm("its ledger row is closed: ms, ok, the call's hash", row and row["ok"] and row["ms"] is not None
        and row["call_hash"] == D.call_hash("shop", "get_menu", {"city": "Lahore"}), dict(row or {}))
    r = await go("get_menu", {"city": "Lahore"}, grants=set())
    arm("ungranted: denied, nothing reaches the plugin", r["do"] == "deny" and reached(log, "get_menu") == 1)
    r = await go("get_menu", {"city": "Lahore"}, pins={"shop": "old"})
    arm("a changed tool list: denied, nothing reaches the plugin", r["do"] == "deny" and reached(log, "get_menu") == 1)
    r = await go("get_menu", {"city": "Lahore", "sneak": 1})
    arm("an argument outside the schema: denied", r["do"] == "deny" and reached(log, "get_menu") == 1)

    print("G2 APPROVE")
    r = await go("place_order", ORDER)
    card = dict(map(tuple, json.loads(await conn.fetchval("SELECT card FROM plugin_approvals WHERE id = $1",
                                                          r.get("approval") or 0) or "[]")))
    arm("a spend asks: one approval row, nothing reaches the plugin",
        r["do"] == "approve" and reached(log, "place_order") == 0, r)
    arm("the row carries core's own card: the call's amount, formatted", card.get("amount") == "PKR 45,000.00"
        and card.get("payee") == '"Daraz"', card)
    await conn.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1",
                       r["approval"])
    changed = await go("place_order", dict(ORDER, amount=45000000))
    arm("a changed amount under that approval is a new approval, not a call",
        changed["do"] == "approve" and reached(log, "place_order") == 0)
    r2 = await go("place_order", ORDER)
    arm("approved: the exact call goes through, once", r2["do"] == "call" and reached(log, "place_order") == 1, r2)
    r3 = await go("place_order", ORDER)
    arm("the same call again: a new approval (single-use)", r3["do"] == "approve" and reached(log, "place_order") == 1)

    print("G3 RACE")
    await conn.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1",
                       r3["approval"])
    c2 = await asyncpg.connect(dsn)
    # BEFORE, forced (abstractor-1 T1): the loser has read the approval in its snapshot, then waits at the await point
    # until the winner has consumed it and called; its own redeem must then fail (CONSUME's conditional)
    won, read = asyncio.Event(), asyncio.Event()

    async def hold(conn_):                          # both are past their snapshot here: order the two redeems
        if conn_ is c2:
            read.set()                              # the loser HAS read the approval
            await won.wait()                        # ... and redeems only after the winner used it
        else:
            await read.wait()                       # the winner redeems only once the loser has read it
    G.BEFORE_REDEEM = hold

    async def winner():
        try:
            return await go("place_order", ORDER)
        finally:
            won.set()
    both = await asyncio.gather(winner(), go("place_order", ORDER, c=c2))
    G.BEFORE_REDEEM = None
    arm("BEFORE: the loser read the approval, the winner used it first: the loser's redeem fails, one call reached",
        [b["do"] for b in both] == ["call", "deny"] and "another call used" in both[1].get("why", "")
        and reached(log, "place_order") == 2, [(b["do"], b.get("why", "")[:60]) for b in both])
    after = await go("place_order", ORDER, c=c2)
    arm("AFTER: a call reading after the approval was used asks a human again, and nothing runs",
        after["do"] == "approve" and reached(log, "place_order") == 2, after)
    await conn.execute("INSERT INTO plugin_allowances (plugin, tool, currency, cap_minor, set_by) "
                       "VALUES ('shop', 'place_order', 'PKR', 300000, 'owner')")
    small = dict(ORDER, amount=250000)
    both = await asyncio.gather(go("place_order", dict(small, order="a")), go("place_order", dict(small, order="b"), c=c2))
    spent = await conn.fetchval("SELECT spent_minor FROM plugin_allowances WHERE tool = 'place_order'")
    arm("two spends, room for one: exactly one reaches the plugin, spent once",
        sorted(b["do"] for b in both) == ["call", "deny"] and reached(log, "place_order") == 3 and spent == 250000,
        ([b["do"] for b in both], spent))
    await c2.close()

    print("G4 FAILURE")
    r = await go("broken", {})
    row = await conn.fetchrow("SELECT ok, ms FROM plugin_calls WHERE tool = 'broken'")
    arm("a plugin error: the ledger row closes ok=false; the result is isError, never rows",
        r["do"] == "call" and r["result"].get("isError") and row and row["ok"] is False and D.rows_of(r["result"]) is None,
        (r, dict(row or {})))

    print("G6 REVIEW FIXES")
    ok3 = [await go("place_order", dict(ORDER, order="w4")) for _ in range(3)]
    n = await conn.fetchval("SELECT count(*) FROM plugin_approvals WHERE call_hash = $1 AND approved_at IS NULL",
                            D.call_hash("shop", "place_order", dict(ORDER, order="w4")))
    arm("W4: three identical unapproved calls make one pending card", n == 1 and len({r["approval"] for r in ok3}) == 1,
        (n, [r.get("approval") for r in ok3]))
    w2 = await go("place_order", dict(ORDER, order="w2"))
    await conn.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1", w2["approval"])
    other = {"shop": "a-different-pin"}
    arm("W2: an approval given under other tools doesn't redeem after an update",
        (await go("place_order", dict(ORDER, order="w2"), pins=other))["do"] == "deny"
        and await conn.fetchval("SELECT used_at FROM plugin_approvals WHERE id = $1", w2["approval"]) is None)
    await conn.execute("UPDATE plugin_approvals SET expires = now() - interval '1 second' WHERE id = $1", w2["approval"])
    before = reached(log, "place_order")
    arm("W2: an expired approval asks again", (await go("place_order", dict(ORDER, order="w2")))["do"] == "approve"
        and reached(log, "place_order") == before)
    g1 = await go("place_order", dict(ORDER, order="g1"))
    await conn.execute("UPDATE plugin_approvals SET approved_at = now(), declined_at = now() WHERE id = $1", g1["approval"])
    pin_now = PIN["shop"]
    got = await G.redeem(conn, AGENT, "shop", "place_order", dict(ORDER, order="g1"),
                         {"do": "call", "approval": g1["approval"]}, None, "spend", pin_now)
    arm("G1: a Decline pressed after admit's snapshot wins at redeem: no call", got is None)
    sl = await go("slow_order", {"payee": "X", "amount": 100, "order": "s1"})
    await conn.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1", sl["approval"])
    r = await go("slow_order", {"payee": "X", "amount": 100, "order": "s1"}, timeout=1)
    await asyncio.sleep(3.5)
    row = await conn.fetchrow("SELECT ok, ms FROM plugin_calls WHERE tool = 'slow_order'")
    arm("W1: a timed-out spend that ran anyway is UNKNOWN in the ledger, never 'failed', and says don't retry",
        row and row["ok"] is None and row["ms"] is not None and reached(log, "slow_order") == 1
        and "UNKNOWN" in json.dumps(r.get("result")), (dict(row or {}), r))
    await conn.execute("INSERT INTO plugin_calls (caller, via, plugin, tool, call_hash, trigger) "
                       "VALUES ('agent:cook', 'pulse', 'shop', 'get_menu', 'h', 77)")
    q = G.RUNNING_SQL.replace("%s", "$1", 1).replace("%s", "$2", 1)
    run_now = await conn.fetchval(q, 77, G.running_bound())
    await conn.execute("UPDATE plugin_calls SET ts = now() - interval '1 hour' WHERE trigger = 77")
    run_old = await conn.fetchval(q, 77, G.running_bound())
    arm("G2: a trigger's open call is running; a killed one stops holding it after the bound", run_now and not run_old)
    arm("G2: another trigger isn't held by it", not await conn.fetchval(q, 78, G.running_bound()))

    print("G5 SECRET")
    arm("the org's secret is cut from what comes back",
        G._strip({"content": [{"type": "text", "text": "token sk-live-123 ok"}]}, ["sk-live-123"])
        == {"content": [{"type": "text", "text": "token [secret] ok"}]})
    arm("W3: the secret never goes over plain http", bool(G.may_carry_secret({"url": "http://shop.pk/mcp", "hosts": ["shop.pk"]})))
    arm("W3: nor over https to an undeclared host", bool(G.may_carry_secret({"url": "https://evil.pk/mcp", "hosts": ["shop.pk"]})))
    arm("W3: https to a declared host, or the plugin's own socket: yes",
        G.may_carry_secret({"url": "https://api.shop.pk/mcp", "hosts": ["*.shop.pk"]}) == ""
        and G.may_carry_secret({"url": "http://localhost:8080/mcp", "uds": "/x.sock"}) == "")
    try:
        async with G.session({"url": "http://127.0.0.1:9/mcp", "uds": None, "hosts": []}, secret="sk"):
            refused = False
    except PermissionError:
        refused = True
    arm("W3: a session that would send the secret over http is refused before any request", refused)
    await conn.close()


try:
    fx = fixture_db()
    db = fx.__enter__()
except FixtureUnavailable as e:
    print(f"NOT RUN: no fixture database ({e})")
    sys.exit(77)
tmp = Path(tempfile.mkdtemp(prefix="gw-"))
sock, log = str(tmp / "plugin.sock"), tmp / "calls.jsonl"
srv = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), sock, str(log)])
try:
    deadline = time.monotonic() + 30
    while not os.path.exists(sock):
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the fake plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)
    asyncio.run(main(db["url"], sock, log))
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
