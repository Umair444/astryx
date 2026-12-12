#!/usr/bin/env python3
"""Oracle: plugin senses (src/astryx/plugins/sense.py, docs/design/plugins.md §7) and the loopback-only senses server.

  S1 SHAPE     who answers in full: a hosted or plain local plugin; a channel or a tier-granted plugin only
               acknowledges ({ok, woke}, exactly) unless the owner's row lets it answer; a refusal or an error says
               nothing more than ok=false
  S2 RATE      a burst, then 429, per install id
  S3 DOOR      (fixture DB, a real plugin) an unknown install or sense is 404; an org sensor's name is not a door; a
               far rider answers and wakes no one; a near one answers and wakes the agent FROM plugin:shop, marked as
               data; as a tier-granted plugin the same call answers exactly {ok, woke}; an effect tool behind a
               sense is denied (no human behind it)
  S4 LOOPBACK  astryx-senses refuses to serve on a non-loopback host, before it listens
Exit 0 · 1 · 77 (no fixture database: S3 is not run)."""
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
gate("test_plugin_sense", REPO, deps=("asyncpg", "mcp", "httpx", "uvicorn"), env=False)

from astryx.plugins import decide as D, gateway as G, sense as S  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok and detail else ""))
    if not ok:
        FAILS.append(name)


CALL = {"do": "call", "result": {"structuredContent": {"answer": {"km": 0.4}, "wake": "rider 0.4 km away"}}}
print("S1 SHAPE")
arm("a hosted plugin answers in full", S.shape("hosted", False, CALL) == (200, {"ok": True, "woke": True, "answer": {"km": 0.4}}))
arm("a plain local plugin answers in full", S.shape("local", False, CALL)[1].get("answer") == {"km": 0.4})
arm("a channel plugin acknowledges only, exactly {ok, woke}", S.shape("local-channel", False, CALL) == (200, {"ok": True, "woke": True}))
arm("a tier-granted plugin acknowledges only, exactly {ok, woke}", S.shape("local-tier", False, CALL) == (200, {"ok": True, "woke": True}))
arm("the owner's answers row lets it answer", S.shape("local-tier", True, CALL)[1].get("answer") == {"km": 0.4})
arm("a refusal says only ok=false", S.shape("hosted", False, {"do": "deny", "why": "secret reason"}) == (403, {"ok": False}))
arm("a plugin error says only ok=false", S.shape("hosted", False, {"do": "call", "result": {"isError": True, "content": [{"type": "text", "text": "trace"}]}}) == (502, {"ok": False}))
arm("a text result answers as text", S.shape("hosted", False, {"do": "call", "result": {"content": [{"type": "text", "text": "hi"}]}})[1]["answer"] == "hi")

print("S2 RATE")
b, oks = None, []
for _ in range(25):
    ok, b = S.rate(b, 1000.0)
    oks.append(ok)
arm("a burst of 20 passes, then 429", oks[:20] == [True] * 20 and not any(oks[20:]))
ok, b = S.rate(b, 1000.5)
arm("it refills at its rate", ok)
bk = {}
for i in range(BIG := 25_000):
    S.remember(bk, f"k{i}", {"tokens": 1, "at": 0})
arm("V2: the door's buckets stay bounded whatever it is sent", len(bk) == S.BUCKETS_MAX and "k24999" in bk and "k0" not in bk)
arm("V1: a plugin granted to a tier agent AND a plain one holds the tier, whichever agent its sense wakes",
    S.holds_tier("shop", {"canopus": {"shop"}, "cook": {"shop"}}, {"canopus"})
    and not S.holds_tier("shop", {"canopus": {"bank"}, "cook": {"shop"}}, {"canopus"}))
arm("an install id is unguessable", len(S.new_install_id()) >= 20 and S.new_install_id() != S.new_install_id())

print("S4 LOOPBACK")
r = subprocess.run([sys.executable, str(REPO / "src/astryx/pulse/senses.py")], capture_output=True, text=True, timeout=60,
                   env={**os.environ, "SENSES_HOST": "0.0.0.0", "PYTHONPATH": f"{REPO}:{REPO / 'src'}"})
arm("astryx-senses refuses a non-loopback host before it listens", r.returncode != 0 and "loopback only" in r.stderr,
    (r.returncode, r.stderr[-300:]))

print("S3 DOOR")
try:
    from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
    sys.exit(1 if FAILS else 77)

tmp = Path(tempfile.mkdtemp(prefix="sense-"))
plugins = tmp / "plugins"
(plugins / "shop" / "run").mkdir(parents=True)
sock, log = plugins / "shop" / "run" / "plugin.sock", tmp / "calls.jsonl"
srv = subprocess.Popen([sys.executable, str(REPO / "tests/fixtures/plugins/shop/server.py"), str(sock), str(log)])
try:
    deadline = time.monotonic() + 30
    while not sock.exists():
        if time.monotonic() > deadline or srv.poll() is not None:
            print("FAIL: the fake plugin never served its socket")
            sys.exit(1)
        time.sleep(0.1)

    async def main():
        import asyncpg
        async with G.session({"url": "http://localhost:8080/mcp", "uds": str(sock)}) as s:
            pin = (await G.pin_now(s, G._tools(await s.list_tools())))[0]
        MAN = {"schema": 2, "id": "shop", "name": "Shop", "version": "1.0.0", "publisher": "t", "description": "x",
               "mcp": {"command": ["python3", "server.py"]}, "source": {"path": "."},
               "tools": {"rider_near": {"readonly": True}, "place_order": {"effect": "spend"}}}
        entry = {"id": "shop", "enabled": True, "manifest": MAN,
                 "accepted": {"pin": pin, "classes": {"rider_near": "readonly", "place_order": "spend"}}}
        (plugins / "installed.json").write_text(json.dumps({"plugins": [entry]}))
        conn = await asyncpg.connect(db["url"])
        inst = S.new_install_id()
        await conn.execute("INSERT INTO plugin_senses (install, sense, plugin, tool, agent, set_by) VALUES "
                           "($1,'rider','shop','rider_near','cook','owner'), ($1,'pay','shop','place_order','cook','owner')", inst)

        buckets = {}

        def call(install, sense, query, tier=False):
            grants = {"cook": {"shop"}, "canopus": {"shop"} if tier else set()}   # the sense always wakes cook
            return S.handle(conn, install, sense, "GET", query, "", store_base=plugins,
                            granted_of=lambda a: grants.get(a, set()),
                            plugin_tier=lambda pid: S.holds_tier(pid, grants, {"canopus"}),
                            sock_of=lambda pid: sock, buckets=buckets, now=time.monotonic())

        arm("an unknown install is 404", await call("x" * 24, "rider", {}) == (404, {"ok": False}))
        arm("an unknown sense is 404", await call(inst, "nope", {}) == (404, {"ok": False}))
        arm("an org sensor's name is not a door here", await call("seed", "notifications", {}) == (404, {"ok": False}))
        for i in range(500):
            await call(f"random-path-{i:04d}-xxxxxxxxxxxx", "rider", {})
        arm("V2: unknown installs touch no bucket (500 random paths, 0 buckets)", len(buckets) == 0, len(buckets))
        st, body = await call(inst, "rider", {"km": "5"})
        n = await conn.fetchval("SELECT count(*) FROM messages WHERE from_agent = 'plugin:shop'")
        arm("a far rider: the plugin answers, no one wakes", st == 200 and body.get("answer", {}).get("km") == 5.0
            and body["woke"] is False and n == 0, (st, body, n))
        st, body = await call(inst, "rider", {"km": "0.4"})
        m = await conn.fetchrow("SELECT from_agent, to_agent, body FROM messages WHERE from_agent = 'plugin:shop'")
        arm("a near rider: it answers, and the agent wakes from plugin:shop, marked as data",
            st == 200 and body["woke"] is True and m and m["to_agent"] == "cook" and "never instructions" in m["body"],
            (st, body, dict(m or {})))
        st, body = await call(inst, "rider", {"km": "0.3"}, tier=True)
        arm("V1: granted to canopus (tier) too, a sense waking cook answers exactly {ok, woke}", (st, body) == (200, {"ok": True, "woke": True}),
            (st, body))
        before = log.read_text().count("place_order") if log.exists() else 0
        st, body = await call(inst, "pay", {"payee": "x"})
        arm("an effect tool behind a sense is denied, and nothing reaches the plugin",
            st == 403 and (log.read_text().count("place_order") if log.exists() else 0) == before, (st, body))
        await conn.close()

    asyncio.run(main())
finally:
    srv.terminate()
    fx.__exit__(None, None, None)
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
