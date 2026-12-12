#!/usr/bin/env python3
"""Oracle: plugin cards, step 1 (docs/design/plugins.md §8b): the card pages are pinned, and a card is recorded.

  K1 SAME PIN   a plugin with no card pins byte-identically to before cards existed (the echo fixture, as a literal):
                otherwise every accepted plugin would "move" at deploy (abstractor-1 70052, arm 1)
  K2 BOUNDED    a page of the wrong mimeType, too large, empty, unreadable or not ui:// is PinUnreadable, never
                "no page" (arm 2)
  K3 MISSING    a tool naming a page its server doesn't serve fails the pin: its calls are denied (arm 3)
  K4 RECORDED   an agent's call to a card tool records the card (its page's hash, the pin, who drew it); a pulse's
                call of the same tool draws none
Exit 0 · 1 · 77 (no fixture database: K3/K4 are not run)."""
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_plugin_cards", REPO, deps=("asyncpg", "mcp"), env=False)

from astryx.plugins import decide as D, gateway as G  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


ECHO_PIN = "f55fc2f003c29f0680acb78874071dfe4dc1594dacecc17fe0e437b29ee49317"   # before cards (12-12, f99e9468)


def serve(argv, env=None):
    p = subprocess.Popen(argv, env=env)
    return p


def wait_sock(sock, p):
    deadline = time.monotonic() + 30
    while not Path(sock).exists():
        if time.monotonic() > deadline or p.poll() is not None:
            raise SystemExit(f"FAIL: {sock} never served")
        time.sleep(0.1)


tmp = Path(tempfile.mkdtemp(prefix="cards-", dir="/tmp"))
procs = []
try:
    print("K1 SAME PIN")
    esock = tmp / "e.sock"
    procs.append(serve([sys.executable, str(REPO / "tests/fixtures/plugins/echo/server.py")],
                       {**os.environ, "ASTRYX_PLUGIN_DATA": str(tmp), "ASTRYX_PLUGIN_SOCKET": str(esock)}))
    wait_sock(esock, procs[-1])

    async def echo_pin():
        async with G.session({"url": "http://localhost:8080/mcp", "uds": str(esock)}) as s:
            return (await G.pin_now(s, G._tools(await s.list_tools())))[0]
    got = asyncio.run(echo_pin())
    arm("a plugin with no card pins exactly as before cards", got == ECHO_PIN, got)

    print("K2 BOUNDED")

    class Fake:
        def __init__(self, mime="text/html;profile=mcp-app", text="<p>x</p>", fail=False):
            self.mime, self.text, self.fail = mime, text, fail

        async def read_resource(self, uri):
            if self.fail:
                raise OSError("gone")
            return types.SimpleNamespace(contents=[types.SimpleNamespace(uri=uri, mimeType=self.mime, text=self.text)])

    T = [{"name": "t", "ui": "ui://p/x"}]

    def why(s, tools=T):
        try:
            asyncio.run(G.pages(s, tools, 2))
            return ""
        except G.PinUnreadable as e:
            return str(e)
    arm("the right page reads", asyncio.run(G.pages(Fake(), T, 2)) == {"ui://p/x": b"<p>x</p>"})
    arm("a page served as plain HTML is refused", "isn't served as" in why(Fake(mime="text/html")))
    arm("a page past the cap is refused", "larger than" in why(Fake(text="x" * (G.PAGE_MAX + 1))))
    arm("an empty page is refused", "empty" in why(Fake(text="")))
    arm("a page that won't read is refused, never pinned as no page", "didn't read" in why(Fake(fail=True)))
    arm("a uri that isn't ui:// is refused", "ui://" in why(Fake(), [{"name": "t", "ui": "https://x/y"}]))
    t1, t2 = {"name": "t", "description": "d", "inputSchema": {}}, {"name": "t", "description": "d", "inputSchema": {}, "ui": "ui://p/x", "visibility": ["app", "model"]}
    arm("a tool's card is part of what the owner accepts (pin and tool hash)", D.pin([t1], {}) != D.pin([t2], {})
        and D.tool_hash(t1) != D.tool_hash(t2))
    arm("the page's bytes are part of the pin", D.pin([t2], {}, {"ui://p/x": b"a"}) != D.pin([t2], {}, {"ui://p/x": b"b"}))
    pa, pb = asyncio.run(G.pin_now(Fake(text="<p>a</p>"), [t2])), asyncio.run(G.pin_now(Fake(text="<p>b</p>"), [t2]))
    arm("pin_now: a page whose bytes changed under the same uri moves the pin", pa[0] != pb[0] and pa[1] == {"ui://p/x": b"<p>a</p>"},
        (pa[0][:12], pb[0][:12]))

    try:
        from astryx.security.sqlguard.fixture import fixture_db
        fx = fixture_db()
        db = fx.__enter__()
    except Exception as e:  # noqa: BLE001
        print(f"  NOT RUN: no fixture database ({type(e).__name__})")
        print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
        sys.exit(1 if FAILS else 77)
    try:
        ssock, slog = tmp / "s.sock", tmp / "s.jsonl"
        bsock = tmp / "b.sock"
        procs.append(serve([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(ssock), str(slog)]))
        procs.append(serve([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(bsock), str(tmp / "b.jsonl"), "bad-card"]))
        wait_sock(ssock, procs[-2])
        wait_sock(bsock, procs[-1])

        async def main():
            import asyncpg
            MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "t", "description": "x",
                   "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
                   "tools": {"track_order": {"readonly": True}, "ghost": {"readonly": True}}}
            entry = {"id": "shop", "enabled": True, "manifest": MAN}
            print("K3 MISSING")
            async with G.session({"url": "http://localhost:8080/mcp", "uds": str(bsock)}) as s:
                try:
                    await G.pin_now(s, G._tools(await s.list_tools()))
                    arm("a tool naming an unserved page fails the pin", False)
                except G.PinUnreadable as e:
                    arm("a tool naming an unserved page fails the pin", "ui://shop/missing" in str(e), str(e))
            conn = await asyncpg.connect(db["url"])
            cls = {"track_order": "readonly", "ghost": "readonly"}
            out = await G.run(conn, {"entity": "agent:cook", "agent": "cook", "via": "agent"}, entry, "track_order",
                              {"order": "o-1"}, where={"url": "http://localhost:8080/mcp", "uds": str(bsock)},
                              classes=cls, pins={"shop": "whatever"}, grants={"shop"})
            arm("... and every call of that plugin is denied while it can't pin", out["do"] == "deny" and out.get("code") == "pin"
                and "can't be pinned" in out["why"], out)

            print("K4 RECORDED")
            async with G.session({"url": "http://localhost:8080/mcp", "uds": str(ssock)}) as s:
                tools = G._tools(await s.list_tools())
                pin, pages = await G.pin_now(s, tools)
            where = {"url": "http://localhost:8080/mcp", "uds": str(ssock)}
            out = await G.run(conn, {"entity": "agent:cook", "agent": "cook", "via": "agent"}, entry, "track_order",
                              {"order": "o-1"}, where=where, classes=cls, pins={"shop": pin}, grants={"shop"})
            row = await conn.fetchrow("SELECT * FROM plugin_cards WHERE id = $1", out.get("ui_card"))
            arm("an agent's call of a card tool records the card: its page's hash, the pin, who drew it",
                out["do"] == "call" and row and row["page_sha"] == hashlib.sha256(pages["ui://shop/track"]).hexdigest()
                and row["pin"] == pin and row["made_by"] == "agent:cook" and row["uri"] == "ui://shop/track"
                and json.loads(row["args"]) == {"order": "o-1"}, (out, dict(row or {})))
            out = await G.run(conn, {"entity": "agent:cook", "agent": "cook", "via": "pulse"}, entry, "track_order",
                              {"order": "o-2"}, where=where, classes=cls, pins={"shop": pin}, grants={"shop"})
            arm("a pulse's call of the same tool draws no card (no person is shown it)", out["do"] == "call" and "ui_card" not in out, out)
            out = await G.run(conn, {"entity": "agent:cook", "agent": "cook", "via": "agent"}, entry, "get_menu",
                              {"city": "x"}, where=where, classes={**cls, "get_menu": "readonly"}, pins={"shop": pin}, grants={"shop"})
            arm("a tool with no card draws none", out["do"] == "call" and "ui_card" not in out, out)
            await conn.close()

        asyncio.run(main())
    finally:
        fx.__exit__(None, None, None)
finally:
    for p in procs:
        p.terminate()
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
