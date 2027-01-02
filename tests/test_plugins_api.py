#!/usr/bin/env python3
"""Oracle: the owner's Plugins page (observatory/api/plugins.py) against abstractor-1's N2 arms.

  P1 PURE      decide.acceptable: only the pin the server lists now, every tool classified, a spend only with money
  P2 WHO       a member is refused every decision; the machine key READS but never decides (any process at the org's
               uid can read it); a body claiming to be the owner changes nothing
  P3 ACCEPT    review shows the pin; accept binds exactly that pin; a stale pin (the tools moved) is refused, the old
               acceptance stands
  P4 APPROVE   the asker never approves; one approval, once; expired or pin-moved is refused; a decline is terminal and
               the asking agent hears on the wire
  P5 SIGN IN   a `login: qr` plugin says where its sign-in stands: the signed owner only, only while it is on; the code
               is drawn so a phone reads it and is stored nowhere; a plugin that is down never reads as unlinked; no
               agent can call it
  P6 PUBLISHER a `login: oauth` plugin: only the signed owner begins or finishes; they are sent back to this org's own page
               (the registry's name for it, no header's), at the declared front or, with none declared, this machine; a
               refusal is said in its words; signing out is the owner's; no answer carries a token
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


def scans(uri: str):
    """What a phone reads in a drawn code; None when this host can't rasterise or read one."""
    import shutil
    from urllib.parse import unquote
    if not (shutil.which("rsvg-convert") and shutil.which("zbarimg")):
        return None
    png = subprocess.run(["rsvg-convert", "-w", "600"], input=unquote(uri.split(",", 1)[1]).encode(), capture_output=True).stdout
    return subprocess.run(["zbarimg", "-q", "--raw", "-"], input=png, capture_output=True).stdout.decode().strip()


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
        whole = store.get("echo", base)
        man_ = json.loads(json.dumps(whole["manifest"]))
        man_["channel"]["capabilities"].remove("contacts")
        store.put({**whole, "manifest": man_}, base)
        both = [await c.get("/api/plugins/echo/review", headers=H("owner")),
                await c.post("/api/plugins/echo/accept", json={"pin": pin, "classes": allc}, headers=H("owner"))]
        store.put(whole, base)
        arm("a version whose server answers what its manifest doesn't declare can't be reviewed or accepted, and says why",
            [r.status_code for r in both] == [409, 409] and all("contacts" in r.json()["error"] for r in both)
            and not (store.get("echo", base).get("accepted") or {}).get("pin"), [r.text for r in both])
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
        print("P5 SIGN IN")
        store.install({"schema": 2, "id": "phone", "name": "Phone", "version": "1.0.0", "publisher": "t", "description": "x",
                       "mcp": {"container": {"image": "x/phone"}}, "source": {"path": "."}, "login": {"kind": "qr"},
                       "tools": {"hello": {"readonly": True}}}, base=base)
        psock, pdata = runtime.sock_of(store.get("phone", base), base), tmp / "phone"
        pdata.mkdir()
        psock.parent.mkdir(parents=True, exist_ok=True)
        answer = lambda **a: (pdata / "answer.json").write_text(json.dumps(a))  # noqa: E731
        ask = lambda role="owner", pid="phone", start=False: c.post(f"/api/plugins/{pid}/sign-in", json={"start": start}, headers=H(role))  # noqa: E731
        phone = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/phone/server.py"), str(psock), str(pdata)])
        try:
            answer(state="unlinked", code=None, account=None)
            where, end = API.G.transport(store.get("phone", base), psock), time.monotonic() + 30
            while (await API.G.sign_in(where, False))["state"] == "unreachable" and time.monotonic() < end and phone.poll() is None:
                await asyncio.sleep(0.1)                # it answers, not only that its socket is there
            off = await ask(start=True)
            codes = [(await ask(role)).status_code for role in ("key", "member")]
            arm("the machine key and a member are refused, and the owner while it is off; the plugin never heard", codes == [403, 403]
                and off.status_code == 409 and not (pdata / "started").exists(), (codes, off.text))
            arm("a plugin with another sign-in has none of this", (await ask(pid="echo")).status_code == 400)
            dlog, fake = tmp / "docker.log", tmp / "docker"
            fake.write_text(f"#!/bin/sh\necho \"$@\" >> {dlog}\n")
            fake.chmod(0o755)
            os.environ["ASTRYX_DOCKER"] = str(fake)
            networks = lambda: [x.split("--network ")[1].split()[0] for x in dlog.read_text().splitlines() if x.startswith("run ")]  # noqa: E731
            await c.post("/api/plugins/phone/enable", json={"on": True}, headers=H("owner"))
            seen = (await c.get("/api/plugins/phone/review", headers=H("owner"))).json()["pin"]
            r = await c.post("/api/plugins/phone/accept", json={"pin": seen, "classes": {"hello": "readonly"}}, headers=H("owner"))
            arm("turned on before it is accepted: still no network; accepting it brings the network, with no second switch",
                r.status_code == 200 and len(networks()) == 2 and networks()[0] == "none" and networks()[1].endswith("-net"), networks())
            r = await ask()
            arm("unlinked, and looking starts nothing", r.json() == {"state": "unlinked", "account": None, "qr": None}
                and not (pdata / "started").exists(), r.text)
            code = "https://example.test/link#" + "Zq7" * 70
            answer(state="waiting", code=code, account=None)
            r = await ask(start=True)
            arm("waiting: the code drawn, never sent as text, and not cached", r.json()["state"] == "waiting" and code not in r.text
                and r.headers["cache-control"] == "no-store" and (pdata / "started").read_text() == "x", r.text[:200])
            if (read := scans(r.json()["qr"])) is None:
                print("  NOT RUN: a phone reads the drawing (needs rsvg-convert and zbarimg)")
            else:
                arm("a phone reads the drawing", read == code, read[:80])
            for _ in range(30):
                await ask()
            held = await pool.fetchval("SELECT count(*) FROM (SELECT to_jsonb(t)::text x FROM plugin_calls t UNION ALL SELECT "
                                       "to_jsonb(t)::text FROM messages t UNION ALL SELECT to_jsonb(t)::text FROM steps t UNION ALL "
                                       "SELECT to_jsonb(t)::text FROM plugin_approvals t) z WHERE x LIKE '%Zq7Zq7%' OR x LIKE '%astryx_sign_in%'")
            arm("30 looks later the code is in no ledger row, message, step or approval", held == 0, held)
            answer(state="linked", code=code, account="\u202e…1234" + "9" * 200)
            r = (await ask()).json()
            arm("linked: no code even if the plugin sends one; its account is bounded and cleaned", r["qr"] is None
                and r["account"].startswith("…1234") and len(r["account"]) == 80, r)
            answer(state="Linked!", code=None, account=None)
            arm("an answer outside the contract is unreachable, never linked", (await ask()).json()["state"] == "unreachable")
            tools, _ = await API._listed(store.get("phone", base))
            arm("sign_in is not a tool: the owner's review and the pin don't see it", [t["name"] for t in tools] == ["hello"], tools)
            v = D.admit({"entity": "agent:cook", "agent": "cook", "via": "agent"}, {"plugin": "phone", "name": "astryx_sign_in", "class":
                        "readonly", "hash": "h"}, {"phone"}, {"phone": "h"}, {}, {}, {})
            arm("an agent that names it anyway is refused", v["do"] == "deny" and "core's own" in v["why"], v)
        finally:
            phone.terminate()
            phone.wait()
        psock.unlink(missing_ok=True)
        arm("the plugin is down: unreachable, never unlinked", (await ask()).json()["state"] == "unreachable")
        print("P6 PUBLISHER")
        from astryx import config, orgs
        login, url = API.login, "https://mcp.shop.example/mcp"
        store.install({"schema": 2, "id": "pub", "name": "Pub", "version": "1.0.0", "publisher": "t", "description": "x",
                       "mcp": {"url": url}, "hosts": ["mcp.shop.example"], "login": {"kind": "oauth", "scopes": ["read"]},
                       "tools": {"hello": {"readonly": True}}}, base=base)
        begun, front, room = [], {}, [None]

        async def begin(pid, at, redirect, scopes):
            begun.append((pid, at, redirect, scopes))
            return "https://auth.shop.example/authorize?x=1"
        real = login.start, config.read_env, orgs.org_of
        login.start, config.read_env, orgs.org_of = begin, lambda *a, **k: front, lambda *a, **k: room[0]
        start = lambda origin, role="owner", pid="pub": c.post(f"/api/plugins/{pid}/oauth/start", json={"origin": origin}, headers=H(role))  # noqa: E731
        land = lambda role="owner", pid="pub": c.post(f"/api/plugins/{pid}/oauth/finish", json={"landed": "http://127.0.0.1:8090/?plugin_signin=pub&code=c&state=s"}, headers=H(role))  # noqa: E731
        here = "http://127.0.0.1:8090"
        arm("the machine key and a member neither begin nor finish", [(await f).status_code for f in (
            start(here, "key"), start(here, "member"), land("key"), land("member"))] == [403] * 4 and not begun)
        r = await start(here)
        arm("the owner is given the publisher's page, uncached", r.json() == {"page": "https://auth.shop.example/authorize?x=1"}
            and r.headers["cache-control"] == "no-store" and begun == [("pub", url, f"{here}/?plugin_signin=pub", ["read"])], (r.text, begun))
        room[0] = "acme"
        r = await c.post("/api/plugins/pub/oauth/start", json={"origin": here}, headers={**H("owner"), "x-astryx-org": "other",
                                                                                         "x-forwarded-prefix": "/o/other"})
        arm("in a cog: back to this org's own page, whatever a header says", begun[-1][2] == f"{here}/o/acme/?plugin_signin=pub", begun[-1])
        n = len(begun)
        codes = [(await start(o)).status_code for o in ("http://evil.example", "https://evil.example", "http://127.0.0.1.evil.example",
                                                        "http://127.0.0.1:8090/x", "http://192.168.1.5:8090", "")]
        arm("no front declared: this machine only", codes == [409] * 6 and len(begun) == n, codes)
        front["ASTRYX_FRONT_URL"] = "https://Org.example/o/acme/"
        ok, no = await start("https://org.example"), await start(here)
        arm("a page declared: back to that very address, its org's path included; never to this machine", ok.status_code == 200
            and begun[-1][2] == "https://org.example/o/acme/?plugin_signin=pub" and no.status_code == 409
            and "https://Org.example" in no.json()["error"] and len(begun) == n + 1, (ok.text, no.text, begun[-1]))
        why = []
        for other in ("https://org.example/o/other", "https://org.example"):
            front["ASTRYX_FRONT_URL"] = other
            why.append((await start("https://org.example")).json().get("error", ""))
        arm("another org's page declared, or the whole site's: refused here, before the publisher hears of it",
            all("/o/acme" in w for w in why) and len(begun) == n + 1, why)
        room[0] = None
        ok = await start("https://org.example")
        arm("one org on its own: its page as declared", begun[-1][2] == "https://org.example/?plugin_signin=pub", (ok.text, begun[-1]))
        arm("a plugin that signs in another way has none of this", (await start("https://org.example", pid="phone")).status_code == 409)
        login.start, config.read_env, orgs.org_of = real
        r = await land()
        arm("nothing waiting: refused in a line", r.status_code == 409 and "press Sign in again" in r.json()["error"], r.text)
        mine = lambda rows: next(p for p in rows if p["id"] == "pub")  # noqa: E731
        os.environ["ASTRYX_PLUGINS_DIR"] = str(base)
        store.seal("pub", lambda s: s.update(signing_in={"issuer": "https://auth.shop.example", "until": time.time() + 60},
                                             login={"url": url, "access": "access-live", "refresh": "refresh-live", "client": {}}), base)
        r = await c.get("/api/plugins", headers=H("owner"))
        p = mine(r.json()["plugins"])
        arm("the page says signed in, where a sign-in waits, and the suffix list's date; no token", p["signed_in"] is True
            and p["signing_in"] == "auth.shop.example" and r.json()["domains_as_of"].isdigit() and "-live" not in r.text, p)
        from importlib.metadata import PackageNotFoundError

        def missing(name):
            raise PackageNotFoundError(name)
        had, login.version = login.version, missing
        r = await c.get("/api/plugins", headers=H("owner"))
        login.version = had
        arm("without the suffix list installed the page still lists every plugin", r.status_code == 200
            and r.json()["domains_as_of"] is None and mine(r.json()["plugins"])["signed_in"], r.text[:300])
        no = await c.post("/api/plugins/pub/login", json={"key": ""}, headers=H("key"))
        out = await c.post("/api/plugins/pub/login", json={"key": ""}, headers=H("owner"))
        p = mine((await c.get("/api/plugins", headers=H("owner"))).json()["plugins"])
        arm("signing out is the owner's, and forgets a waiting one too", no.status_code == 403 and out.status_code == 200
            and not p["signed_in"] and not p["signing_in"] and "may still be open" in out.json()["untold"], (no.status_code, out.text, p))
        await c.aclose()
        await pool.close()

    asyncio.run(main())
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
