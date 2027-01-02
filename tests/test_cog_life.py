#!/usr/bin/env python3
"""Playground mode's companies (src/astryx/cog_life.py) on a REAL cog store and a stand-in arun database (its rt.agent,
rt.proc and rt.turn), with a stand-in root tool (ASTRYX_ORG_TOOL: a script that logs what it was asked and, for
create, puts the company in a registry whose ports are this test's listening sockets).

  L1 CREATE: a row at once (creating, its key u<uid>-xxxxx), the tool's create in the background on the SHARED login
     (stdin), then running; a second create for the same account returns the same company; a refused create is
     `failed` with the tool's words, and creating again replaces it
  L2 STATE: an agent with a process is at its desk only with a session and the process WARM_S old; one with no
     process is resting, at its desk too (awake counts processes); staff from arun; pages from the ports
  L3 WAKE: a paused company with its pages up: `start` only (no new login); one whose pages are down: `login` first;
     a full cog (max awake) refuses with 'full'; a capped one with 'tokens_out'
  L4 OWN LOGIN: saved sealed; the next wake hands the tool the OWN token and the row says own; removing it, shared again
  L5 METER: arun's turns become tokens (fresh + cached/10 + out); on the shared login past the cap: paused, reason
     tokens; turns spent on the own login are own_tokens, outside the cap
  L6 REAP: idle past IDLE_MIN → paused; paused past SHUTDOWN_HOURS → stopped; unvisited past EXPIRE_DAYS → removed
     (the tool's delete, the row gone); a super admin's company is never idle-paused or removed; a company whose
     services are not up → stopped. Only the owner's visits count: an agent's recent turn (a heartbeat) doesn't keep it
     awake, but a turn in progress holds the pause
  L7 REST: the agent-rest setting goes to the tool as arun's keep (minutes → seconds, 0 → forever), every company
  L8 MEMORY: the server's free memory is the limit: a wake is 'full' when the host can't hold COMPANY_MB more, or arun
     can't hold one more working agent; with no ceiling (MAX_AWAKE 0) memory alone decides; a company made while
     full is built and held paused ('full'); read_memory parses MemAvailable less the reserve and arun's cgroup
  L9 CONNECTIONS: a company is at_conn_limit exactly when Postgres refuses its login role's next connection, paused or
     awake; a parallel worker is not one; a role without a limit never is; no role in the registry, or none of that name,
     is unknown, never "not at it"; a tick names it with who holds them, and no query
Exit 0 · 1 · 77 (no database).
"""
import asyncio
import json
import os
import secrets
import socket
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "src"), str(REPO)]          # the root for _oracle_debris's devtools import

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate('test_cog_life', REPO, deps=('psycopg', 'nacl'), env=False)
from astryx.security.sqlguard.fixture import gate_db  # noqa: E402

fails = []
SHARED, OWN = "sk-ant-oat01-" + "s" * 40, "sk-ant-oat01-" + "o" * 40

ARUN_SQL = """
CREATE SCHEMA IF NOT EXISTS rt;
CREATE TABLE rt.agent (tenant text, name text, model text, pool text, stopped_at timestamptz, session_id text);
CREATE TABLE rt.proc (tenant text, pool text, started_at timestamptz);
CREATE TABLE rt.turn (tenant text, started_at timestamptz DEFAULT now(), tokens_in bigint DEFAULT 0,
                      tokens_cached bigint DEFAULT 0, tokens_out bigint DEFAULT 0,
                      ended_at timestamptz DEFAULT now(), lease_until timestamptz);
"""

TOOL = r'''#!/usr/bin/env python3
import json, os, sys
log, reg, running = os.environ["FX_LOG"], os.environ["FX_REG"], os.environ["FX_RUNNING"]
args = sys.argv[1:]
stdin = sys.stdin.read() if args[0] in ("create", "login") else ""
open(log, "a").write(json.dumps({"args": args, "stdin": stdin}) + "\n")
if args[0] == "create" and "fail" in args[4]:
    print("cog_add_org failed", file=sys.stderr); sys.exit(2)
if args[0] == "create":
    d = json.load(open(reg)); d["orgs"][args[1]] = {"ports": json.load(open(os.environ["FX_PORTS"]))}
    json.dump(d, open(reg, "w"))
if args[0] == "running":
    print(open(running).read())
print(args[0], args[1] if len(args) > 1 else "")
'''


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {str(detail)[:300]}"))
    if not ok:
        fails.append(name)


async def _const(v):
    return v


async def run(store: str, arun_dsn: str, t: Path):
    import psycopg
    from _oracle_debris import reap
    from psycopg.conninfo import make_conninfo
    from nacl.signing import SigningKey
    from astryx import cog_life, cogsettings, orgs

    log, reg, ports_f, running = t / "tool.log", t / "cog.json", t / "ports.json", t / "running"
    reg.write_text(json.dumps({"orgs": {}}))
    socks = [socket.socket() for _ in range(2)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
        s.listen(16)
    up = {"astryx-observatory-org": socks[0].getsockname()[1], "astryx-canvas": socks[1].getsockname()[1]}
    ports_f.write_text(json.dumps(up))
    running.write_text("")
    (t / "tool").write_text(TOOL)
    (t / "tool").chmod(0o755)
    os.environ.update(FX_LOG=str(log), FX_REG=str(reg), FX_PORTS=str(ports_f), FX_RUNNING=str(running),
                      ASTRYX_COG_REGISTRY=str(reg))
    cog_life.TOOL = [sys.executable, str(t / "tool")]
    calls = lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    conn = await psycopg.AsyncConnection.connect(store, autocommit=True)
    lock = asyncio.Lock()

    async def db(fn, *args):
        async with lock:
            return await fn(conn, *args)
    st = cogsettings.Settings({"CLAUDE_CODE_OAUTH_TOKEN": SHARED}, cogsettings.seal_key(SigningKey.generate()))
    await db(st.refresh, True)
    await db(st.put, {"ASTRYX_PLAYGROUND_MAX_AWAKE": 2, "ASTRYX_PLAYGROUND_TOKEN_CAP": 1000,
                      "ASTRYX_PLAYGROUND_WARM_S": 5}, None)
    life = cog_life.Life(db, st, arun_dsn)
    mem = {"host": 100_000, "agents": 100_000}      # plenty, unless an arm says otherwise (L8)
    life.memory = lambda: dict(mem)

    async def user(email):
        cur = await conn.execute("INSERT INTO users (email, pw) VALUES (%s, 'x') RETURNING id", (email,))
        return (await cur.fetchone())[0]

    async def settle(key):
        for _ in range(100):
            if key not in life.busy:
                return
            await asyncio.sleep(0.05)

    def pages(key, at):
        d = json.loads(reg.read_text())
        d["orgs"][key]["ports"] = at
        reg.write_text(json.dumps(d))

    async def wake_from_down(key):
        """Wake a company whose pages are down; they come up once the tool was told to start it."""
        pages(key, {"astryx-observatory-org": 1, "astryx-canvas": 1})
        n = len(calls())
        wake = asyncio.create_task(life.wake(await db(cog_life.of_key, key)))
        while not wake.done() and "start" not in [x["args"][0] for x in calls()[n:]]:
            await asyncio.sleep(0.05)
        pages(key, up)
        return await wake
    a_sql = lambda sql, *args: life.arun.q(sql, *args)

    print("L0 NOBODY")
    os.environ["FX_LOG"] = str(t / "nobody.jsonl")
    check("no company: a tick asks nothing of the root tool", await life.tick() == {} and not (t / "nobody.jsonl").exists())
    os.environ["FX_LOG"] = str(log)

    print("L1 CREATE")
    u1 = await user("ann@fx.test")
    row = await life.create(u1, "ann@fx.test", "Ann Lee")
    key = row["key"]
    check("a row at once: creating, its key u<uid>-xxxxx", row["state"] == "creating" and key.startswith(f"u{u1}-"), row)
    await asyncio.sleep(0.05)
    await settle(key)
    row = await db(cog_life.of_key, key)
    c = calls()
    check("the tool made it on the shared login; running", c and c[0]["args"][:2] == ["create", key]
          and c[0]["args"][4] == "ann-lee" and c[0]["stdin"] == SHARED and row["state"] == "running"
          and row["login"] == "shared", (c, row))
    again = await life.create(u1, "ann@fx.test")
    check("a second create: the same company", again["key"] == key)
    uf = await user("fail@fx.test")
    bad = await life.create(uf, "fail@fx.test")
    await asyncio.sleep(0.05)
    await settle(bad["key"])
    bad = await db(cog_life.of_key, bad["key"])
    check("a refused create: failed, the tool's words kept", bad["state"] == "failed" and "cog_add_org" in (bad["note"] or ""), bad)

    print("L2 STATE")
    await a_sql("INSERT INTO rt.agent VALUES (%s,'seed','opus','p1',NULL,'s1'), (%s,'memory','sonnet','p2',NULL,NULL),"
                " (%s,'scout','haiku','p3',NULL,'s3')", key, key, key)
    await a_sql("INSERT INTO rt.proc VALUES (%s,'p1',now() - interval '30 s'), (%s,'p2',now() - interval '30 s'),"
                " (%s,'p3',now() - interval '1 s')", key, key, key)
    s = await life.state(await db(cog_life.of_key, key))
    check("at their desks: a session AND a process WARM_S old (1 of 3)", s.get("agents") == 3 and s.get("live") == 1
          and s.get("awake") == 3 and [x["name"] for x in s["staff"]] == ["memory", "scout", "seed"]
          and s["pages"] is True, s)
    await a_sql("DELETE FROM rt.proc WHERE tenant = %s AND pool = 'p3'", key)
    s = await life.state(await db(cog_life.of_key, key))
    check("scout resting (no process): at its desk, not awake (2 of 3 live, 2 awake)", s.get("live") == 2
          and s.get("awake") == 2, s)
    await a_sql("INSERT INTO rt.proc VALUES (%s,'p3',now() - interval '1 s')", key)

    print("L3 WAKE")
    await life.pause(key, "idle")
    await a_sql("UPDATE rt.agent SET stopped_at = now() WHERE tenant = %s", key)
    n = len(calls())
    out = await life.wake(await db(cog_life.of_key, key))
    c = calls()[n:]
    check("paused, pages up: start only, no new login", out == "ok" and [x["args"][0] for x in c] == ["start"], c)
    check("...and running again", (await db(cog_life.of_key, key))["state"] == "running")
    await life.pause(key, "idle")
    n = len(calls())
    out = await wake_from_down(key)
    c = calls()[n:]
    check("pages down: login then start (waits for the pages)", out == "ok" and [x["args"][0] for x in c] == ["login", "start"]
          and c[0]["stdin"] == SHARED, c)
    u2, u3 = await user("bo@fx.test"), await user("cy@fx.test")
    k2 = (await life.create(u2, "bo@fx.test"))["key"]
    await asyncio.sleep(0.05)
    await settle(k2)
    k3 = (await life.create(u3, "cy@fx.test"))["key"]
    await asyncio.sleep(0.05)
    await settle(k3)
    await life.pause(k3, "idle")
    running.write_text(f"{key}\n{k2}\n{k3}\n")
    out = await life.wake(await db(cog_life.of_key, k3))
    check("two awake, max 2: 'full'", out == "full", out)
    await conn.execute("UPDATE org_life SET tokens = 1000 WHERE key = %s", (k3,))
    out = await life.wake(await db(cog_life.of_key, k3))
    check("past its cap on the shared login: 'tokens_out'", out == "tokens_out", out)

    print("L4 OWN LOGIN")
    await db(cog_life.save_login, k3, OWN, st)
    cur = await conn.execute("SELECT own_login::text FROM org_life WHERE key = %s", (k3,))
    check("saved sealed", OWN not in (await cur.fetchone())[0])
    await life.pause(k2, "owner")
    n = len(calls())
    out = await wake_from_down(k3)
    c = calls()[n:]
    row3 = await db(cog_life.of_key, k3)
    check("its own login: no cap; the tool got the OWN token; the row says own", out == "ok" and c[0]["args"][0] == "login"
          and c[0]["stdin"] == OWN and row3["login"] == "own", (out, c, row3))
    await db(cog_life.save_login, k3, None, st)
    check("removed: shared again", (await db(cog_life.of_key, k3))["login"] == "shared")

    print("L5 METER")
    await conn.execute("UPDATE org_life SET tokens = 0, own_tokens = 0, login = 'shared' WHERE key = %s", (key,))
    await a_sql("INSERT INTO rt.turn (tenant, tokens_in, tokens_cached, tokens_out) VALUES (%s, 600, 1000, 300)", key)
    running.write_text(f"{key}\n{k3}\n")
    check("playground mode is off here", st.get("ASTRYX_PLAYGROUND") is False)
    out = await life.tick()
    row = await db(cog_life.of_key, key)
    check("a tick meters and caps a company all the same", out.get("capped") == 1, out)
    check("tokens = fresh + cached/10 + out (1000): past the cap of 1000 → paused, tokens", row["tokens"] == 1000
          and row["state"] == "paused" and row["stop_reason"] == "tokens", row)
    await conn.execute("UPDATE org_life SET login = 'own', state = 'running' WHERE key = %s", (key,))
    await a_sql("INSERT INTO rt.turn (tenant, tokens_in) VALUES (%s, 500)", key)
    await life.meter()
    row = await db(cog_life.of_key, key)
    check("on its own login: the new 500 are own_tokens, and it keeps running", row["tokens"] == 1500
          and row["own_tokens"] == 500 and row["state"] == "running", row)

    print("L6 REAP")
    await conn.execute("UPDATE org_life SET login = 'shared', tokens = 0, own_tokens = 0, state = 'running', "
                       "last_seen = now() - interval '2 hours' WHERE key = %s", (key,))
    await a_sql("DELETE FROM rt.turn WHERE tenant = %s", key)
    await a_sql("INSERT INTO rt.turn (tenant, started_at, ended_at, lease_until) VALUES "
                "(%s, now() - interval '3 min', NULL, now() + interval '1 min')", key)
    running.write_text(f"{key}\n{k3}\n")
    await life.reap()
    check("idle, but a turn in progress: not paused", (await db(cog_life.of_key, key))["state"] == "running")
    await a_sql("UPDATE rt.turn SET ended_at = now(), started_at = now() - interval '1 min' WHERE tenant = %s", key)
    out = await life.reap()
    check("idle past 30 min, a heartbeat turn a minute ago: paused all the same",
          (await db(cog_life.of_key, key))["state"] == "paused" and out["paused"] >= 1, out)
    await conn.execute("UPDATE org_life SET last_seen = now() - interval '7 hours' WHERE key = %s", (key,))
    await life.reap()
    check("paused past 6 h: stopped", (await db(cog_life.of_key, key))["state"] == "stopped")
    await conn.execute("UPDATE org_life SET last_seen = now() - interval '8 days' WHERE key = %s", (key,))
    n = len(calls())
    await life.reap()
    check("unvisited past 7 days: removed (tool delete, row gone)", await db(cog_life.of_key, key) is None
          and any(x["args"] == ["delete", key] for x in calls()[n:]))
    await conn.execute("INSERT INTO cog_grants (uid, role) VALUES (%s, 'cog_admin')", (u3,))
    await conn.execute("UPDATE org_life SET state = 'running', last_seen = now() - interval '9 days' WHERE key = %s", (k3,))
    await life.reap()
    check("a super admin's company: never idle-paused or removed", (await db(cog_life.of_key, k3))["state"] == "running")
    running.write_text("")
    await life.reap()
    check("services not up: stopped", (await db(cog_life.of_key, k3))["state"] == "stopped")

    print("L7 REST")
    n = len(calls())
    await life.set_keep(20, gap_s=0)
    await life.set_keep(0, gap_s=0)
    got = [x["args"] for x in calls()[n:]]
    check("20 min → keep 1200; 0 → forever; to every company", ["keep", k3, "1200"] in got
          and ["keep", k3, "forever"] in got, got)
    check("keep_of", cog_life.keep_of(15) == "900" and cog_life.keep_of(0) == "forever" and cog_life.keep_of(None)
          == "forever")

    print("L8 MEMORY")
    await db(st.put, {"ASTRYX_PLAYGROUND_MAX_AWAKE": 0, "ASTRYX_PLAYGROUND_COMPANY_MB": 900,
                      "ASTRYX_PLAYGROUND_AGENT_MB": 600}, None)
    await conn.execute("UPDATE org_life SET state = 'paused', last_seen = now() WHERE key = %s", (k3,))
    mem.update(host=800, agents=4000)
    check("the host can't hold a company: 'full'", await life.wake(await db(cog_life.of_key, k3)) == "full")
    mem.update(host=4000, agents=500)
    check("arun can't hold one more working agent: 'full'", await life.wake(await db(cog_life.of_key, k3)) == "full")
    mem.update(host=4000, agents=4000)
    check("room in both, no ceiling: it wakes", await life.wake(await db(cog_life.of_key, k3)) == "ok"
          and (await db(cog_life.of_key, k3))["state"] == "running")
    free = await life.arun.free_connections([])
    cur = await conn.execute("SELECT current_setting('max_connections')::int")
    check("free_connections: read from the server, under its max", isinstance(free, int) and 0 < free < (await cur.fetchone())[0], free)
    real = life.arun.free_connections
    check("...each awake company's whole share is taken off it, used or not", free - await real([None, None])
          in range(2 * orgs.ORG_CONNECTIONS - 20, 2 * orgs.ORG_CONNECTIONS + 21), (free, await real([None, None])))
    me = (await (await conn.execute("SELECT current_user")).fetchone())[0]
    check("...and what it holds now isn't taken off twice: its own role's sessions are left out",
          await real([me]) > await real([None]), (await real([me]), await real([None])))
    asked = []
    life.arun.free_connections = lambda awake: (asked.append(len(awake)), _const(room))[1]
    room = orgs.ORG_CONNECTIONS - 1
    await conn.execute("UPDATE org_life SET state = 'paused' WHERE key = %s", (k3,))
    check("the database server can't hold one org's connections: 'full'",
          await life.wake(await db(cog_life.of_key, k3)) == "full")
    room = orgs.ORG_CONNECTIONS * 2
    check("...and with its share free it wakes", await life.wake(await db(cog_life.of_key, k3)) == "ok")
    check("capacity: the connections are the tightest, so 2 more", (await life.capacity())["more"] == 2, await life.capacity())
    n = len(await db(cog_life.awake_keys))
    asked.clear()
    life.busy.add("u9-being")
    await life.free()
    await life.free(but="u9-being")
    life.busy.discard("u9-being")
    check("one being woken now has its share already, except when it is the one asking", asked == [n + 1, n], (n, asked))
    room = 100_000
    gone = cog_life.Arun("host=127.0.0.1 port=1 dbname=x user=x connect_timeout=2")
    check("a server that takes no connection has no room (0); none configured is no limit (None)",
          await gone.free_connections([]) == 0 and await cog_life.Arun("").free_connections([]) is None)
    cap = await life.capacity()
    check("capacity: about min(4000//900, 4000//600) = 4 more", cap["more"] == 4 and cap["fits"] is True, cap)
    mem.update(host=100, agents=100)
    u4 = await user("full@fx.test")
    r4 = await life.create(u4, "full@fx.test")
    await asyncio.sleep(0.05)
    await settle(r4["key"])
    r4 = await db(cog_life.of_key, r4["key"])
    check("made while full: built, then held paused ('full')", r4["state"] == "paused" and r4["stop_reason"] == "full", r4)
    mem.update(host=4000, agents=4000)
    check("...and wakes once there's room", await life.wake(r4) == "ok")
    two = [k3, r4["key"]]
    for k in two:
        await conn.execute("UPDATE org_life SET state = 'paused' WHERE key = %s", (k,))
    others = len(await db(cog_life.awake_keys))

    async def one_share(awake):                          # the server has room for the others and ONE more
        await asyncio.sleep(0.01)
        return (others + 1 - len(awake)) * orgs.ORG_CONNECTIONS
    was, life.arun.free_connections = life.arun.free_connections, one_share
    got = await asyncio.gather(*[life.wake(await db(cog_life.of_key, k)) for k in two])
    check("two woken at once with one share left: never both", got.count("ok") <= 1 and set(got) <= {"ok", "full"}, got)
    for k in two:
        await conn.execute("UPDATE org_life SET state = 'paused' WHERE key = %s", (k,))
    others = len(await db(cog_life.awake_keys))
    check("...nothing stays busy after it, and one alone gets that share", not life.busy
          and await life.wake(await db(cog_life.of_key, k3)) == "ok", life.busy)
    life.arun.free_connections = was
    mi, cg = t / "meminfo", t / "cg"
    cg.mkdir()
    mi.write_text("MemTotal:  8000000 kB\nMemAvailable:    6291456 kB\n")
    (cg / "memory.max").write_text("5368709120\n")
    (cg / "memory.current").write_text("1073741824\n")
    got = cog_life.read_memory(1024, str(mi), str(cg))
    check("read_memory: 6144 MB less 1024 reserve; arun 5120 cap less 1024 used", got == {"host": 5120, "agents": 4096}, got)
    (cg / "memory.max").write_text("max\n")
    check("arun with no cap: agents None (no limit)", cog_life.read_memory(0, str(mi), str(cg))["agents"] is None)
    check("unreadable: both None (no limit, never a false full)",
          cog_life.read_memory(0, str(t / "no"), str(t / "no")) == {"host": None, "agents": None})

    print("L9 CONNECTIONS")
    role, reader, pw = f"astryx_fx_conn_{os.getpid()}", f"astryx_fx_reader_{os.getpid()}", secrets.token_hex(8)
    admin = psycopg.connect(arun_dsn, autocommit=True)
    reap(admin)
    dbname = (await a_sql("SELECT current_database()"))[0][0]
    entry = json.loads(reg.read_text())

    def registered(name):
        entry["orgs"].setdefault(k3, {})["role"] = name
        reg.write_text(json.dumps(entry))

    async def limit():
        return (await life.state(await db(cog_life.of_key, k3))).get("at_conn_limit")

    async def login():
        return await psycopg.AsyncConnection.connect(make_conninfo(arun_dsn, user=role, password=pw,
                                                                   application_name="fx-service"), autocommit=True)

    async def refused():
        try:
            held.append(await login())
            return False
        except psycopg.OperationalError as e:
            return "too many connections" in str(e)
    held = []
    admin.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{pw}' CONNECTION LIMIT 3")
    admin.execute(f"CREATE ROLE {reader} LOGIN PASSWORD '{pw}'")
    try:
        admin.execute(f"GRANT CONNECT ON DATABASE {dbname} TO {role}, {reader}")
        await conn.execute("UPDATE org_life SET state = 'paused' WHERE key = %s", (k3,))
        registered(None)
        check("no role in the registry: unknown", await limit() is None, await limit())
        registered(role + "_typo")
        check("no role of that name: unknown, never 'not at it'", await limit() is None, await limit())
        registered(role)
        held += [await login(), await login()]
        await held[0].execute("SET debug_parallel_query = on")
        slow = asyncio.create_task(held[0].execute("SELECT pg_sleep(30)"))
        for _ in range(200):
            seen = (await a_sql("SELECT count(*) FROM pg_stat_activity WHERE usename = %s", role))[0][0]
            if seen == 3:
                break
            await asyncio.sleep(0.05)
        check("two sessions and a parallel worker, limit 3: not at it", seen == 3 and await limit() is False, (seen, await limit()))
        check("...and Postgres takes the third", not await refused())
        check("three sessions: at it, though the company is paused", await limit() is True, await limit())
        check("...and Postgres refuses the next", await refused())
        plain = cog_life.Arun(make_conninfo(arun_dsn, user=reader, password=pw))
        check("a reader without monitoring rights sees it too", await plain.at_conn_limit(role) is True)
        await plain.conn.close()
        line = (await life.tick()).get("at_conn_limit")
        check("a tick names the company and who holds them, by name and state", len(line or []) == 1 and line[0].startswith(k3)
              and "2 'fx-service' idle" in line[0] and "'fx-service' active" in line[0] and "oldest transaction" in line[0], line)
        check("...and no query of theirs", "pg_sleep" not in str(line), line)
        check("...and nobody holds a role that isn't there", await life.arun.holders(role + "_typo") == "")
        admin.execute(f"ALTER ROLE {role} CONNECTION LIMIT -1")
        check("a role without a limit is never at it", await limit() is False, await limit())
        check("...so a tick names nobody", (await life.tick()).get("at_conn_limit") == [])
        await held[0].cancel_safe()
        await asyncio.gather(slow, return_exceptions=True)
        was, life.arun = life.arun, gone
        check("arun unreachable: nothing is said of it", await limit() is None and await life.crowded() == [])
        life.arun = was
    finally:
        for c in held:
            await c.close()
        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = ANY(%s)", ([role, reader],))
        admin.execute(f"DROP OWNED BY {role}, {reader}")
        admin.execute(f"DROP ROLE {role}, {reader}")
        admin.close()
    await conn.close()
    for s in socks:
        s.close()


def main() -> int:
    cog_sql = (REPO / "src" / "astryx" / "sql" / "cog_schema.sql").read_text()
    with gate_db("test_cog_life", fails, extra=(cog_sql,)) as store, gate_db("test_cog_life", fails, extra=(ARUN_SQL,)) as arun:
        with tempfile.TemporaryDirectory(prefix="astryx-life-") as t:
            asyncio.run(run(store["dsn"], arun["dsn"], Path(t)))
    print(f"\n{'ALL PASS' if not fails else f'FAILED ({len(fails)})'}: playground companies")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
