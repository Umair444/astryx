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
gate("test_plugin_cards", REPO, deps=("asyncpg", "mcp", "httpx", "fastapi"), env=False)

from astryx.plugins import decide as D, gateway as G, login, store  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


ECHO_PIN = "f55fc2f003c29f0680acb78874071dfe4dc1594dacecc17fe0e437b29ee49317"   # before cards (12-12, f99e9468)


def serve(argv, env=None):
    # own-env: a fixture plugin server (plain MCP over a socket); it never opens the database or reads the registry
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

    print("K5 FRAME")
    from astryx.plugins import card as K
    f1 = K.framed('<!doctype html><html><head><title>x</title><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body>hi</body></html>')
    arm("core's CSP is the FIRST child of <head>, before any byte of the plugin's", f1.index(K.META) == f1.index("<head>") + len("<head>"))
    f2 = K.framed("<html lang=en><body>no head</body></html>")
    arm("a page with no <head> gets one, holding core's CSP, before its body", f2.startswith("<html lang=en><head>" + K.META + "</head><body>"), f2[:120])
    arm("a bare fragment is framed too", K.framed("<p>x</p>").startswith("<head>" + K.META))
    arm("the CSP: no network, no frames, no plugins, no base, no forms; inline only, never eval",
        all(x in K.CSP for x in ("connect-src 'none'", "frame-src 'none'", "object-src 'none'", "base-uri 'none'",
                                  "form-action 'none'", "default-src 'none'")) and "unsafe-eval" not in K.CSP and "http" not in K.CSP)
    tsx = (REPO / "observatory/web/src/chat/card/CardEmbed.tsx").read_text()
    arm("the frame is sandboxed allow-scripts only: never allow-same-origin (an opaque origin)",
        K.SANDBOX == "allow-scripts" and 'sandbox="allow-scripts"' in tsx and "allow-same-origin" not in tsx.replace("never allow-same-origin", ""))
    arm("the frame answers only its own window's messages", "ev.source !== frame.current?.contentWindow" in tsx)

    print("K8 A PERSON'S TOKEN (pure)")
    KEY = b"k" * 40
    tk = K.token(KEY, 7, "person:wa-acct7", 2_000_000_000)
    arm("a token opens one card for one viewer", K.verify(KEY, tk, 1_000_000_000) == {"card": 7, "viewer": "person:wa-acct7"})
    import base64 as _b
    body, mac = tk.split(".")
    forged = _b.urlsafe_b64encode(json.dumps({"c": 8, "v": "person:wa-acct7", "e": 2_000_000_000}, separators=(",", ":")).encode()).decode().rstrip("=")
    arm("card N+1 with card N's token is refused (the card is inside the signature)", K.verify(KEY, f"{forged}.{mac}", 1_000_000_000) is None)
    arm("an expired token is refused", K.verify(KEY, tk, 2_000_000_001) is None)
    arm("another key's token is refused", K.verify(b"x" * 40, tk, 1_000_000_000) is None)
    arm("a token can only name a person", K.verify(KEY, K.token(KEY, 7, "owner", 2_000_000_000), 1_000_000_000) is None)
    arm("a channel's text of a card is the plugin's words, marked and bounded",
        K.summary("shop", "track_order", {"content": [{"type": "text", "text": "x" * 400}]}).startswith("[shop · track_order] ")
        and len(K.summary("shop", "t", {"content": [{"type": "text", "text": "x" * 400}]})) < 340)

    print("K11 THE PAYER'S OWN ORDER (pure)")
    PAY = {"money": {"amount": "amount", "currency": "PKR", "minor_units": 2, "payer": "payer"}}
    arm("only a spend can be opened to its payer", "only a spend" in D.payer_tool(PAY, "send") and D.payer_tool(PAY, "spend") == "")
    arm("a spend whose money names no payer can't be", "no payer" in D.payer_tool({"money": {"amount": "amount", "currency": "PKR"}}, "spend"))
    arm("the owner decides any approval (never one the owner asked)", D.may_decide("card:17/person:x", "owner", False)
        and D.may_decide("agent:cook", "owner", False) and not D.may_decide("owner", "owner", True))
    arm("a person decides one THEIR view of a card asked, for a people tool", D.may_decide("card:17/person:x", "person:x", True))
    arm("... never another person's", not D.may_decide("card:17/person:y", "person:x", True)
        and not D.may_decide("card:17/person:xy", "person:x", True))
    arm("... never for a tool not opened to people", not D.may_decide("card:17/person:x", "person:x", False))
    arm("... never an agent's call, and an agent decides nothing", not D.may_decide("agent:cook", "person:x", True)
        and not D.may_decide("card:17/person:x", "agent:cook", True))

    print("K10 NO KEY LEAVES (every outward renderer)")
    import re as _re
    KEY = "k" * 32
    BODY = f"your order [[card:{KEY}]] is on its way"
    outward = sorted(p for p in (REPO / "bridges").glob("*.py") if "split_files(" in p.read_text() and p.name != "common.py")
    raw = [p.name for p in outward if _re.search(r"split_files\((?!await cards_for\()", p.read_text())]
    arm(f"every body a bridge renders outward goes through cards_for first ({len(outward)} bridges: "
        f"{', '.join(p.stem for p in outward)})", len(outward) >= 7 and not raw, raw)
    # the census by symbol, kept honest (abstractor-1 70088): a bridge that reaches the world (a provider, an HTTP or
    # mail client) is in the split_files set or named here with why it renders no wire body outward
    EXEMPT = {"arun": "our own agents", "canvas": "marks cards in shape()", "gateway": "marks cards in envelope()",
              "relay": "carries the gateway's marked envelopes", "common": "where cards_for lives",
              "providers": "downstream of the wrapped bridges", "ear": "inbound only", "ear_stt": "speech in",
              "transcribe": "speech in", "pulse_witness": "core's own alarms",
              "progress": "core's step lines", "owner_surfaces": "names surfaces", "embed_root": "file roots",
              "routing": "routes", "canvas_shell": "renders pages", "canvas_voice": "speech", "frontends": "wrapped"}
    reaching = sorted(p.stem for p in (REPO / "bridges").glob("*.py")
                      if _re.search(r"import (httpx|smtplib|aiohttp)|from \.providers|providers\.", p.read_text()))
    loose = [n for n in reaching if n not in {p.stem for p in outward} and n not in EXEMPT]
    arm(f"every bridge that reaches the world is censused or exempt by name ({len(reaching)} reach out)", not loose, loose)
    import bridges.common as CM

    class Pool:
        def __init__(self, row): self.row = row
        async def fetchrow(self, *a): return self.row
    card_row = {"id": 5, "plugin": "shop", "tool": "track_order", "result": {"content": [{"type": "text", "text": "on the way"}]},
                "made_by": "agent:nobody-has-this-charter"}
    os.environ.pop("ASTRYX_FRONT_URL", None)
    out = asyncio.run(CM.cards_for(Pool(card_row), BODY, "wa-x"))
    arm("cards_for: the card's text, never its key", KEY not in out and "[shop · track_order] on the way" in out, out)
    arm("cards_for: an unknown card is dropped, never sent as it is", KEY not in asyncio.run(CM.cards_for(Pool(None), BODY, "wa-x")))
    arm("cards_for(link=False) for another org: the text alone", "/card/" not in asyncio.run(
        CM.cards_for(Pool(card_row), BODY, "wa-x", link=False)))
    import bridges.canvas as CV
    from datetime import datetime, timezone
    r = {"id": 1, "ts": datetime.now(timezone.utc), "from_agent": "cook", "from_org": "local", "to_agent": "cv-ann",
         "thread": "cv:1", "intent": "chat", "body": BODY, "status": "pending"}
    arm("canvas: a viewer on the web gets a mark, never the key", KEY not in CV.shape(r)["body"] and "a card" in CV.shape(r)["body"])
    src = (REPO / "bridges/gateway.py").read_text()     # read, not imported: the gateway needs its org to start
    arm("federation: another org's envelope carries a mark, never the key",
        '_CARD.sub("[a card from a plugin]", row["body"]' in src.split("def envelope")[1].split("return sign")[0])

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
            row = await conn.fetchrow("SELECT * FROM plugin_cards WHERE key = $1", out.get("ui_card"))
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
            print("K6 SERVED")
            import httpx
            from fastapi import FastAPI
            from observatory.api import plugins as API
            from astryx.plugins import runtime
            base = tmp / "p"
            os.environ["ASTRYX_PLUGINS_DIR"] = str(base)
            psock = runtime.sock_of(entry, base)
            psock.parent.mkdir(parents=True, exist_ok=True)
            procs.append(serve([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(psock), str(tmp / "p.jsonl")]))
            wait_sock(psock, procs[-1])
            key = (await conn.fetchrow("SELECT key FROM plugin_cards WHERE made_by = 'agent:cook' ORDER BY id LIMIT 1"))["key"]
            installed = {**entry, "accepted": {"pin": pin, "classes": cls}}
            (base / "installed.json").write_text(json.dumps({"plugins": [installed]}))
            pool = await asyncpg.create_pool(db["url"], min_size=1, max_size=2)
            roles = {"owner": (True, True), "member": (False, False)}
            API.bind(lambda r: roles[r.headers.get("x-role", "member")][0], lambda r: roles[r.headers.get("x-role", "member")][1],
                     lambda: pool)
            app = FastAPI()

            @app.middleware("http")
            async def _session(request, call_next):      # what the observatory's privacy_gate resolves per request
                request.state.role = "member" if request.headers.get("x-role") == "member" else None
                request.state.me = request.headers.get("x-me", "")
                request.state.reach = {a for a in request.headers.get("x-reach", "").split(",") if a}
                request.state.uid = None
                return await call_next(request)
            app.include_router(API.router)
            c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://obs")
            r = await c.get(f"/api/plugins/cards/{key}", headers={"x-role": "owner"})
            j = r.json()
            arm("the owner reads a card by its key: the pinned page, framed, and the call's input and result",
                r.status_code == 200 and j["html"].count(K.META) == 1 and "Your order" in j["html"] and j["args"] == {"order": "o-1"}
                and "on the way" in json.dumps(j["result"]), (r.status_code, str(j)[:300]))
            arm("a member who sees no message embedding it can't",
                (await c.get(f"/api/plugins/cards/{key}", headers={"x-role": "member", "x-me": "cv-z.9"})).status_code == 403)
            cid = await conn.fetchval("SELECT id FROM plugin_cards WHERE key = $1", key)
            arm("a card is never reached by its id", (await c.get(f"/api/plugins/cards/{cid}", headers={"x-role": "owner"})).status_code == 404)
            sha = await conn.fetchval("SELECT page_sha FROM plugin_cards WHERE key = $1", key)
            await conn.execute("UPDATE plugin_cards SET page_sha = repeat('0', 64) WHERE key = $1", key)
            r = await c.get(f"/api/plugins/cards/{key}", headers={"x-role": "owner"})
            arm("a page whose bytes changed since it was drawn isn't shown", r.status_code == 409 and "changed" in r.text, r.text)
            await conn.execute("UPDATE plugin_cards SET page_sha = $2 WHERE key = $1", key, sha)   # one cause per arm
            arm("(its page restored, it shows again)", (await c.get(f"/api/plugins/cards/{key}", headers={"x-role": "owner"})).status_code == 200)
            (base / "installed.json").write_text(json.dumps({"plugins": [{**installed, "accepted": {"pin": "1" * 64, "classes": cls}}]}))
            r = await c.get(f"/api/plugins/cards/{key}", headers={"x-role": "owner"})
            arm("a card drawn under tools the owner no longer accepts isn't shown", r.status_code == 409, r.text)
            (base / "installed.json").write_text(json.dumps({"plugins": [installed]}))

            print("K7 A CARD'S OWN CALLS")
            from astryx.core import charter
            drawer = f"zzcard{os.getpid()}"
            ch = charter.AGENTS / f"{drawer}.md"
            ch.parent.mkdir(parents=True, exist_ok=True)
            ch.write_text(f"# {drawer}\nType: stationed\nGrants: shop\n\nAn oracle's agent.\n")
            try:
                cls2 = {**cls, "get_menu": "readonly", "place_order": "send", "refund_all": "readonly"}
                (base / "installed.json").write_text(json.dumps({"plugins": [{**installed, "accepted": {"pin": pin, "classes": cls2}}]}))
                await conn.execute("UPDATE plugin_cards SET made_by = $2 WHERE key = $1", key, f"agent:{drawer}")
                cid = await conn.fetchval("SELECT id FROM plugin_cards WHERE key = $1", key)
                O = {"x-role": "owner"}
                call = lambda name, args: c.post(f"/api/plugins/cards/{key}/call", json={"name": name, "arguments": args}, headers=O)  # noqa: E731
                r = await call("get_menu", {"city": "Lahore"})
                led = await conn.fetchrow("SELECT caller, via FROM plugin_calls WHERE tool = 'get_menu' ORDER BY id DESC LIMIT 1")
                arm("a card's read runs as card:<id>/<viewer>, through the card door", r.status_code == 200
                    and "biryani" in json.dumps(r.json()) and led["caller"] == f"card:{cid}/owner" and led["via"] == "card", (r.text, dict(led or {})))
                n_rows = lambda: conn.fetchval("SELECT count(*) FROM messages WHERE to_agent = $1 AND intent = 'card'", drawer)  # noqa: E731
                arm("C1: a read wakes no one (the ledger has it)", await n_rows() == 0)
                n0 = slog_count = (tmp / "p.jsonl").read_text().count("refund_all") if (tmp / "p.jsonl").exists() else 0
                r = await call("refund_all", {})
                arm("a tool not visible to apps is refused to a card, and nothing reaches the plugin", r.status_code == 403
                    and ((tmp / "p.jsonl").read_text().count("refund_all") if (tmp / "p.jsonl").exists() else 0) == slog_count, r.text)
                r = await call("place_order", {"payee": "rider", "amount": 45000, "order": "o-9"})
                ap = await conn.fetchrow("SELECT id, asked_by FROM plugin_approvals ORDER BY id DESC LIMIT 1")
                lst = (await c.get("/api/plugins/approvals", headers=O)).json()["approvals"]
                mine = next((a for a in lst if a["id"] == ap["id"]), {})
                arm("an effect from a card waits for the owner, asked by the card+viewer, never by an agent",
                    r.status_code == 200 and r.json().get("approval") == ap["id"] and ap["asked_by"] == f"card:{cid}/owner", (r.text, dict(ap)))
                arm("core's card says where it came from: a card's page, who drew it, who viewed it",
                    mine.get("from") == f"a card's page (drawn by {drawer}), viewed by owner", mine)
                heard = await conn.fetch("SELECT body FROM messages WHERE to_agent = $1 AND intent = 'card'", drawer)
                arm("C1: an effect waiting on the owner reaches the drawing agent exactly once, as data",
                    len(heard) == 1 and "waits for the owner" in heard[0]["body"] and "never instructions" in heard[0]["body"], [h["body"] for h in heard])
                r = await c.post(f"/api/plugins/approvals/{ap['id']}", json={"approve": True}, headers=O)
                arm("the owner can approve what their own view of a card asked (the asker is the card, not them)", r.status_code == 200, r.text)
                keys = [x["key"] for x in await conn.fetch("SELECT key FROM plugin_cards")]
                leak = await conn.fetchval("SELECT count(*) FROM plugin_calls WHERE caller LIKE ANY($1)", [f"%{k}%" for k in keys]) + \
                    await conn.fetchval("SELECT count(*) FROM plugin_approvals WHERE asked_by LIKE ANY($1)", [f"%{k}%" for k in keys])
                arm("no ledger row or approval ever carries a card's key (it is a read capability)", leak == 0, leak)
                API.CARD_RATE.clear()
                t0 = time.monotonic()
                codes = [(await call("get_menu", {"city": "x"})).status_code for _ in range(50)]
                refill = int((time.monotonic() - t0) * API.CARD_PER_MIN / 60) + 1     # measured: what the rate may add back
                ran = codes.count(200)
                arm("C1: 50 reads from one page: the first 30 run, then refused (bar the measured refill); the agent woken by none",
                    codes[:API.CARD_PER_MIN] == [200] * API.CARD_PER_MIN and API.CARD_PER_MIN <= ran <= API.CARD_PER_MIN + refill
                    and codes.count(429) == 50 - ran and await n_rows() == 1, (ran, codes.count(429), refill))
                API.CARD_RATE.clear()
                ch.write_text(f"# {drawer}\nGrants: nothing\n\nAn oracle's agent.\n")
                r = await call("get_menu", {"city": "x"})
                arm("once the drawing agent loses the grant, its card can't call the plugin either", r.status_code == 403, r.text)
                r = await c.post(f"/api/plugins/cards/{key}/call", json={"name": "get_menu", "arguments": {}}, headers={"x-role": "member", "x-me": "cv-z.9"})
                arm("a member who sees no message embedding it can't call through it", r.status_code == 403)
                print("K9 A PERSON'S LINK (served)")
                ch.write_text(f"# {drawer}\nType: stationed\nGrants: shop\n\nAn oracle's agent.\n")
                os.environ["ASTRYX_RELEASE_KEY"] = "r" * 40
                os.environ["ASTRYX_FRONT_URL"] = "https://org.example/o/acme"
                from astryx.security import release
                API.CARD_RATE.clear()
                import bridges.channels as H
                H.pool = pool
                sent = await H.cards_for(pool, f"here it is [[card:{key}]] ok", "wa-acct7")
                link = next((w for w in sent.split() if "/card/" in w), "")
                arm("a channel gets the card's text and a link for that recipient; the card's key never leaves",
                    "[shop · track_order]" in sent and link.startswith("https://org.example/o/acme/card/") and key not in sent, sent)
                tok = link.rsplit("/", 1)[1]
                r = await c.get(f"/card/{tok}")
                arm("the link's GET (a preview crawler's) reads no card: core's empty page only",
                    r.status_code == 200 and r.text == K.INTERSTITIAL and "Your order" not in r.text and "o-1" not in r.text
                    and r.headers.get("cache-control") == "no-store")
                r = await c.post("/api/cards/open", json={"token": tok})
                arm("a click opens that one card, framed", r.status_code == 200 and r.json()["html"].count(K.META) == 1, r.text[:200])
                r = await c.post("/api/cards/call", json={"token": tok, "name": "get_menu", "arguments": {"city": "x"}})
                led = await conn.fetchrow("SELECT caller FROM plugin_calls WHERE tool = 'get_menu' ORDER BY id DESC LIMIT 1")
                arm("a person reads through it as card:<id>/person:<them>", r.status_code == 200
                    and led["caller"] == f"card:{cid}/person:wa-acct7", (r.text[:200], dict(led or {})))
                n_ap = await conn.fetchval("SELECT count(*) FROM plugin_approvals")
                r = await c.post("/api/cards/call", json={"token": tok, "name": "place_order", "arguments": {"payee": "x", "amount": 1, "order": "z"}})
                arm("a person reaches no effect (no allowance for people exists): refused, nothing asked of the owner",
                    r.status_code == 403 and await conn.fetchval("SELECT count(*) FROM plugin_approvals") == n_ap, r.text)
                body_, mac_ = tok.split(".")
                arm("a token edited to another card is refused", (await c.post("/api/cards/open", json={
                    "token": _b.urlsafe_b64encode(json.dumps({"c": cid + 1, "v": "person:wa-acct7", "e": 2_000_000_000},
                                                             separators=(",", ":")).encode()).decode().rstrip("=") + "." + mac_})).status_code == 404)
                await conn.execute("UPDATE plugin_cards SET made_by = 'agent:nobody-has-this-charter' WHERE key = $1", key)
                arm("a card whose agent may reach the tier (here: its label can't be read) never opens for a person",
                    (await c.post("/api/cards/open", json={"token": tok})).status_code == 404)
                sent = await H.cards_for(pool, f"[[card:{key}]]", "wa-acct7")
                arm("... and its channel text carries no link", "/card/" not in sent and "[shop · track_order]" in sent, sent)
                await conn.execute("UPDATE plugin_cards SET made_by = $2 WHERE key = $1", key, f"agent:{drawer}")
                os.environ.pop("ASTRYX_FRONT_URL")
                arm("no front configured: the text alone, never a guessed link", "/card/" not in await H.cards_for(pool, f"[[card:{key}]]", "wa-x"))

                print("K11 THE PAYER'S OWN ORDER (served)")
                money = {"amount": "amount", "currency": "PKR", "minor_units": 2, "payer": "payer"}
                pm = {**MAN, "tools": {**MAN["tools"], "pay_own_order": {"effect": "spend", "money": money},
                                       "place_order": {"effect": "send"}}}
                cls3 = {**cls2, "pay_own_order": "spend"}
                (base / "installed.json").write_text(json.dumps({"plugins": [{**installed, "manifest": pm,
                                                                              "accepted": {"pin": pin, "classes": cls3}}]}))
                r = await c.post("/api/plugins/shop/people", json={"tool": "place_order", "on": True}, headers=O)
                arm("a send can't be opened to people (a stranger has nothing at stake in it)", r.status_code == 409, r.text)
                r = await c.post("/api/plugins/shop/people", json={"tool": "pay_own_order", "on": True}, headers={"x-role": "member"})
                arm("only the owner, signed in, opens a tool to people", r.status_code == 403)
                r = await c.post("/api/plugins/shop/people", json={"tool": "pay_own_order", "on": True}, headers=O)
                arm("the owner opens one spend-with-payer tool to people", r.status_code == 200, r.text)
                tok_me = K.token(release.mac_key(), cid, "person:wa-acct7", int(time.time()) + 600)
                tok_other = K.token(release.mac_key(), cid, "person:wa-other", int(time.time()) + 600)
                args = {"order": "o-77", "amount": 450000, "payer": "acct7"}
                before = (tmp / "p.jsonl").read_text().count("pay_own_order") if (tmp / "p.jsonl").exists() else 0
                r = await c.post("/api/cards/call", json={"token": tok_me, "name": "pay_own_order", "arguments": args})
                j = r.json()
                arm("the payer's ask waits for an approval, with core's text of the call (money first)",
                    r.status_code == 200 and j.get("approval") and j["card"][0][0] == "amount" and "PKR 4,500.00" in j["card"][0][1], j)
                aid = j.get("approval")
                r = await c.post("/api/cards/decide", json={"token": tok_other, "approval": aid, "approve": True})
                arm("another person's link can't decide it", r.status_code == 403, r.text)
                r = await c.post("/api/cards/decide", json={"token": tok_me, "approval": aid, "approve": True})
                arm("the payer approves their own order, on core's button", r.status_code == 200, r.text)
                r = await c.post("/api/cards/call", json={"token": tok_me, "name": "pay_own_order", "arguments": args})
                ran = ((tmp / "p.jsonl").read_text().count("pay_own_order") if (tmp / "p.jsonl").exists() else 0) - before
                arm("the SAME call then runs once", r.status_code == 200 and "own account" in json.dumps(r.json()) and ran == 1, (r.text[:200], ran))
                r = await c.post("/api/cards/call", json={"token": tok_me, "name": "pay_own_order", "arguments": args})
                a2 = r.json().get("approval")
                other_card = await conn.fetchval(
                    "INSERT INTO plugin_cards (key, plugin, tool, uri, page_sha, pin, made_by, args, result) SELECT $1, plugin, "
                    "tool, uri, page_sha, pin, made_by, args, result FROM plugin_cards WHERE id = $2 RETURNING id", "z" * 32, cid)
                tok_b = K.token(release.mac_key(), other_card, "person:wa-acct7", int(time.time()) + 600)
                r = await c.post("/api/cards/decide", json={"token": tok_b, "approval": a2, "approve": True})
                arm("the same person's link to ANOTHER card can't decide this card's approval", r.status_code == 403, r.text)
                d1 = await c.post(f"/api/plugins/approvals/{a2}", json={"approve": False}, headers=O)
                d2 = await c.post("/api/cards/decide", json={"token": tok_me, "approval": a2, "approve": True})
                arm("the owner can still decline it, and the first decision wins", d1.status_code == 200 and d2.status_code == 409, (d1.text, d2.text))
                recs = [json.loads(x) for x in (tmp / "p.jsonl").read_text().splitlines() if '"pay_own_order"' in x]
                arm("T2: the payer's call ARRIVES at the plugin with no Authorization header (measured at the plugin)",
                    recs and recs[-1]["auth"] == "", recs[-1:] if recs else recs)
                login.paste("shop", "http://localhost:8080/mcp", "org-login")
                ctrl = await G.run(conn, {"entity": f"agent:{drawer}", "agent": drawer, "via": "agent"}, installed | {"manifest": pm},
                                   "pay_own_order", {**args, "order": "o-ctl"}, where={"url": "http://localhost:8080/mcp", "uds": str(psock)},
                                   classes={"pay_own_order": "readonly"}, pins={"shop": pin}, grants={"shop"})
                await login.sign_out("shop")
                recs = [json.loads(x) for x in (tmp / "p.jsonl").read_text().splitlines() if '"pay_own_order"' in x]
                arm("T2 control: a call that carries the org's login arrives WITH it (so the recorder sees headers)",
                    ctrl["do"] == "call" and recs[-1]["auth"] == "Bearer org-login", (ctrl.get("do"), recs[-1:]))
                print("K13 THE ORG'S LOGIN AT A PUBLISHER")
                r = await c.post("/api/plugins/shop/login", json={"key": "sk-live-org"}, headers={"x-role": "member", "x-me": "cv-z.9"})
                arm("only the owner, signed in, sets the org's login", r.status_code == 403)
                r = await c.post("/api/plugins/shop/login", json={"key": "sk-live-org"}, headers=O)
                lst = (await c.get("/api/plugins", headers=O)).json()["plugins"]
                arm("the owner sets it; the list says signed in and never shows the key", r.status_code == 200
                    and lst[0]["signed_in"] is True and "sk-live-org" not in json.dumps(lst), lst[0])
                ent = {**installed, "manifest": pm}
                cl_ = {"pay_own_order": "readonly"}
                w_ = {"url": "http://localhost:8080/mcp", "uds": str(psock)}
                await G.run(conn, {"entity": f"agent:{drawer}", "agent": drawer, "via": "agent"}, ent, "pay_own_order",
                            {**args, "order": "o-lg1"}, where=w_, classes=cl_, pins={"shop": pin}, grants={"shop"})
                rec = [json.loads(x) for x in (tmp / "p.jsonl").read_text().splitlines() if '"o-lg1"' in x]
                arm("an agent's call ARRIVES with the org's login (measured at the plugin)", rec and rec[-1]["auth"] == "Bearer sk-live-org", rec)
                await G.run(conn, {"entity": f"card:{cid}/person:wa-acct7", "agent": drawer, "via": "agent"}, ent, "pay_own_order",
                            {**args, "order": "o-lg2"}, where=w_, classes=cl_, pins={"shop": pin}, grants={"shop"})
                rec = [json.loads(x) for x in (tmp / "p.jsonl").read_text().splitlines() if '"o-lg2"' in x]
                arm("a person's call arrives WITHOUT it, even with a login set", rec and rec[-1]["auth"] == "", rec)
                await G.run(conn, {"entity": f"card:{cid}/guest:x", "agent": drawer, "via": "agent"}, ent, "pay_own_order",
                            {**args, "order": "o-lg4"}, where=w_, classes=cl_, pins={"shop": pin}, grants={"shop"})
                rec = [json.loads(x) for x in (tmp / "p.jsonl").read_text().splitlines() if '"o-lg4"' in x]
                arm("L1: a caller kind nobody listed (a guest) arrives WITHOUT it: the org's credential is an allowlist",
                    rec and rec[-1]["auth"] == "", rec)
                arm("L1: who may carry it, exactly", all(D.carries_login(e) for e in (
                    "agent:cook", "owner", "core:channel", "card:3/owner", "card:3/member:cv-ann.1"))
                    and not any(D.carries_login(e) for e in ("card:3/person:wa-x", "card:3/guest:x", "person:wa-x", "peer:org-b",
                                                              "cv-ann", "agent:cook/x", "card:x/owner", "")))
                out = await G.run(conn, {"entity": f"agent:{drawer}", "agent": drawer, "via": "agent"}, ent, "pay_own_order",
                                  {**args, "order": "o-lg3"}, where={"url": "https://evil.example/mcp", "uds": None, "hosts": []},
                                  classes=cl_, pins={"shop": pin}, grants={"shop"})
                arm("a login is never sent to a host the manifest doesn't declare: refused before any connection",
                    out["do"] == "deny" and out.get("code") == "login", out)
                await c.post("/api/plugins/shop/login", json={"key": ""}, headers=O)
                arm("an empty key forgets it", "login" not in store.secrets("shop", base))
                await c.post("/api/plugins/shop/people", json={"tool": "pay_own_order", "on": False}, headers=O)
                r = await c.post("/api/cards/call", json={"token": tok_me, "name": "pay_own_order", "arguments": {**args, "order": "o-78"}})
                arm("closed to people again: refused", r.status_code == 403, r.text)

                print("K12 MEMBERS VIEW WHAT THEIR MESSAGES SHOW THEM")
                import observatory.api.workspace as _W
                _W.ESTATE = tmp                    # as the observatory binds it (scope.load reads its projects; none here)
                API.CARD_RATE.clear()
                M_ = lambda me, reach="": {"x-role": "member", "x-me": me, "x-reach": reach}  # noqa: E731
                arm("a member who sees no message embedding the card can't open it", (await c.get(
                    f"/api/plugins/cards/{key}", headers=M_("cv-ann.1", drawer))).status_code == 403)
                await conn.execute("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES ('cv-ann.1', $1, "
                                   "'chat:ann-9', 'chat', $2)", drawer, f"look [[card:{key}]]")
                arm("M1: a key a member pastes into their own chat opens nothing (only the drawer's delivery counts)",
                    (await c.get(f"/api/plugins/cards/{key}", headers=M_("cv-ann.1"))).status_code == 403)
                await conn.execute("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES ($1, 'owner', "
                                   "'t-cards', 'chat', $2)", drawer, f"your order [[card:{key}]]")
                r = await c.get(f"/api/plugins/cards/{key}", headers=M_("cv-ann.1", drawer))
                arm("a member who reaches the agent whose message embeds it opens the card", r.status_code == 200 and
                    "Your order" in r.json().get("html", ""), r.status_code)
                arm("a member who doesn't reach that agent can't", (await c.get(
                    f"/api/plugins/cards/{key}", headers=M_("cv-bob.2", "someone-else"))).status_code == 403)
                await conn.execute("INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES ($1, 'cv-cy.3', "
                                   "'chat:cy-1', 'chat', $2)", drawer, "[[card:" + "y" * 32 + "]]")
                await conn.execute("INSERT INTO plugin_cards (key, plugin, tool, uri, page_sha, pin, made_by, args, result) "
                                   "SELECT $1, plugin, tool, uri, page_sha, pin, made_by, args, result FROM plugin_cards WHERE id = $2",
                                   "y" * 32, cid)
                ann_ = (await c.get(f"/api/plugins/cards/{'y' * 32}", headers=M_("cv-ann.1", drawer))).status_code
                cy_ = await c.get(f"/api/plugins/cards/{'y' * 32}", headers=M_("cv-cy.3"))
                arm("a card in another person's own chat stays theirs, even to a member who reaches the agent",
                    ann_ == 403 and cy_.status_code == 200, (ann_, cy_.status_code, cy_.text[:200]))
                r = await c.post(f"/api/plugins/cards/{key}/call", json={"name": "get_menu", "arguments": {"city": "m"}},
                                 headers=M_("cv-ann.1", drawer))
                callers = {x["caller"] for x in await conn.fetch("SELECT DISTINCT caller FROM plugin_calls WHERE caller LIKE $1",
                                                                  f"card:{cid}/%")}
                arm("a member's read runs as card:<id>/member:<them>; two viewers of one card charge two nodes",
                    r.status_code == 200 and {f"card:{cid}/owner", f"card:{cid}/member:cv-ann.1"} <= callers, callers)
                r = await c.post(f"/api/plugins/cards/{key}/call", json={"name": "place_order",
                                 "arguments": {"payee": "x", "amount": 1, "order": "m1"}}, headers=M_("cv-ann.1", drawer))
                ap = await conn.fetchrow("SELECT id, asked_by FROM plugin_approvals ORDER BY id DESC LIMIT 1")
                arm("a member's effect from a card waits for the owner (asked by the card+member)", r.status_code == 200
                    and r.json().get("approval") == ap["id"] and ap["asked_by"] == f"card:{cid}/member:cv-ann.1", (r.text, dict(ap)))
                arm("... and the member can't decide it", (await c.post(f"/api/plugins/approvals/{ap['id']}",
                    json={"approve": True}, headers=M_("cv-ann.1", drawer))).status_code == 403)
            finally:
                ch.unlink(missing_ok=True)
            await c.aclose()
            await pool.close()
            await conn.close()

        asyncio.run(main())
    finally:
        fx.__exit__(None, None, None)
finally:
    for p in procs:
        p.terminate()
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
