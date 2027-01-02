#!/usr/bin/env python3
"""A cog's companies in PLAYGROUND MODE (ASTRYX_PLAYGROUND in the cog's .env, src/astryx/cogsettings.py):
each account gets its own company at sign-up, idle companies are paused, long-paused ones shut down, unvisited ones
removed, and the free token allowance is metered.

    venv/bin/python src/astryx/cog_life.py tick       meter + reap, once (astryx-cog-life.timer runs it every minute)

A company is an org of the cog (devtools/cog_add_org.py's shape) whose agents run on arun as tenant <key>. Everything
that needs root goes through the root tool, /usr/local/sbin/astryx-org (devtools/cog/astryx-org), by one sudoers line:
create, login, start (also wakes a paused one), pause, stop, delete. The store's `org_life` row is this module's
record of each: its owner, state, why it stopped, when it was last seen, and its tokens.

  creating  the root tool is making it                      running  awake (agents on arun, pages up)
  paused    agents held down on arun, pages still up        stopped  its services down too (waking takes longer)
  failed    the root tool refused (`note` says why)

Waking a paused company is one UPDATE on arun (about a second; its agents warm in ~15 s). arun's database is the cog
.env's ASTRYX_ARUN_DSN (read-only use: agents, processes, turns), never an org's.
"""
from __future__ import annotations

if not __package__:  # run by path: the checkout's src/ goes first on sys.path so `astryx` resolves
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))

import asyncio
import json
import os
import re
import secrets
import shlex
import string
import sys
import tempfile
from pathlib import Path

from astryx import orgs

# the root tool's command line (a test names a stand-in, without sudo)
TOOL = shlex.split(os.environ.get("ASTRYX_ORG_TOOL", "sudo -n /usr/local/sbin/astryx-org"))
BUDGET = 50_000_000          # the spawn gate's ASTRYX_ORG_BUDGET_TOKENS (runtime_env.budget_gate); the cap is ours
CREATE_S = 13                # what a new company's progress bar assumes (measured: 12 s)
STATES = ("creating", "running", "paused", "stopped", "failed")


class LifeError(RuntimeError):
    pass


# ---------------------------------------------------------------- the root tool
async def _run(*args: str, timeout: float = 300, stdin: str | None = None) -> str:
    p = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL)
    try:
        out, err = await asyncio.wait_for(p.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise LifeError(f"{' '.join(args[:4])} timed out")
    if p.returncode:
        raise LifeError(err.decode(errors="replace").strip()[-400:] or f"exit {p.returncode}")
    return out.decode()


def tool(*args: str, stdin: str | None = None, timeout: float = 300):
    return _run(*TOOL, *args, stdin=stdin, timeout=timeout)


def new_key(uid: int) -> str:
    return f"u{uid}-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(5))


def org_name(email: str, name: str | None = None) -> str:
    """The company's federation name (ASTRYX_ORG, what its pages call it): the person's name as a slug, else the
    email's local part. The root tool adds -2, -3 on a clash."""
    for raw in (name, email.split("@")[0]):
        slug = re.sub(r"[^a-z0-9]+", "-", (raw or "").lower()).strip("-")[:40].strip("-")
        if len(slug) >= 2 and slug[0].isalnum():
            return slug
    return "company"


LOGIN_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,400}")


# ---------------------------------------------------------------- the registry and arun
def _registry() -> dict:
    try:
        return json.loads(orgs.path().read_text())
    except (OSError, ValueError):
        return {}


def ports(key: str) -> dict:
    return (_registry().get("orgs", {}).get(key) or {}).get("ports", {})


async def _listening(port) -> bool:
    if not port:
        return False
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", int(port)), 2)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def pages_up(key: str) -> bool:
    """Its observatory and canvas answer: the chat can open (its agents may still be warming)."""
    p = ports(key)
    return await _listening(p.get("astryx-observatory-org")) and await _listening(p.get("astryx-canvas"))


async def wait_pages(key: str, timeout: float = 40) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if await pages_up(key):
            return True
        await asyncio.sleep(0.5)
    return False


async def running_keys() -> set[str]:
    """The companies whose services are up (the root tool's `running`: systemd's word)."""
    return {w for w in (await tool("running", timeout=15)).split() if w}


class Arun:
    """arun's database (ASTRYX_ARUN_DSN): its agents, their processes and turns. One connection, reconnected."""

    def __init__(self, dsn: str):
        self.dsn, self.conn, self.lock = dsn, None, asyncio.Lock()

    async def q(self, sql: str, *args):
        import psycopg
        if not self.dsn:
            raise LifeError("no ASTRYX_ARUN_DSN in the cog .env")
        async with self.lock:
            for attempt in (0, 1):
                try:
                    if self.conn is None or self.conn.closed:
                        self.conn = await psycopg.AsyncConnection.connect(self.dsn, autocommit=True)
                    cur = await self.conn.execute(sql, args)
                    return await cur.fetchall() if cur.description else []
                except psycopg.OperationalError:
                    self.conn = None
                    if attempt:
                        raise

    async def warm(self, key: str, warm_s: float) -> dict:
        """{agents, live, awake, stopped}: its agents on arun; how many are at their desks (`live`: not held down and
        not mid-arrival); how many hold a process (`awake`); whether all are held down. A resting agent (no process:
        its idle one let go, ASTRYX_AGENT_SLEEP_MIN) is at its desk: its next message wakes it on its session in
        seconds. One with a process is arriving until it has a session (a NEW one's id is written only when its warm
        finishes) and the process is warm_s old (arun records no "warm" moment; a woken one resumes its session)."""
        rows = await self.q(
            "SELECT a.stopped_at IS NOT NULL, a.session_id IS NOT NULL, extract(epoch FROM now() - p.started_at)"
            " FROM rt.agent a LEFT JOIN (SELECT pool, min(started_at) AS started_at FROM rt.proc WHERE tenant = %s"
            " GROUP BY pool) p ON p.pool = a.pool WHERE a.tenant = %s", key, key)
        n = len(rows)
        live = sum(1 for down, sess, age in rows if not down and (age is None or (sess and float(age) >= warm_s)))
        awake = sum(1 for down, _, age in rows if not down and age is not None)
        return {"agents": n, "live": live, "awake": awake, "stopped": n > 0 and all(r[0] for r in rows)}

    async def staff(self, key: str) -> list[dict]:
        return [{"name": r[0], "model": r[1]} for r in
                await self.q("SELECT name, model FROM rt.agent WHERE tenant = %s ORDER BY name", key)]

    async def usage(self, key: str) -> int:
        """Billable tokens so far: fresh + cached/10 + out (what a cached token costs, roughly)."""
        r = await self.q("SELECT coalesce(sum(tokens_in), 0), coalesce(sum(tokens_cached), 0),"
                         " coalesce(sum(tokens_out), 0) FROM rt.turn WHERE tenant = %s", key)
        i, c, o = (int(x) for x in r[0])
        return i + c // 10 + o

    async def free_connections(self, awake: list[str | None]) -> int | None:
        """What this database server (the orgs' databases are on it too) has left to promise: its slots, less what anyone
        else holds now, less a whole share (orgs.ORG_CONNECTIONS) for every company in `awake`, which at rest holds a
        few and may grow to all of it. `awake` is their login roles; one without a role counts twice, the careful way.
        None with no server configured. A server that takes no connection has no room: 0, never "can't tell"."""
        import psycopg
        if not self.dsn:
            return None
        try:
            left = (await self.q(
                "SELECT (SELECT sum(CASE name WHEN 'max_connections' THEN setting::int ELSE -setting::int END)"
                " FROM pg_settings WHERE name IN ('max_connections', 'superuser_reserved_connections', 'reserved_connections'))"
                " - (SELECT count(*) FROM pg_stat_activity WHERE datid IS NOT NULL AND usename <> ALL(%s::text[]))",
                [r for r in awake if r]))[0][0]
        except psycopg.OperationalError:
            return 0
        return int(left) - len(awake) * orgs.ORG_CONNECTIONS

    async def at_conn_limit(self, role: str | None) -> bool | None:
        """Login role `role` holds all the connections it may (its CONNECTION LIMIT, devtools/cog_roles.py): Postgres
        refuses its next one, until some close. Asked from here because a refused process can't say so itself. A reading
        of this moment: a short spike between two looks is missed, and nobody is woken by it. None: no such role.
        Parallel workers don't count towards the limit (measured on 18.6); a reader without pg_read_all_stats sees no
        backend_type and counts them too."""
        r = await self.q(
            "SELECT r.rolconnlimit >= 0 AND r.rolconnlimit <= (SELECT count(*) FROM pg_stat_activity a"
            " WHERE a.usename = r.rolname AND a.backend_type IS DISTINCT FROM 'parallel worker')"
            " FROM pg_roles r WHERE r.rolname = %s", role)
        return r[0][0] if r else None

    async def holders(self, role: str) -> str:
        """Who holds its connections: how many by name and state, and the oldest open transaction's age. Never a query:
        that is the company's data, and this goes to the server owner's journal. A name is quoted: the company chose it.
        States and ages need pg_read_all_stats: without it Postgres hides them, and each line says 'state hidden'
        (measured on 18.6). Not yet tried with a real cog's arun role."""
        rows = await self.q(
            "SELECT coalesce(nullif(application_name, ''), 'unnamed'), coalesce(state, 'state hidden'), count(*),"
            " extract(epoch FROM now() - min(xact_start))::int FROM pg_stat_activity WHERE usename = %s"
            " GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2", role)
        ages = [r[3] for r in rows if r[3] is not None]
        return "; ".join([f"{n} {name!r} {state}" for name, state, n, _ in rows]
                         + ([f"oldest transaction {max(ages)} s"] if ages else []))

    async def turning(self, key: str) -> bool:
        """An agent of it is mid-turn now (a lease still held)."""
        return bool((await self.q("SELECT count(*) FROM rt.turn WHERE tenant = %s AND ended_at IS NULL"
                                  " AND lease_until > now()", key))[0][0])


# ---------------------------------------------------------------- the record (the cog store's org_life)
COLS = ("key", "uid", "name", "state", "stop_reason", "note", "created", "last_seen", "boot_at", "boot_kind", "tokens",
        "own_tokens", "token_cap", "login")


def _row(r) -> dict | None:
    return dict(zip(COLS, r)) if r else None


async def of_user(conn, uid: int) -> dict | None:
    cur = await conn.execute(f"SELECT {', '.join(COLS)} FROM org_life WHERE uid = %s", (uid,))
    return _row(await cur.fetchone())


async def of_key(conn, key: str) -> dict | None:
    cur = await conn.execute(f"SELECT {', '.join(COLS)} FROM org_life WHERE key = %s", (key,))
    return _row(await cur.fetchone())


async def every(conn) -> list[dict]:
    cur = await conn.execute(f"SELECT {', '.join('l.' + c for c in COLS)}, u.email, "
                             "EXISTS (SELECT 1 FROM cog_grants g WHERE g.uid = l.uid) "
                             "FROM org_life l JOIN users u ON u.id = l.uid ORDER BY l.created DESC")
    return [{**_row(r[:len(COLS)]), "email": r[len(COLS)], "cog_admin": r[len(COLS) + 1]} for r in await cur.fetchall()]


async def set_state(conn, key: str, state: str, reason: str | None = None, more: dict | None = None) -> None:
    sets, args = ["state = %s", "stop_reason = %s"], [state, reason]
    for k, v in (more or {}).items():
        if k not in COLS:
            raise ValueError(k)
        sets.append(f"{k} = %s")
        args.append(v)
    await conn.execute(f"UPDATE org_life SET {', '.join(sets)} WHERE key = %s", (*args, key))


async def seen(conn, key: str) -> None:
    await conn.execute("UPDATE org_life SET last_seen = now() WHERE key = %s", (key,))


async def awake_keys(conn) -> set[str]:
    cur = await conn.execute("SELECT key FROM org_life WHERE state IN ('creating', 'running')")
    return {r[0] for r in await cur.fetchall()}


async def own_login(conn, key: str, settings) -> str | None:
    cur = await conn.execute("SELECT own_login FROM org_life WHERE key = %s", (key,))
    r = await cur.fetchone()
    return settings.unseal(r[0]) if r and r[0] else None


async def save_login(conn, key: str, token: str | None, settings) -> None:
    cell = settings.seal(token) if token else None
    await conn.execute("UPDATE org_life SET own_login = %s::jsonb, login = %s WHERE key = %s",
                       (cell, "own" if token else "shared", key))


# ---------------------------------------------------------------- the acts
class Life:
    """What the front (and the tick) does to companies. `db(fn, *args)` runs fn on the cog store (the front's)."""

    def __init__(self, db, settings, arun_dsn: str):
        self.db, self.st, self.arun = db, settings, Arun(arun_dsn)
        self.busy: set[str] = set()          # keys with a create/wake/delete in flight (one at a time each)

    def cap(self, row: dict) -> int:
        return int(row["token_cap"]) if row.get("token_cap") is not None else self.st.get("ASTRYX_PLAYGROUND_TOKEN_CAP")

    def tokens_out(self, row: dict) -> bool:
        cap = self.cap(row)
        return row["login"] == "shared" and cap > 0 and int(row["tokens"]) - int(row["own_tokens"]) >= cap

    async def login_for(self, row: dict) -> tuple[str, str]:
        """(the token it runs on, 'own' | 'shared')."""
        own = await self.db(own_login, row["key"], self.st)
        if own:
            return own, "own"
        shared = self.st.get("CLAUDE_CODE_OAUTH_TOKEN")
        if not shared:
            raise LifeError("no Claude login: the super admin sets the shared one (Site settings → Connections)")
        return shared, "shared"

    def memory(self) -> dict:
        """What the server can hold now, in MB: `host` = MemAvailable less the reserve; `agents` = room under arun's own
        memory cap (None when its unit has none or it can't be read). Read fresh each time: agents rest when idle."""
        return read_memory(self.st.get("ASTRYX_PLAYGROUND_RESERVE_MB"))

    def role(self, key: str) -> str | None:
        """Its login role on the database server, as the registry has it."""
        return (_registry().get("orgs", {}).get(key) or {}).get("role")

    async def free(self, but: str = "") -> dict:
        """What the server has left for companies: memory(), and the database server's `connections` nobody was promised.
        One being woken now (`busy`) has its share already; `but` is the one this is asked for."""
        awake = (await self.db(awake_keys) | self.busy) - {but}
        return {**self.memory(), "connections": await self.arun.free_connections([self.role(k) for k in awake])}

    def more(self, free: dict) -> int | None:
        """How many more companies `free` holds: each needs COMPANY_MB of the host, AGENT_MB under arun's cap (one warm
        agent) and its share of connections. None when nothing was readable (no limit from it)."""
        need = {"host": self.st.get("ASTRYX_PLAYGROUND_COMPANY_MB"), "agents": self.st.get("ASTRYX_PLAYGROUND_AGENT_MB"),
                "connections": orgs.ORG_CONNECTIONS}
        holds = [free[k] // n for k, n in need.items() if free.get(k) is not None]
        return max(0, min(holds)) if holds else None

    async def fits(self, but: str = "") -> bool:
        return self.more(await self.free(but)) != 0

    async def _room_now(self, key: str) -> bool:
        ceiling = self.st.get("ASTRYX_PLAYGROUND_MAX_AWAKE")
        if ceiling and len(await self.db(awake_keys)) >= ceiling:
            return False
        return await self.fits(key)

    async def room(self, key: str) -> bool:
        """Company `key` may wake: the server holds one more (and the optional ceiling isn't reached), after
        reaping the idle when it doesn't, so a full cog frees one."""
        if await self._room_now(key):
            return True
        await self.reap()
        return await self._room_now(key)

    async def capacity(self) -> dict:
        """For the super admin's page: what is free now and about how many more companies it holds."""
        free = await self.free()
        more = self.more(free)
        return {**free, "more": more, "fits": more != 0}

    async def create(self, uid: int, email: str, name: str | None = None, mission: str = "") -> dict:
        """The account's company: its row now (state creating), the root tool in the background."""
        row = await self.db(of_user, uid)
        if row and row["state"] != "failed":
            return row
        if row:
            await self.db(_drop_row, row["key"])
        key = new_key(uid)
        oname = org_name(email, name)
        await self.db(_insert, key, uid, oname)
        asyncio.get_running_loop().create_task(self._build(key, email, oname, mission))
        return await self.db(of_key, key)

    async def _build(self, key: str, email: str, oname: str, mission: str) -> None:
        self.busy.add(key)
        mfile = None
        try:
            token, used = await self.login_for({"key": key})
            if mission:
                with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
                    f.write(mission[:2000] + "\n")
                    mfile = f.name
                os.chmod(mfile, 0o644)
            model = str(self.st.get("ASTRYX_DEFAULT_MODEL") or "")
            full = not await self.fits(key)       # a new company needs the room a woken one does (no reap here:
                                                  # building one never pauses another; the minute's tick reaps)
            await tool("create", key, email, str(BUDGET), oname, mfile or "", model,
                       keep_of(self.st.get("ASTRYX_AGENT_SLEEP_MIN")), stdin=token)
            await self.db(set_state, key, "running", None, {"boot_at": _now(), "boot_kind": "fresh", "login": used})
            if full:                            # built, held down until there's room: its page wakes it then
                await self.pause(key, "full")
        except Exception as e:  # noqa: BLE001 — named on the row and in the journal; the person can try again
            print(f"cog_life: creating {key} failed: {e}", file=sys.stderr)
            await self.db(set_state, key, "failed", "create", {"note": str(e)[-300:]})
        finally:
            self.busy.discard(key)
            if mfile:
                os.unlink(mfile)

    async def pause(self, key: str, reason: str) -> None:
        await tool("pause", key, timeout=30)
        await self.db(set_state, key, "paused", reason)

    async def shutdown(self, key: str, reason: str) -> None:
        await tool("stop", key, timeout=120)
        await self.db(set_state, key, "stopped", reason)

    async def wake(self, row: dict) -> str:
        """Running again: 'ok', or why not ('tokens_out', 'full', 'busy'). A paused company's pages are up, so this is
        one UPDATE on arun; a stopped one starts its services and waits for its pages."""
        key = row["key"]
        if key in self.busy:
            return "busy"
        self.busy.add(key)                       # before anything is awaited: two wakes at once each see the other's share
        try:
            if row["state"] == "running" and await pages_up(key):
                await self.db(seen, key)
                return "ok"
            if self.tokens_out(row):
                return "tokens_out"
            if row["state"] != "running" and not await self.room(key):
                return "full"
            token, used = await self.login_for(row)
            up = await pages_up(key)
            if not up or used != row["login"]:
                await tool("login", key, stdin=token)
            await tool("start", key)
            await self.db(set_state, key, "running", None, {"boot_at": _now(), "boot_kind": "resume", "login": used})
            await self.db(seen, key)
            if not up:
                await wait_pages(key)
        finally:
            self.busy.discard(key)
        return "ok"

    async def set_model(self, model: str, gap_s: float = 10) -> None:
        """The super admin's default model, onto every company in turn. Each running one restarts its arun bridge (its
        agents re-warm on the model); `gap_s` apart, so arun never holds two sets of one company's processes at once."""
        await self._each("model", model, gap_s)

    async def set_keep(self, minutes: int, gap_s: float = 10) -> None:
        """The super admin's agent rest (ASTRYX_AGENT_SLEEP_MIN), onto every company in turn, as set_model."""
        await self._each("keep", keep_of(minutes), gap_s)

    async def _each(self, cmd: str, value: str, gap_s: float) -> None:
        for r in await self.db(every):
            if r["state"] in ("creating", "failed"):
                continue
            try:
                await tool(cmd, r["key"], value, timeout=120)
            except LifeError as e:
                print(f"cog_life: {cmd} {r['key']}: {e}", file=sys.stderr)
            await asyncio.sleep(gap_s)

    async def remove(self, key: str) -> None:
        self.busy.add(key)
        try:
            await tool("delete", key, timeout=300)          # not-sql: astryx-org's verb
            await self.db(_drop_row, key)
        finally:
            self.busy.discard(key)

    async def state(self, row: dict) -> dict:
        """What the chat's tips modal and the account menu show."""
        key = row["key"]
        d = {"key": key, "name": row["name"], "state": row["state"], "stop_reason": row["stop_reason"],
             "idle_min": self.st.get("ASTRYX_PLAYGROUND_IDLE_MIN"), "login": row["login"],
             "tokens": max(0, int(row["tokens"]) - int(row["own_tokens"])), "cap": self.cap(row),
             "tokens_out": self.tokens_out(row)}
        if row["state"] == "creating":
            age = (_now() - row["created"]).total_seconds()
            d["pct"] = min(95, int(100 * age / CREATE_S))
            return d
        if row["state"] == "failed":
            d["note"] = row["note"]
            return d
        try:
            d.update(await self.arun.warm(key, self.st.get("ASTRYX_PLAYGROUND_WARM_S")))
            d["staff"] = await self.arun.staff(key)
            d["at_conn_limit"] = await self.arun.at_conn_limit(self.role(key))
        except Exception as e:  # noqa: BLE001 — arun unreachable: the state alone
            print(f"cog_life: arun: {type(e).__name__}", file=sys.stderr)
        d["pages"] = await pages_up(key)
        return d

    # ------------------------------------------------------------ the tick (astryx-cog-life.timer)
    async def tick(self) -> dict:
        """meter and reap, for as long as there is a company: what lets new ones in never decides who watches these."""
        if not await self.db(every):
            return {}
        return {"capped": await self.meter(), **await self.reap(), "at_conn_limit": await self.crowded()}

    async def meter(self) -> int:
        """Each company's tokens from arun; pause those on the shared login past their cap. The count paused."""
        n = 0
        for row in await self.db(every):
            if row["state"] in ("creating", "failed"):
                continue
            try:
                used = await self.arun.usage(row["key"])
            except Exception:  # noqa: BLE001
                continue
            own = int(row["own_tokens"]) + (used - int(row["tokens"]) if row["login"] == "own" else 0)
            await self.db(_tokens, row["key"], used, max(0, min(own, used)))
            row.update(tokens=used, own_tokens=own)
            if row["state"] == "running" and self.tokens_out(row):
                try:
                    await self.pause(row["key"], "tokens")
                    n += 1
                except LifeError as e:
                    print(f"cog_life: pausing {row['key']} at its cap: {e}", file=sys.stderr)
        return n

    async def crowded(self) -> list[str]:
        """The companies at their connection limit, each with who holds them: only while it lasts can that be seen."""
        out = []
        for row in await self.db(every):
            role = self.role(row["key"])
            try:
                if await self.arun.at_conn_limit(role):
                    out.append(f"{row['key']} ({await self.arun.holders(role)})")
            except Exception:  # noqa: BLE001 — arun unreachable: unknown, so not named
                continue
        return out

    async def _turning(self, key: str) -> bool:
        try:
            return await self.arun.turning(key)
        except Exception:  # noqa: BLE001 — arun unreachable: never pause blind
            return True

    async def reap(self) -> dict:
        """Idle running → paused; paused past SHUTDOWN_HOURS → stopped; unvisited past EXPIRE_DAYS → removed (never a
        super admin's); one whose services died → stopped. Activity is the owner's (a visit or a message: last_seen); the
        agents' own turns are not (a heartbeat every 30 min would keep it awake for ever), but none pauses mid-turn."""
        idle, hours, days = (self.st.get(k) for k in ("ASTRYX_PLAYGROUND_IDLE_MIN", "ASTRYX_PLAYGROUND_SHUTDOWN_HOURS",
                                                         "ASTRYX_PLAYGROUND_EXPIRE_DAYS"))
        out = {"paused": 0, "stopped": 0, "removed": 0}
        try:
            up = await running_keys()
        except LifeError:
            return out
        now = _now()
        for row in await self.db(every):
            key = row["key"]
            if key in self.busy or row["state"] in ("creating", "failed"):
                continue
            quiet = (now - (row["last_seen"] or row["created"])).total_seconds()
            try:
                if days and not row["cog_admin"] and quiet > days * 86400:
                    await self.remove(key)
                    out["removed"] += 1
                elif row["state"] in ("running", "paused") and key not in up:
                    await self.db(set_state, key, "stopped", row["stop_reason"] or "died")
                    out["stopped"] += 1
                elif row["state"] == "running" and not row["cog_admin"] and quiet > idle * 60 \
                        and not await self._turning(key):
                    await self.pause(key, "idle")
                    out["paused"] += 1
                elif row["state"] == "paused" and quiet > hours * 3600:
                    await self.shutdown(key, row["stop_reason"] or "idle")
                    out["stopped"] += 1
            except LifeError as e:
                print(f"cog_life: reaping {key}: {e}", file=sys.stderr)
        return out


ARUN_UNIT = os.environ.get("ASTRYX_ARUN_UNIT", "arun.service")


def _mb(path: str) -> int | None:
    try:
        v = Path(path).read_text().strip()
    except OSError:
        return None
    return int(v) // 1048576 if v.isdigit() else None


def read_memory(reserve_mb: int, meminfo: str = "/proc/meminfo",
                cgroup: str = f"/sys/fs/cgroup/system.slice/{ARUN_UNIT}") -> dict:
    """Pure but for its two reads (both paths injectable for a test). Unreadable reads are None: no limit from them."""
    host = None
    try:
        for line in Path(meminfo).read_text().splitlines():
            if line.startswith("MemAvailable:"):
                host = int(line.split()[1]) // 1024 - int(reserve_mb or 0)
                break
    except (OSError, ValueError, IndexError):
        host = None
    cap, used = _mb(f"{cgroup}/memory.max"), _mb(f"{cgroup}/memory.current")   # memory.max "max": no cap → None
    return {"host": host, "agents": cap - used if cap is not None and used is not None else None}


def keep_of(minutes) -> str:
    """An agent-rest setting (minutes, 0 = never) as a resident's arun keep (arun.py RESIDENT_KEEP)."""
    m = int(minutes or 0)
    return str(m * 60) if m > 0 else "forever"


def _now():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc)


async def _insert(conn, key: str, uid: int, name: str) -> None:
    await conn.execute("INSERT INTO org_life (key, uid, name) VALUES (%s, %s, %s)", (key, uid, name))


async def _drop_row(conn, key: str) -> None:
    await conn.execute("DELETE FROM org_life WHERE key = %s", (key,))


async def _tokens(conn, key: str, used: int, own: int) -> None:
    await conn.execute("UPDATE org_life SET tokens = %s, own_tokens = %s, tokens_at = now() WHERE key = %s",
                       (used, own, key))


# ---------------------------------------------------------------- the CLI (the timer)
async def _tick() -> int:
    import psycopg
    from astryx import cogsettings, config
    from astryx.security import identity
    c = orgs.cog()
    if not c:
        print("cog_life: this host has no cog", file=sys.stderr)
        return 1
    env = config.read_env(Path(c["home"]) / ".env")
    st = cogsettings.Settings(env, cogsettings.seal_key(identity.load_signer(c["home"])))
    conn = await psycopg.AsyncConnection.connect(config.dsn(Path(c["home"]) / ".env", env_first=False), autocommit=True)
    lock = asyncio.Lock()

    async def db(fn, *args):
        async with lock:
            return await fn(conn, *args)
    await db(st.refresh, True)
    out = await Life(db, st, env.get("ASTRYX_ARUN_DSN", "")).tick()
    if any(out.values()):
        print("cog_life: " + ", ".join(f"{k} {v}" for k, v in out.items()))
    return 0


def main(argv: list[str]) -> int:
    if argv[1:] == ["tick"]:
        return asyncio.run(_tick())
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
