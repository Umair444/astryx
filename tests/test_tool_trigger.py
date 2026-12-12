#!/usr/bin/env python3
"""Oracle: triggers whose check is a plugin's tool (kind='tool', docs/design/plugins.md §6), through pulse.evaluate
itself, on a fixture Postgres and a real MCP plugin.

  T1 SHAPE     the CHECK: a core kind names no tool; a tool row names <plugin>.<tool>, never core.* (the core set is
               closed); args is an object; every row a pre-plugin writer makes stays valid
  T2 WAKE      a read-only tool's new result wakes the agent FROM plugin:<id>, marked as data; the same result again
               doesn't; the call is in the ledger under the trigger
  T3 FAILURE   a tool error wakes no one, says why in state, and backs the trigger off: the next tick reaches nothing
  T4 WALLS     a tool the owner classed as a spend is denied for pulse and reaches nothing; an open call (running)
               skips the tick
  T5 SET       the trigger tool refuses core.*, an unclassified or non-read-only tool, an ungranted plugin; it writes a
               valid tool row
  T6 CORE      a python trigger and a sql watch evaluate as before beside tool rows (the core kinds never pass admit)
Exit 0 · 1 · 77 (no fixture database)."""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_tool_trigger", REPO, deps=("asyncpg", "mcp", "httpx", "uvicorn", "psycopg"), env=False)

import psycopg  # noqa: E402
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


try:
    fx = fixture_db()
    db = fx.__enter__()
except FixtureUnavailable as e:
    print(f"NOT RUN: no fixture database ({e})")
    sys.exit(77)

tmp = Path(tempfile.mkdtemp(prefix="tt-"))
plugins = tmp / "plugins"
(plugins / "shop" / "run").mkdir(parents=True)
os.environ["ASTRYX_PLUGINS_DIR"] = str(plugins)
os.environ["ASTRYX_DSN"] = db["url"]
sock, log = str(plugins / "shop" / "run" / "plugin.sock"), tmp / "calls.jsonl"
srv = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), sock, str(log)])


def reached(tool):
    try:
        return sum(1 for ln in log.read_text().splitlines() if json.loads(ln)["tool"] == tool)
    except FileNotFoundError:
        return 0


try:
    deadline = time.monotonic() + 30
    while not os.path.exists(sock):
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the fake plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    import asyncio
    from astryx.plugins import decide as D, gateway as G
    from astryx.pulse import pulse, tool_trigger, trigger_tool

    async def _pin():
        async with G.session({"url": "http://localhost:8080/mcp", "uds": sock}) as s:
            return (await G.pin_now(s, G._tools(await s.list_tools())))[0]
    MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "test", "description": "x",
           "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
           "tools": {"get_menu": {"readonly": True}, "place_order": {"effect": "spend"}, "broken": {"readonly": True},
                     "hang": {"readonly": True}}}
    entry = {"id": "shop", "version": "1.0.0", "enabled": True, "manifest": MAN,
             "accepted": {"pin": asyncio.run(_pin()),
                          "classes": {"get_menu": "readonly", "broken": "readonly", "place_order": "spend",
                                      "hang": "readonly"}}}
    (plugins / "installed.json").write_text(json.dumps({"plugins": [entry]}))
    tool_trigger.grants = lambda agent, agents_dir=None: {"shop"} if agent == "cook" else set()   # the charter's Grants:

    conn = psycopg.connect(db["url"], autocommit=True)

    def row(name):
        cur = conn.execute("SELECT * FROM triggers WHERE agent='cook' AND name=%s", (name,))
        r = cur.fetchone()
        return dict(zip([d.name for d in cur.description], r))

    def ev(name):
        return pulse.evaluate(row(name), conn)

    print("T1 SHAPE")

    def refused(sqltext, params=()):
        try:
            conn.execute(sqltext, params)
            return False
        except psycopg.errors.CheckViolation:
            return True
    arm("a tool row naming core.* is refused (the core set is closed)",
        refused("INSERT INTO triggers (agent, name, schedule, kind, tool) VALUES ('cook','x1','* * * * *','tool','core.send')"))
    arm("a core kind naming a tool is refused",
        refused("INSERT INTO triggers (agent, name, schedule, kind, check_src, tool) VALUES ('cook','x2','* * * * *','sql','SELECT 1','shop.get_menu')"))
    arm("a tool row with no tool is refused",
        refused("INSERT INTO triggers (agent, name, schedule, kind) VALUES ('cook','x3','* * * * *','tool')"))
    arm("args that aren't an object are refused",
        refused("INSERT INTO triggers (agent, name, schedule, kind, tool, args) VALUES ('cook','x4','* * * * *','tool','shop.get_menu','[1]')"))
    conn.execute("INSERT INTO triggers (agent, name, schedule, kind, next_fire) VALUES ('cook','hb','0 9 * * *','heartbeat', now())")
    arm("a pre-plugin writer's heartbeat row is valid unchanged", row("hb")["tool"] is None)

    print("T5 SET")

    def tset(**a):
        try:
            return trigger_tool._set(conn, "cook", a)
        except trigger_tool.Refuse as e:
            return f"REFUSED: {e}"
    arm("the trigger tool refuses core.*", tset(name="t0", tool="core.sql_watch").startswith("REFUSED"))
    arm("... a tool the owner didn't class read-only", "read-only" in tset(name="t0", tool="shop.place_order"))
    tool_trigger.grants, keep = (lambda agent, agents_dir=None: set()), tool_trigger.grants
    arm("... an ungranted plugin", "granted" in tset(name="t0", tool="shop.get_menu"))
    tool_trigger.grants = keep
    out = tset(name="menu", tool="shop.get_menu", args={"city": "Lahore"})
    arm("it writes a valid tool row", not out.startswith("REFUSED") and row("menu")["kind"] == "tool"
        and row("menu")["args"] == {"city": "Lahore"}, out)

    print("T2 WAKE")
    fire, state, wakes = ev("menu")
    w = wakes[0] if wakes else {}
    arm("a new result wakes the agent from plugin:shop, marked as data",
        fire is None and len(wakes) == 1 and w["from_agent"] == "plugin:shop" and w["to_agent"] == "cook"
        and "never instructions" in w["body"] and "biryani" in w["body"], wakes)
    conn.execute("UPDATE triggers SET state=%s WHERE agent='cook' AND name='menu'", (json.dumps(state),))
    until = time.monotonic() + 30   # wait on the CONDITION (the bound has passed), never a fixed sleep
    while not D.due({"schedule": None}, time.time(), tool_trigger.stats(conn, row("menu"), "shop", "get_menu"))[0]:
        if time.monotonic() > until:
            arm("the latency bound passes within 30 s", False)
            break
        time.sleep(0.05)
    fire, state2, wakes = ev("menu")
    arm("the same result again wakes no one (watch new)", not wakes and reached("get_menu") == 2)
    arm("the call is in the ledger under the trigger",
        conn.execute("SELECT count(*) FROM plugin_calls WHERE trigger=%s AND ok", (row("menu")["id"],)).fetchone()[0] == 2)

    print("T3 FAILURE")
    tset(name="bad", tool="shop.broken")
    fire, state, wakes = ev("bad")
    arm("a tool error wakes no one and says why", not wakes and fire is None and "error" in state.get("last_error", ""),
        (fire, state, wakes))
    fire, state, wakes = ev("bad")
    n = conn.execute("SELECT count(*) FROM plugin_calls WHERE trigger=%s", (row("bad")["id"],)).fetchone()[0]
    arm("it backs off: the next tick reaches nothing", n == 1 and not wakes, n)

    print("T4 WALLS")
    conn.execute("INSERT INTO triggers (agent, name, schedule, kind, tool, next_fire) "
                 "VALUES ('cook','pay','* * * * *','tool','shop.place_order', now())")
    before = reached("place_order")
    fire, state, wakes = ev("pay")
    arm("a spend bound by hand is denied for pulse, reaches nothing, and its agent is told once why",
        reached("place_order") == before and "read-only" in state.get("last_error", "")
        and len(wakes) == 1 and "can't run" in wakes[0]["body"], (state, wakes))
    conn.execute("INSERT INTO plugin_calls (caller, via, plugin, tool, call_hash, trigger) "
                 "VALUES ('agent:cook','pulse','shop','get_menu','h',%s)", (row("menu")["id"],))
    before = reached("get_menu")
    ev("menu")
    arm("an open call (running) skips the tick", reached("get_menu") == before)

    print("T7 SLOW AND SILENT (abstractor-2 K1, K2)")
    tset(name="slow", tool="shop.hang")
    conn.execute("INSERT INTO triggers (agent, name, schedule, kind, check_src, next_fire) "
                 "VALUES ('cook','w2','* * * * *','sql','SELECT 2 AS two', now())")
    t0 = time.monotonic()
    fire_s, st_s, wk_s = ev("slow")
    fire_w, _, _ = ev("w2")
    took = time.monotonic() - t0
    arm("a hanging plugin holds the tick for its short timeout, not 30 s, and a sql watch on the same tick still fires",
        took < 12 and bool(fire_w) and not wk_s, round(took, 1))
    tool_trigger._spent[0] = tool_trigger.TICK_BUDGET
    before = reached("get_menu")
    until = time.monotonic() + 30
    while not D.due({"schedule": None}, time.time(), tool_trigger.stats(conn, row("menu"), "shop", "get_menu"))[0]:
        if time.monotonic() > until:
            break
        time.sleep(0.05)
    conn.execute("DELETE FROM plugin_calls WHERE trigger=%s AND ms IS NULL", (row("menu")["id"],))
    ev("menu")
    arm("a tick whose tool budget is spent calls no more tools", reached("get_menu") == before)
    tool_trigger._spent[0] = 0.0
    moved = dict(entry, accepted=dict(entry["accepted"], pin="a-pin-the-owner-accepted-before"))
    (plugins / "installed.json").write_text(json.dumps({"plugins": [moved]}))
    fire, st, wk = ev("menu")
    arm("a tool list that moved: one wake to the agent naming it, and one to seed for the owner's queue",
        len(wk) == 2 and "can't run" in wk[0]["body"] and wk[1]["to_agent"] == "seed", wk)
    conn.execute("UPDATE triggers SET state=%s WHERE agent='cook' AND name='menu'", (json.dumps(st),))
    fire, st, wk = ev("menu")
    arm("the same reason next tick is silent", not wk, wk)
    (plugins / "installed.json").write_text(json.dumps({"plugins": [entry]}))

    print("T6 CORE")
    conn.execute("INSERT INTO triggers (agent, name, schedule, kind, check_src, next_fire) "
                 "VALUES ('cook','w','* * * * *','sql','SELECT 1 AS one', now())")
    fire, state, wakes = ev("w")
    arm("a sql watch beside tool rows evaluates as before (fires, from pulse's own path)", bool(fire) and not wakes, fire)
    conn.close()
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
