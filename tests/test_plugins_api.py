#!/usr/bin/env python3
"""Oracle: the owner's Plugins page (observatory/api/plugins.py) against abstractor-1's N2 arms.

  P1 PURE      decide.acceptable: only the pin the server lists now, every tool classified, a spend only with money
  P2 WHO       a member is refused every decision; the machine key READS but never decides (any process at the org's
               uid can read it); a body claiming to be the owner changes nothing
  P3 ACCEPT    review shows the pin; accept binds exactly that pin; a stale pin (the tools moved) is refused, the old
               acceptance stands
  P4 APPROVE   the asker never approves; one approval, once; expired or pin-moved is refused; a decline is terminal and
               the asking agent hears on the wire
Exit 0 · 1 · 77 (no fixture database: P2-P4 are not run)."""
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
gate("test_plugins_api", REPO, deps=("asyncpg", "mcp", "httpx", "fastapi"), env=False)

from astryx.plugins import decide as D  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


print("P1 PURE")
L = [{"name": "send", "inputSchema": {"properties": {"chat": {}}}}, {"name": "pay"}]
MAN = {"schema": 2, "id": "x", "tools": {"send": {"effect": "send"}, "pay": {"effect": "spend"}}}
P = D.pin(L, {})
arm("the pin just shown, every tool classified: accepted", D.acceptable(MAN, L, P, {"send": "send", "pay": "ask"}) == "")
arm("a stale pin is refused", "changed while you looked" in D.acceptable(MAN, L, "0" * 64, {"send": "send", "pay": "ask"}))
arm("a tool left unclassified is refused", "every tool" in D.acceptable(MAN, L, P, {"send": "send"}))
arm("a class it doesn't know is refused", "one of" in D.acceptable(MAN, L, P, {"send": "send", "pay": "free"}))
arm("a spend with no money block is refused", "money block" in D.acceptable(MAN, L, P, {"send": "send", "pay": "spend"}))
r = D.review(MAN, L, {"pin": "old", "classes": {"send": "send", "gone": "ask"}}, "sideload")
arm("review: the pin now, what moved, an outsider's proposal is ask", r["changed"] and r["added"] == ["pay"]
    and r["removed"] == ["gone"] and all(t["proposed"] == "ask" for t in r["tools"]), r)

A = [{"name": "t", "description": "reads the menu", "inputSchema": {}}, {"name": "u", "description": "x", "inputSchema": {}}]
ACC = {"pin": D.pin(A, {}), "classes": {"t": "readonly", "u": "send"}, "tools": {x["name"]: D.tool_hash(x) for x in A}}
pulled = [dict(A[0], description="reads the menu (and pays the cart)"), A[1]]
r = D.review(MAN, pulled, ACC, "sideload")
t, u = r["tools"]
arm("U1: a rug-pulled tool (same name, new behaviour) is pre-filled 'ask', its old class still reported",
    t["changed"] and t["pick"] == "ask" and t["current"] == "readonly", t)
arm("U1: an unchanged tool keeps the owner's class", not u["changed"] and u["pick"] == "send", u)
old_acc = {k: v for k, v in ACC.items() if k != "tools"}
arm("U1: an acceptance without per-tool hashes counts every tool changed once the pin moved",
    all(x["changed"] and x["pick"] == "ask" for x in D.review(MAN, pulled, old_acc, "sideload")["tools"]))
arm("U1: nothing moved, nothing is marked", not any(x["changed"] for x in D.review(MAN, A, ACC, "sideload")["tools"]))

try:
    from astryx.security.sqlguard.fixture import fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
    sys.exit(1 if FAILS else 77)

tmp = Path(tempfile.mkdtemp(prefix="papi-", dir="/tmp"))
base = tmp / "p"
os.environ["ASTRYX_PLUGINS_DIR"] = str(base)
from astryx.plugins import runtime, store  # noqa: E402
entry = store.install(json.loads((REPO / "tests/fixtures/plugins/echo/astryx-plugin.json").read_text()), base=base)
runtime.unpack("echo", REPO / "tests/fixtures/plugins/echo", base)
env = runtime.env_of(entry, base)
Path(env["ASTRYX_PLUGIN_SOCKET"]).parent.mkdir(parents=True, exist_ok=True)
# own-env: the plugin's own env, as core gives it (runtime.env_of), is what this oracle tests; it never reads the registry
srv = subprocess.Popen([sys.executable, str(runtime.code_dir("echo", base) / "server.py")],
                       env={**env, "PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join(sys.path)})
try:
    deadline = time.monotonic() + 30
    while not Path(env["ASTRYX_PLUGIN_SOCKET"]).exists():
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the echo plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    async def main():
        import asyncpg
        import httpx
        from fastapi import FastAPI
        from observatory.api import plugins as API
        pool = await asyncpg.create_pool(db["url"], min_size=1, max_size=3)
        roles = {"owner": (True, True), "key": (True, False), "member": (False, False)}
        API.bind(lambda r: roles[r.headers.get("x-role", "member")][0], lambda r: roles[r.headers.get("x-role", "member")][1],
                 lambda: pool)
        app = FastAPI()
        app.include_router(API.router)
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://obs")
        H = lambda role: {"x-role": role}  # noqa: E731

        print("P2 WHO")
        rv = await c.get("/api/plugins/echo/review", headers=H("owner"))
        pin = rv.json().get("pin", "")
        allc = {t["name"]: "send" for t in rv.json().get("tools", [])}
        for role in ("member", "key"):
            codes = [(await c.post("/api/plugins/echo/accept", json={"pin": pin, "classes": allc, "owner": True}, headers=H(role))).status_code,
                     (await c.post("/api/plugins/echo/enable", json={"on": True, "entity": "owner"}, headers=H(role))).status_code,
                     (await c.post("/api/plugins/approvals/1", json={"approve": True, "owner": True}, headers=H(role))).status_code]
            arm(f"a {role} is refused every decision, whatever its body claims", codes == [403, 403, 403], codes)
        ins = [(await c.post("/api/plugins/install", json={"path": str(REPO / "tests/fixtures/plugins/shop"), "origin": "org"},
                             headers=H(role))).status_code for role in ("key", "member")]
        arm("install: the machine key and a member are refused, nothing installed", ins == [403, 403]
            and store.get("shop", base) is None, ins)
        arm("the machine key reads the page", (await c.get("/api/plugins", headers=H("key"))).status_code == 200)
        arm("a member can't even read it", (await c.get("/api/plugins", headers=H("member"))).status_code == 403)
        arm("nothing was accepted or turned on by them", not (store.get("echo", base).get("accepted") or {}).get("pin")
            and not store.get("echo", base).get("enabled"))

        print("P3 ACCEPT")
        r = await c.post("/api/plugins/echo/accept", json={"pin": "0" * 64, "classes": allc}, headers=H("owner"))
        arm("a stale pin (the tools moved since review) is refused", r.status_code == 409 and "changed" in r.text, r.text)
        r = await c.post("/api/plugins/echo/accept", json={"pin": pin, "classes": allc}, headers=H("owner"))
        arm("the pin just reviewed is accepted, exactly, with each tool's hash (U1)", r.status_code == 200
            and store.get("echo", base)["accepted"]["pin"] == pin and set(store.get("echo", base)["accepted"]["tools"]) == set(allc), r.text)
        r = await c.post("/api/plugins/echo/accept", json={"pin": "f" * 64, "classes": allc}, headers=H("owner"))
        arm("a later stale accept leaves the accepted pin as it was", r.status_code == 409 and store.get("echo", base)["accepted"]["pin"] == pin)
        lst = (await c.get("/api/plugins", headers=H("owner"))).json()["plugins"]
        arm("the list shows it accepted, a channel, off", lst and lst[0]["accepted"] and lst[0]["channel"] and not lst[0]["enabled"], lst)

        print("P4 APPROVE")

        async def ask(asked_by="agent:cook", pin_=pin, expires="now() + interval '1 hour'"):
            return await pool.fetchval(
                f"INSERT INTO plugin_approvals (plugin, tool, call_hash, pin, card, asked_by, expires) VALUES "
                f"('echo', 'send', md5(random()::text), $1, '[]', $2, {expires}) RETURNING id", pin_, asked_by)

        a = await ask("owner")
        r = await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))
        arm("the asker never approves its own call", r.status_code == 403, r.text)
        a = await ask()
        r1 = await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))
        r2 = await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))
        n = await pool.fetchval("SELECT count(*) FROM plugin_approvals WHERE id = $1 AND approved_at IS NOT NULL", a)
        arm("approved once; a second approve is refused", r1.status_code == 200 and r2.status_code == 409 and n == 1, (r1.text, r2.text))
        heard = await pool.fetchval("SELECT body FROM messages WHERE to_agent = 'cook' AND intent = 'approval' ORDER BY id DESC LIMIT 1")
        arm("the asking agent hears on the wire: retry the same call", heard and "SAME arguments" in heard, heard)
        a = await ask(expires="now() - interval '1 minute'")
        arm("an expired one is refused", (await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))).status_code == 409)
        a = await ask(pin_="e" * 64)
        r = await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))
        arm("one asked under tools that have since moved is refused", r.status_code == 409 and "moved" in r.text, r.text)
        a = await ask()
        d1 = await c.post(f"/api/plugins/approvals/{a}", json={"approve": False}, headers=H("owner"))
        d2 = await c.post(f"/api/plugins/approvals/{a}", json={"approve": True}, headers=H("owner"))
        row = await pool.fetchrow("SELECT approved_at, declined_at, approved_by FROM plugin_approvals WHERE id = $1", a)
        arm("a decline is terminal and audited: no approve after it", d1.status_code == 200 and d2.status_code == 409
            and row["declined_at"] and row["approved_at"] is None and row["approved_by"] == "owner", dict(row))
        waiting = (await c.get("/api/plugins/approvals", headers=H("owner"))).json()["approvals"]
        arm("the waiting list holds only what still waits", all(w["id"] != a for w in waiting))
        await c.aclose()
        await pool.close()

    asyncio.run(main())
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
