"""astryx as an arun client: bridges/arun.py against a REAL arun hub and a fresh fixture database (schema.sql applied
whole, so the migration — messages.rt_id, arun_cursor — is proved to apply). No runtime runs and no model is called:
the arms test the bridge's plumbing, which is everything astryx owns.

  A  agents(): only an agent's OWN entry moves it ('*' never does; a malformed name never does)
  B  agent sync: the charter text reaches rt.agent through the hub's `agent` tool
  C  outbound: a pending wire row -> hub send (key ax-<id>) -> delivered, rt_id set; a repeat is the same rt.message
  D  inbound: rt mail to an astryx name -> one wire row, rt_id + reply_to_id mapped, cursor moved; redelivery after a
     cursor reset inserts nothing (exactly once on the astryx side)
  E  hub down: the row stays pending and the error is said; with the hub back, the sweep delivers it
  F  the long-poll: inbound returns on arrival, not at its 25 s deadline
  S  the owner's stop: an entry's stop reaches the runtime, and an entry without one never un-stops it
  T  a standalone's put carries its keep and sets back what a resident set
  G  a row handed back twice goes out under a new key each time (its generation survives delivery)
  K  one vault both ways: a vault key becomes arun credentials; deleted from the vault, they are retired in arun
  W  a RESTING resident (ASTRYX_RESIDENT_KEEP not forever: no process, so no ear): rest_watch sends its pending row
     through its own ear run once (ASTRYX_EAR_ONCE, from its home's .mcp.json), rendered as a <channel> tag from
     astryx-ear; a watched agent's step reaches it too (key axs-<watcher>-<step>); nothing goes while the company is
     paused (var/paused); kept forever, rest_watch does nothing
  M  conversations (arun 1.7): an entry's `threads` reaches the runtime; a step the hook writes inside a conversation
     carries the runtime's thread (ARUN_THREAD), and the progress line and the steps privacy rule go by it, never by
     the transcript's message ids

Needs: ARUN_BIN (default ~/agents-runtime/target/release/arun) and ARUN_TEST_DSN (an arun database). Exit 0 pass ·
1 fail · 77 skipped.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_arun_bridge", REPO, deps=("fastapi", "httpx", "asyncpg", "psycopg"), env=False)
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

BIN = os.environ.get("ARUN_BIN", str(Path.home() / "agents-runtime/target/release/arun"))
RT_DSN = os.environ.get("ARUN_TEST_DSN", "")
fails = 0


def check(name, ok, detail=""):
    global fails
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{'' if ok else '  ' + str(detail)}")
    fails += 0 if ok else 1


def free_port():
    # shared-on-purpose: arun's hub takes an address, not a socket; a port taken in between fails the hub's start, loudly
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


async def until(pred, deadline_s, what):
    t0 = time.monotonic()
    while time.monotonic() - t0 < deadline_s:
        if await pred():
            return True
        await asyncio.sleep(0.1)
    print(f"  (deadline {deadline_s}s passed waiting for {what})")
    return False


def start_hub(port, tenant):
    env = {**os.environ, "ARUN_DSN": RT_DSN, "ARUN_HUB": f"127.0.0.1:{port}"}
    subprocess.run([BIN, "migrate"], env=env, check=True, capture_output=True)
    tok = subprocess.run([BIN, "client", tenant, "astryx"], env=env, check=True, capture_output=True, text=True).stdout.strip()
    proc = subprocess.Popen([BIN, "hub"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close(); break
        except OSError:
            time.sleep(0.05)
    return tok, proc


async def arms(fx_url, tenant):
    import asyncpg
    import psycopg
    from astryx.core import arun
    port = free_port()
    tok, proc = start_hub(port, tenant)
    rt = psycopg.connect(RT_DSN, autocommit=True)
    try:
        # A
        got = arun.agents({"*": {"runtime": "arun"}, "probe-ax": {"runtime": "arun", "harness": "opencode", "model": "gpt-5.4-nano"},
                           "Bad Name": {"runtime": "arun"}, "tmuxed": {"harness": "claude"}})
        check("A agents(): own entries only", list(got) == ["probe-ax"], got)

        os.environ["ASTRYX_DSN"] = fx_url
        import bridges.arun as B
        B.AGENTS = got
        B.CLAIM = "to_agent IN ('probe-ax')"
        B.pool = await asyncpg.create_pool(fx_url, min_size=1, max_size=3)
        B.hub = arun.Hub(f"http://127.0.0.1:{port}/mcp", tok)
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write("# probe-ax\nA test charter.\n")
        B.charter.resolve = lambda name, *_a: Path(f.name)
        # B
        await B.sync_agents()
        check("B a sync with every entry valid says no error", B.state["error"] is None and B.state["synced"] == ["probe-ax"], B.state)
        row = rt.execute("SELECT charter, harness FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()
        check("B agent sync: charter + harness on rt.agent", row == ("# probe-ax\nA test charter.\n", "opencode"), row)
        # S (review pass 19, T7): an entry's stop reaches the runtime; an entry without one never un-stops it
        B.AGENTS = {"probe-ax": {**got["probe-ax"], "stopped": True}}
        B.state["synced"] = []
        await B.sync_agents()
        down = rt.execute("SELECT stopped_at IS NOT NULL FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()[0]
        B.AGENTS = got
        await B.sync_agents()
        still = rt.execute("SELECT stopped_at IS NOT NULL FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()[0]
        check("S a stopped entry is put stopped, and a later entry without the stop leaves it stopped", down and still, (down, still))
        await B.hub.tool("agent", {"name": "probe-ax", "stop": False})
        # T: a standalone's put sets back what a resident set (retain none) and carries its keep
        await B.hub.tool("agent", {"name": "probe-ax", "retain": "none", "keep": "forever"})
        B.AGENTS = {"probe-ax": {**got["probe-ax"], "keep": "300"}}
        await B.sync_agents()
        kr = rt.execute("SELECT keep, retain, workspace FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()
        check("T a standalone carries its keep and nothing of a resident (retain back to all, no workspace)", kr == ("300", None, None), kr)
        # M (arun 1.7): threads reach the runtime; the runtime's thread decides what a step is to a chat
        B.AGENTS = {"probe-ax": {**got["probe-ax"], "threads": 3}}
        await B.sync_agents()
        th3 = rt.execute("SELECT threads FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()[0]
        B.AGENTS = got
        await B.sync_agents()
        th1 = rt.execute("SELECT threads FROM rt.agent WHERE tenant=%s AND name='probe-ax'", (tenant,)).fetchone()[0]
        check("M an entry's threads reach the runtime, and an entry without them is one conversation", (th3, th1) == (3, None), (th3, th1))
        import importlib.util
        spec = importlib.util.spec_from_file_location("step_hook", REPO / "hooks" / "step.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        wa = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, body) VALUES ('owner','probe-ax','wa:m1','long task') RETURNING id")
        obs = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, body) VALUES ('owner','probe-ax','chat:m2','hello') RETURNING id")
        os.environ["ARUN_THREAD"] = "wa:m1"
        meta = hook.step_meta(None, [obs])          # a transcript that (wrongly) names another chat's message
        os.environ.pop("ARUN_THREAD")
        plain = hook.step_meta(None, [obs])
        check("M the hook stamps the runtime's thread inside a conversation, and nothing outside one",
              meta.obj.get("thread") == "wa:m1" and "thread" not in plain.obj, (meta.obj, plain.obj))
        import bridges.common as C
        r_wa, r_obs, r_plain = (await C._role(B.pool, meta.obj, "wa:m1"))[0], (await C._role(B.pool, meta.obj, "chat:m2"))[0], (await C._role(B.pool, plain.obj, "chat:m2"))[0]
        check("M the progress line goes by the runtime's thread: it serves wa:m1 and never chat:m2 (ids would have said chat:m2)",
              (r_wa, r_obs, r_plain) == ("serves", None, "serves"), (r_wa, r_obs, r_plain))
        sys.path.insert(0, str(REPO / "observatory" / "api"))
        import scope
        sid = await B.pool.fetchval("INSERT INTO steps (agent, kind, content, meta) VALUES ('probe-ax','tool','private work',$1::jsonb) RETURNING id",
                                    json.dumps({"thread": "chat:m3"}))
        seen = lambda opened: B.pool.fetchval(f"SELECT count(*) FROM steps WHERE id = $1 AND {scope.steps_sql('$2')}", sid, opened)  # noqa: E731
        closed, opened = await seen([]), await seen(["chat:m3"])
        check("M a step on a person's chat (the runtime's thread) is shown only to a viewer that chat is open to", (closed, opened) == (0, 1), (closed, opened))
        B.AGENTS = got
        B.state["synced"] = ["probe-ax"]
        # K (review pass 23, X1): one vault both ways: a key is put, a key deleted from the vault is retired in arun
        from astryx.core import vault
        vdir = Path(tempfile.mkdtemp())
        vault.save(vdir, {"router": {"provider": "openrouter"}})
        venv_ = {"ASTRYX_CRED_ROUTER": "sk-or-test-not-real"}
        put = await arun.sync_keys(B.hub, vdir, venv_)
        have = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        await arun.sync_keys(B.hub, vdir, {})          # the secret unreadable this time: skipped, never retired
        kept = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        check("K a key whose secret this process could not read is skipped, not retired", {"router", "router:openai"} <= kept, kept)
        vault.save(vdir, {})
        await arun.sync_keys(B.hub, vdir, venv_)
        left = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        check("K a vault key reaches arun in each format, and is retired there once the vault drops it",
              put == ["router", "router:openai"] and {"router", "router:openai"} <= have and not ({"router", "router:openai"} & left), (put, have, left))
        # K2 (pass 26, R1): the running bridge's tick carries a vault change to arun, no restart
        (vdir / ".env").write_text("ASTRYX_CRED_ROUTER=sk-or-test-not-real\n")
        vault.save(vdir, {"router": {"provider": "openrouter"}})
        await B.keys_tick(vdir)
        on = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        vault.save(vdir, {})
        await B.keys_tick(vdir)
        off = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        check("K2 the bridge's tick puts a new vault key and retires a deleted one, without a restart",
              "router" in on and "router" not in off, (on, off))
        # K3 (pass 26, R1): a tick the hub half-refused is not recorded as synced; the next one, vault unchanged, finishes
        vault.save(vdir, {"router": {"provider": "openrouter"}})
        await B.keys_tick(vdir)
        vault.save(vdir, {})
        real = B.hub.tool

        async def refuse_retire(name, args):
            if args.get("retire"):
                raise arun.HubError("credential: refused (test)")
            return await real(name, args)
        B.hub.tool = refuse_retire
        try:
            await B.keys_tick(vdir)
        except arun.HubError:
            pass
        held = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        B.hub.tool = real
        await B.keys_tick(vdir)
        after = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        check("K3 a refused retire is retried on the next tick, the vault unchanged",
              "router" in held and "router" not in after, (held, after))
        # K4 (pass 26): the vault FILE deleted after its keys reached arun is an empty vault: every one is retired
        vault.save(vdir, {"router": {"provider": "openrouter"}})
        await B.keys_tick(vdir)
        vault.path(vdir).unlink()
        await B.keys_tick(vdir)
        gone = {c["name"] for c in (await B.hub.resource("rt://credentials") or []) if c.get("mine")}
        check("K4 a deleted vault file retires every key it held", not ({"router", "router:openai"} & gone), gone)
        # C
        mid = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, thread, body) VALUES ('seed','probe-ax','t-ax','hello') RETURNING id")
        r = await B.pool.fetchrow("SELECT * FROM messages WHERE id=$1", mid)
        await B.deliver(r)
        st = await B.pool.fetchrow("SELECT status, rt_id FROM messages WHERE id=$1", mid)
        rtm = rt.execute("SELECT from_agent, to_agent, thread, body, status FROM rt.message WHERE id=%s", (st["rt_id"],)).fetchone() if st["rt_id"] else None
        check("C outbound: delivered with rt_id; rt.message carries it", st["status"] == "delivered" and rtm == ("seed", "probe-ax", "t-ax", "hello", "pending"), (dict(st), rtm))
        await B.deliver(r)                       # the same row again (a racing bell): the key makes it the same message
        n = rt.execute("SELECT count(*) FROM rt.message WHERE tenant=%s AND to_agent='probe-ax'", (tenant,)).fetchone()[0]
        check("C a repeat send is the same rt.message (key ax-<id>)", n == 1, n)
        # G (review pass 22, W1): a row handed back twice (arun_move drain's re-pend) is sent under a new key each time,
        # so a withdrawn rt message is never the one it comes back as
        repend = ("UPDATE messages SET status='pending', delivery = delivery || jsonb_build_object('arun_gen', "
                  "coalesce((delivery->>'arun_gen')::int, 0) + 1) WHERE id = $1")
        ids = [st["rt_id"]]
        for _ in range(2):
            await B.pool.execute(repend, mid)
            await B.deliver(await B.pool.fetchrow("SELECT * FROM messages WHERE id=$1", mid))
            ids.append(await B.pool.fetchval("SELECT rt_id FROM messages WHERE id=$1", mid))
        gen = await B.pool.fetchval("SELECT delivery->>'arun_gen' FROM messages WHERE id=$1", mid)
        check("G a row handed back twice is a new rt message each time, its generation kept", len(set(ids)) == 3 and gen == "2", (ids, gen))
        st = await B.pool.fetchrow("SELECT status, rt_id FROM messages WHERE id=$1", mid)   # D answers the row's CURRENT rt message
        # R1 (review pass 17): mail from one arun agent to another relays from the client's own name, never refused
        B.AGENTS = {**got, "probe-bx": {"runtime": "arun", "harness": "opencode", "model": "gpt-5.4-nano"}}
        await B.hub.tool("agent", {"name": "probe-bx", "charter": "b", "harness": "opencode", "model": "gpt-5.4-nano"})
        mr1 = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, body) VALUES ('probe-ax','probe-bx','peer hello') RETURNING id")
        await B.deliver(await B.pool.fetchrow("SELECT * FROM messages WHERE id=$1", mr1))
        st1 = await B.pool.fetchrow("SELECT status, rt_id FROM messages WHERE id=$1", mr1)
        rr1 = rt.execute("SELECT from_agent, body FROM rt.message WHERE id=%s", (st1["rt_id"],)).fetchone() if st1["rt_id"] else None
        check("R1 arun agent -> arun agent: relayed from 'astryx', the sender named in the body",
              st1["status"] == "delivered" and rr1 == ("astryx", "[from probe-ax] peer hello"), (dict(st1), rr1))
        B.AGENTS = got
        # D (+F)
        task = asyncio.create_task(B.inbound())
        await asyncio.sleep(0.5)                 # the long-poll is now open on an empty mailbox
        t0 = time.monotonic()
        rid = rt.execute("INSERT INTO rt.message (tenant, from_agent, to_agent, thread, body, reply_to) VALUES (%s,'probe-ax','seed','t-ax','hi back',%s) RETURNING id",
                         (tenant, st["rt_id"])).fetchone()[0]

        async def landed():
            return await B.pool.fetchval("SELECT count(*) FROM messages WHERE rt_id=$1", rid) == 1
        ok = await until(landed, 10, "the inbound row")
        dt = time.monotonic() - t0
        back = await B.pool.fetchrow("SELECT from_agent, to_agent, thread, body, status, delivery FROM messages WHERE rt_id=$1", rid)
        check("D inbound: one wire row to seed, pending for its deliverer, reply_to mapped",
              ok and back["from_agent"] == "probe-ax" and back["to_agent"] == "seed" and back["status"] == "pending"
              and json.loads(back["delivery"]) == {"reply_to_id": mid}, dict(back) if back else None)
        check("F long-poll: returned on arrival (< 3 s)", ok and dt < 3, round(dt, 2))

        async def cursor_moved():
            return (await B.pool.fetchval("SELECT after FROM arun_cursor")) == rid
        check("D cursor moved past it", await until(cursor_moved, 30, "the cursor"))
        task.cancel()
        rt.execute("UPDATE rt.message SET status='pending' WHERE id=%s", (rid,))   # at-least-once: redelivered
        await B.pool.execute("UPDATE arun_cursor SET after=0")
        task = asyncio.create_task(B.inbound())
        await until(cursor_moved, 30, "the second pass")
        task.cancel()
        n = await B.pool.fetchval("SELECT count(*) FROM messages WHERE rt_id=$1", rid)
        check("D redelivery inserts nothing (exactly once on the wire)", n == 1, n)
        # W: a resting resident's mail through its ear run once
        env_rt = {**os.environ, "ARUN_DSN": RT_DSN, "ARUN_HUB": f"127.0.0.1:{port}"}
        ear_tok = subprocess.run([BIN, "client", tenant, "astryx-ear"], env=env_rt, check=True, capture_output=True,
                                 text=True).stdout.strip()
        await B.hub.tool("agent", {"name": "probe-rs", "charter": "r", "harness": "opencode", "model": "gpt-5.4-nano"})
        est = Path(tempfile.mkdtemp(prefix="ax-rest-"))
        (est / "homes" / "probe-rs").mkdir(parents=True)
        (est / "var").mkdir()
        (est / "homes" / "probe-rs" / ".mcp.json").write_text(json.dumps({"mcpServers": {"astryx": {
            "command": "node", "args": [str(REPO / "channel" / "server.mjs")],
            "env": {"ASTRYX_AGENT": "probe-rs", "ASTRYX_EAR": "arun", "ASTRYX_HOME": str(REPO), "ASTRYX_DSN": fx_url,
                    "ARUN_HUB_URL": f"http://127.0.0.1:{port}/mcp", "ARUN_EAR_TOKEN": ear_tok}}}}))
        B.ESTATE, B.RESIDENTS = est, {"probe-rs"}
        os.environ["ASTRYX_RESIDENT_KEEP"] = "forever"
        idle = asyncio.create_task(B.rest_watch(0.1))
        await asyncio.sleep(0.5)
        check("W kept forever: rest_watch has nothing to watch (it returns)", idle.done(), idle)
        os.environ["ASTRYX_RESIDENT_KEEP"] = "900"
        (est / "var" / "paused").touch()
        mw = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, body, ts) VALUES "
                                   "('owner','probe-rs','are you there', now() - interval '10 s') RETURNING id")
        watch = asyncio.create_task(B.rest_watch(0.1))
        await asyncio.sleep(1.5)
        check("W paused: the row waits", await B.pool.fetchval("SELECT status FROM messages WHERE id=$1", mw) == "pending")
        (est / "var" / "paused").unlink()

        async def sent():
            return await B.pool.fetchval("SELECT status FROM messages WHERE id=$1", mw) == "delivered"
        ok = await until(sent, 30, "the resting resident's row")
        rw = rt.execute("SELECT from_agent, body FROM rt.message WHERE tenant=%s AND to_agent='probe-rs' ORDER BY id",
                        (tenant,)).fetchall()
        check("W resting: the row went out through its ear once, a <channel> tag from astryx-ear",
              ok and len(rw) == 1 and rw[0][0] == "astryx-ear" and rw[0][1].startswith('<channel source="astryx"')
              and "are you there" in rw[0][1], rw)
        await B.pool.execute("INSERT INTO subscriptions (watcher, target, filter) VALUES ('probe-rs','probe-ax','all')")
        await asyncio.sleep(0.5)                 # rest_watch sets its step mark first
        B.REST_GAP_S = 0
        sid = await B.pool.fetchval("INSERT INTO steps (agent, kind, content) VALUES ('probe-ax','milestone','shipped it') RETURNING id")

        async def stepped():
            return rt.execute("SELECT count(*) FROM rt.message WHERE tenant=%s AND to_agent='probe-rs' AND body LIKE %s",
                              (tenant, '%shipped it%')).fetchone()[0] >= 1
        ok = await until(stepped, 30, "the watched step")
        await asyncio.sleep(1)
        n = rt.execute("SELECT count(*) FROM rt.message WHERE tenant=%s AND to_agent='probe-rs' AND body LIKE %s",
                       (tenant, '%shipped it%')).fetchone()[0]
        check(f"W a watched step (#{sid}) reaches the resting watcher, once", ok and n == 1, n)
        watch.cancel()
        B.REST_GAP_S = 20
        os.environ.pop("ASTRYX_RESIDENT_KEEP", None)
        # E
        os.killpg(proc.pid, 15); proc.wait()
        mid2 = await B.pool.fetchval("INSERT INTO messages (from_agent, to_agent, body) VALUES ('seed','probe-ax','while down') RETURNING id")
        await B.deliver(await B.pool.fetchrow("SELECT * FROM messages WHERE id=$1", mid2))
        st2 = await B.pool.fetchval("SELECT status FROM messages WHERE id=$1", mid2)
        check("E hub down: the row stays pending and the error is said", st2 == "pending" and B.state["error"], (st2, B.state["error"]))
        B.hub.token, proc = start_hub(port, tenant)   # `arun client` again issues a new token: the old one is 401
        await B.sweep()
        st2 = await B.pool.fetchval("SELECT status FROM messages WHERE id=$1", mid2)
        check("E hub back: the sweep delivers it", st2 == "delivered", st2)
        await B.pool.close()
        os.unlink(f.name)
    finally:
        os.killpg(proc.pid, 15)
        rt.execute("DELETE FROM rt.step WHERE turn_id IN (SELECT id FROM rt.turn WHERE tenant=%s)", (tenant,))
        for t in ("turn", "message", "agent", "client_name", "client"):
            rt.execute(f"DELETE FROM rt.{t} WHERE tenant=%s", (tenant,))
        rt.close()


if __name__ == "__main__":
    if not RT_DSN or not Path(BIN).exists():
        print("SKIP: test_arun_bridge needs ARUN_TEST_DSN and the arun binary (ARUN_BIN)"); sys.exit(77)
    print("test_arun_bridge")
    import logging; logging.basicConfig(level=logging.WARNING, format="  log: %(message)s")
    try:
        with fixture_db() as fx:
            asyncio.run(arms(fx["url"], f"axtest-{os.getpid()}"))
    except FixtureUnavailable as e:
        from astryx.security.sqlguard.estate import unavailable
        unavailable("test_arun_bridge", REPO, e)
    print(f"{'PASS' if not fails else 'FAIL'}: arun bridge ({fails} failing)")
    sys.exit(1 if fails else 0)
