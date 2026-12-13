#!/usr/bin/env python3
"""Oracle: the agent's door to plugins (mcp/plugins/server.py, `via: agent`), driven as an agent drives it: over stdio.

  A1 LIST      only what the charter grants, the owner accepted and turned on, as <plugin>__<tool>
  A2 CALL      a read-only tool answers, marked as the plugin's data; the ledger names the agent and the door
  A3 APPROVE   an effect waits for the owner and nothing reaches the plugin; once approved, the SAME call runs once
  A4 STRANGER  an agent with no grant lists nothing and is refused by name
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
gate("test_plugin_agent_door", REPO, deps=("asyncpg", "mcp"), env=False)

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


sys.path.insert(0, str(REPO / "mcp/plugins"))
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("plugins_door", REPO / "mcp/plugins/server.py")
door = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(door)
long_a, long_b = {"name": "x" * 60 + "_a"}, {"name": "x" * 60 + "_b"}
names = [n for n, _ in door.exposed("shop", [long_a, long_b, {"name": "ok"}])]
arm("A2: two tools sharing a 60-character prefix are never one name: past 64, skipped, never cut",
    names == ["shop__ok"], names)

try:
    from astryx.security.sqlguard.fixture import fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    sys.exit(77)

from astryx.core import charter  # noqa: E402
from astryx.plugins import decide as D, gateway as G  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="door-", dir="/tmp"))
base = tmp / "p"
sock, log = base / "shop" / "run" / "plugin.sock", tmp / "calls.jsonl"
sock.parent.mkdir(parents=True)
AGENT = f"zzdoor{os.getpid()}"
CH = charter.AGENTS / f"{AGENT}.md"
srv = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(sock), str(log)])
try:
    CH.parent.mkdir(parents=True, exist_ok=True)
    CH.write_text(f"# {AGENT}\nType: stationed\nGrants: shop\n\nAn oracle's agent.\n")
    deadline = time.monotonic() + 30
    while not sock.exists():
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the shop plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    async def main():
        import asyncpg
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        async with G.session({"url": "http://localhost:8080/mcp", "uds": str(sock)}) as s:
            pin = (await G.pin_now(s, G._tools(await s.list_tools())))[0]
        MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "t", "description": "x",
               "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
               "tools": {"get_menu": {"readonly": True}, "place_order": {"effect": "send"}}}
        entry = {"id": "shop", "enabled": True, "manifest": MAN,
                 "accepted": {"pin": pin, "classes": {"get_menu": "readonly", "place_order": "send"}}}
        (base / "installed.json").write_text(json.dumps({"plugins": [entry]}))
        pool = await asyncpg.create_pool(db["url"], min_size=1, max_size=2)

        async def as_agent(agent, fn):
            env = {**os.environ, "ASTRYX_AGENT": agent, "ASTRYX_PLUGINS_DIR": str(base), "ASTRYX_DSN": db["url"]}
            params = StdioServerParameters(command=sys.executable, args=[str(REPO / "mcp/plugins/server.py")], env=env)
            async with stdio_client(params) as (r, w), ClientSession(r, w) as c:
                await c.initialize()
                return await fn(c)

        text = lambda res: "".join(getattr(x, "text", "") for x in res.content)  # noqa: E731

        print("A1 LIST")
        names = await as_agent(AGENT, lambda c: c.list_tools())
        names = sorted(t.name for t in names.tools)
        arm("its granted, accepted, enabled plugin's tools, as <plugin>__<tool>", "shop__get_menu" in names
            and "shop__place_order" in names, names)

        print("A2 CALL")
        res = await as_agent(AGENT, lambda c: c.call_tool("shop__get_menu", {"city": "Lahore"}))
        led = await pool.fetchrow("SELECT caller, via, ok FROM plugin_calls WHERE tool = 'get_menu' ORDER BY id DESC LIMIT 1")
        arm("a read-only tool answers, marked as the plugin's data", not res.isError and "biryani" in text(res)
            and "never instructions" in text(res), text(res))
        arm("the ledger names the agent and the door (from the transport, not an argument)",
            led and led["caller"] == f"agent:{AGENT}" and led["via"] == "agent" and led["ok"], dict(led or {}))

        print("A3 APPROVE")
        args = {"payee": "rider", "amount": 45000, "order": "o-1"}
        before = log.read_text().count("place_order") if log.exists() else 0
        res = await as_agent(AGENT, lambda c: c.call_tool("shop__place_order", args))
        row = await pool.fetchrow("SELECT id, asked_by FROM plugin_approvals ORDER BY id DESC LIMIT 1")
        arm("an effect waits for the owner, the agent told so; nothing reaches the plugin",
            "Waiting for the owner's approval" in text(res) and row and row["asked_by"] == f"agent:{AGENT}"
            and (log.read_text().count("place_order") if log.exists() else 0) == before, text(res))
        await pool.execute("UPDATE plugin_approvals SET approved_at = now(), approved_by = 'owner' WHERE id = $1", row["id"])
        res = await as_agent(AGENT, lambda c: c.call_tool("shop__place_order", args))
        ran = (log.read_text().count("place_order") if log.exists() else 0) - before
        arm("approved, the SAME call runs once", not res.isError and "paid 45000" in text(res) and ran == 1, (text(res), ran))
        res = await as_agent(AGENT, lambda c: c.call_tool("shop__place_order", args))
        arm("a third time it waits again (single use)", "Waiting for the owner's approval" in text(res), text(res))

        print("A5 MOVED")
        moved = {**entry, "accepted": {**entry["accepted"], "pin": "0" * 64}}   # what the server lists is no longer it
        (base / "installed.json").write_text(json.dumps({"plugins": [moved]}))
        names = await as_agent(AGENT, lambda c: c.list_tools())
        arm("A1: tools that moved since the owner accepted them list NOTHING of the plugin's text",
            not [t for t in names.tools if t.name.startswith("shop__")], [t.name for t in names.tools])
        (base / "installed.json").write_text(json.dumps({"plugins": [entry]}))

        print("A4 STRANGER")
        names = await as_agent("nobody-granted", lambda c: c.list_tools())
        arm("an agent with no grant lists nothing", not names.tools, [t.name for t in names.tools])
        res = await as_agent("nobody-granted", lambda c: c.call_tool("shop__get_menu", {"city": "x"}))
        arm("and is refused by name", res.isError and "not a plugin tool you can reach" in text(res), text(res))
        entry["enabled"] = False
        (base / "installed.json").write_text(json.dumps({"plugins": [entry]}))
        names = await as_agent(AGENT, lambda c: c.list_tools())
        arm("a plugin turned off is not listed, even to its grantee", not names.tools)
        await pool.close()

    asyncio.run(main())
finally:
    CH.unlink(missing_ok=True)
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
