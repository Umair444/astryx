"""astryx <-> arun: the bridge that lets an astryx agent run on the agents runtime instead of a tmux resident.

arun is a separate standard (github.com/Umair444/agents-runtime); astryx is one of its clients, and this bridge is the
only place astryx speaks to it, through the hub's MCP alone (src/astryx/core/arun.py):

  agents    at start, every agent whose own runtime.json entry says "runtime": "arun" is put to the hub (`agent`):
            its charter from the agents/ tree, its harness/model/credential from the entry. Restart the bridge after a
            move; spawn.sh starts no tmux for these agents, so no second deliverer ever claims their rows.
  outbound  a pending wire row to one of them -> hub `send` (from = the sender, key = ax-<id>: a re-send is the same
            message) -> the row is delivered, rt_id = the rt.message it became
  inbound   hub `receive(after, wait)` long-polls the mail addressed to the names astryx owns (a name becomes astryx's
            the first time this bridge sends from it) -> a wire row (rt_id unique: at-least-once becomes exactly-once
            here), reply_to mapped back to the astryx row it answers -> the cursor (arun_cursor) moves past it

  residents an entry with "resident": true is a RESIDENT whose body is arun (its own pool, its home as its workspace,
            the claude-resident harness, kept forever unless ASTRYX_RESIDENT_KEEP lets it rest): its EAR is its own
            channel server (ASTRYX_EAR=arun), so this bridge never delivers its rows (one deliverer per row). A RESTING
            resident has no process and so no ear: rest_watch runs its ear once (ASTRYX_EAR_ONCE) for rows the live
            ear left pending, which renders and keys them as the live ear does and wakes it. It still carries arun's own mail back, and watches
            for a deaf ear: rows to a resident pending past DEAF_MIN minutes alarm the seed (the owner when the seed is
            the deaf one), re-nagged on a cadence, keyed on the set (review pass 17, R6). Moves go through
            scripts/arun_move.py only.

Config (.env): ARUN_CLIENT_TOKEN (the bridge's client token), ARUN_EAR_TOKEN (the ears' own client: mail to
astryx-ear, arun's alerts about a resident's span, comes back through it); ARUN_HUB_URL overrides the hub's address.
Run: uvicorn bridges.arun:app --host 127.0.0.1 --port 8487   (repo root)
"""

import asyncio
import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI

from .common import ESTATE, REPO, env, listen
from astryx import config
from astryx.core import arun, charter, vault

DSN = env("ASTRYX_DSN")
log = logging.getLogger("arun-bridge")
AGENTS = arun.agents()
RESIDENTS = {n for n, e in AGENTS.items() if e.get("resident") is True}
DEAF_MIN, RENAG_MIN = 10, 30
# the rows this bridge delivers (standalone agents only: a resident's ear delivers its own); names are checked by
# arun.NAME, so they quote safely
_mine = sorted(set(AGENTS) - RESIDENTS)
CLAIM = "to_agent IN (" + ",".join(f"'{n}'" for n in _mine) + ")" if _mine else "false"

pool: asyncpg.Pool | None = None
hub: arun.Hub | None = None
ear_hub: arun.Hub | None = None
state = {"synced": [], "sent": 0, "received": 0, "error": None, "deaf": []}


_keys_seen = None


async def keys_tick(estate=ESTATE):
    """The vault's keys into arun, both ways, whenever they changed since the last sync: at start, then every minute
    (deaf_watch's tick), so a key put, rotated or deleted reaches arun with no restart (review pass 26, R1)."""
    global _keys_seen
    env_ = config.read_env(estate / ".env")
    try:
        held = vault.path(estate).read_bytes()
    except OSError:
        held = b""
    mark = hashlib.sha256(held + json.dumps(sorted((k, v) for k, v in env_.items() if k.startswith(vault.PREFIX))).encode()).hexdigest()
    if mark != _keys_seen:
        await arun.sync_keys(hub, estate, env_)
        _keys_seen = mark


async def sync_agents():
    try:                                           # an agent's credential must exist before the agent names it
        await keys_tick()
    except Exception as ex:
        state["error"] = f"keys: {str(ex)[:300]}"
        log.warning("arun: %s", state["error"])
    for name, e in sorted(AGENTS.items()):
        path = charter.resolve(name)
        if path is None:
            log.warning("arun: %s has no charter in agents/: not put", name)
            continue
        args = arun.body_args(name, path, e)
        try:                                       # one bad entry (no model, a harness the runtime lacks) never blocks the rest
            await hub.tool("agent", args)
        except Exception as ex:
            state["error"] = f"agent {name}: {str(ex)[:300]}"
            log.warning("arun: %s", state["error"])
            continue
        state["synced"].append(name)


async def deliver(row):
    sender = row["from_agent"] if row["from_org"] == "local" else f"{row['from_agent']}@{row['from_org']}"
    body = row["body"]
    if row["from_org"] == "local" and row["from_agent"] in AGENTS:
        # the hub never lets a client speak as an agent (review R1): one arun agent's mail to another goes from the
        # client's own name, its true sender named in the body
        sender, body = "astryx", f"[from {row['from_agent']}] {body}"
    # a row handed back unread (arun_move.py drain) carries a new generation: a fresh rt message under a fresh key, never
    # the withdrawn one its old key names (review pass 20, V1)
    try:
        gen = int((json.loads(row["delivery"]) if isinstance(row["delivery"], str) else (row["delivery"] or {})).get("arun_gen") or 0)
    except (ValueError, TypeError, AttributeError):
        gen = 0
    args = {"from": sender, "to": row["to_agent"], "body": body, "key": f"ax-{row['id']}" + (f"-g{gen}" if gen else "")}
    if row["thread"]:
        args["thread"] = row["thread"]
    try:
        r = await hub.tool("send", args)
    except Exception as ex:                        # the hub is down or refused: the row stays pending, retried next pass
        state["error"] = str(ex)[:300]
        log.warning("arun: send of %s failed: %s", row["id"], ex)
        return
    # merged, never replaced: the row's generation (arun_gen) must survive its delivery, or a second hand-back would
    # name a key already withdrawn and the row would be lost in silence (review pass 22, W1)
    await pool.execute("UPDATE messages SET status='delivered', delivered_at=now(), rt_id=$2, "
                       "delivery = coalesce(delivery, '{}'::jsonb) || $3::jsonb WHERE id=$1 AND status='pending'", row["id"], r.get("id"),
                       json.dumps({"ok": True, "via": "arun", "rt_id": r.get("id")}))
    state["sent"] += 1


async def sweep():
    """A row that landed while the hub was down rings no bell again: re-offer what is still pending (after a failure
    only; the bell delivers everything else, and key ax-<id> makes a repeat the same message anyway)."""
    if state["error"] is None and state["sent"] + state["received"] > 0:
        return
    for row in await pool.fetch(f"SELECT * FROM messages WHERE status='pending' AND to_org='local' AND ({CLAIM}) ORDER BY id"):
        await deliver(row)


async def inbound(h=None, cursor="client", to_seed=False):
    """The hub's mail to the names this client owns -> wire rows. The ears' client (to_seed) owns only astryx-ear:
    what reaches it is arun's own word about a resident's span (quarantine, bypass), so it goes to the seed."""
    h = h or hub
    after = await pool.fetchval("SELECT after FROM arun_cursor WHERE name = $1", cursor) or 0
    while True:
        try:
            r = await h.tool("receive", {"after": after, "wait": 25})
            for m in r.get("messages", []):
                if m["from"] == "astryx-ear":
                    # an ear's wake (a retired resident's unread mail): already back on the astryx row it came from
                    # (arun_move.py back), never a second copy of it
                    after = max(after, m["id"])
                    continue
                if to_seed:
                    m = {**m, "to": "seed", "body": f"[arun → astryx-ear, about a resident's mail] {m['body']}"}
                reply = await pool.fetchval("SELECT id FROM messages WHERE rt_id=$1", m.get("reply_to")) if m.get("reply_to") else None
                await pool.execute(
                    "INSERT INTO messages (from_agent, to_agent, thread, intent, body, rt_id, delivery) "
                    "VALUES ($1,$2,$3,'chat',$4,$5,$6) ON CONFLICT (tenant, rt_id) WHERE rt_id IS NOT NULL DO NOTHING",
                    m["from"], m["to"], m.get("thread"), m["body"], m["id"],
                    json.dumps({"reply_to_id": reply}) if reply else None)
                after = max(after, m["id"])
                state["received"] += 1
            await pool.execute("INSERT INTO arun_cursor (name, after) VALUES ($2, $1) ON CONFLICT (tenant, name) DO UPDATE SET after=$1",
                               after, cursor)
            state["error"] = None
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            state["error"] = str(ex)[:300]
            log.warning("arun: receive failed: %s", ex)
            await asyncio.sleep(5)                 # the hub is down: back off, never spin


REST_AFTER_S, REST_GAP_S = 4, 20      # a live ear takes a row at once (LISTEN); one pending this long has none


def _ear_cmd(name: str):
    """The resident's own ear as its harness starts it (its home's .mcp.json `astryx` server), run once."""
    home = ESTATE / "homes" / name
    try:
        srv = json.loads((home / ".mcp.json").read_text())["mcpServers"]["astryx"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    env_ = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), **(srv.get("env") or {}),
            "ASTRYX_EAR": "arun", "ASTRYX_EAR_ONCE": "1"}
    return [srv["command"], *srv.get("args", [])], env_, home


async def rest_watch(tick_s: float = 2):
    """A resting resident's mail (see the module's residents): rows to it pending past REST_AFTER_S, and steps of the
    agents it watches (subscriptions), go out through its ear run once, at most every REST_GAP_S per agent. Never while
    the company is paused (var/paused): its mail waits."""
    last: dict[str, float] = {}
    step_seen: dict[str, int] = {}
    keep = config.get("ASTRYX_RESIDENT_KEEP", "") or "forever"
    rs = sorted(RESIDENTS) if keep != "forever" else []      # a resident kept forever never rests: its ear is live
    while rs:
        await asyncio.sleep(tick_s)
        if (ESTATE / "var" / "paused").exists():
            continue
        try:
            due = [r["to_agent"] for r in await pool.fetch(
                "SELECT DISTINCT to_agent FROM messages WHERE status='pending' AND to_org='local' "
                "AND to_agent = ANY($1::text[]) AND ts < now() - make_interval(secs => $2)", rs, REST_AFTER_S)]
            # a watcher whose watched agent made a matching step since its last run (its ear, if resting, heard none;
            # a live ear's copy and the run's are the same rt message: one key). The first look only sets the mark.
            top = await pool.fetchval("SELECT coalesce(max(id), 0) FROM steps")
            for r in await pool.fetch(
                    "SELECT s.watcher, max(t.id) AS hi FROM subscriptions s JOIN steps t ON t.agent = s.target "
                    "WHERE s.active AND s.watcher = ANY($1::text[]) AND t.id > $2 AND t.agent <> s.watcher "
                    "AND (s.filter = 'all' OR t.kind = ANY(string_to_array(s.filter, ','))) GROUP BY 1",
                    rs, min(step_seen.values(), default=top)):
                if r["hi"] > step_seen.get(r["watcher"], top):
                    due.append(r["watcher"])
            for name in rs:
                step_seen.setdefault(name, top)
        except Exception as ex:  # noqa: BLE001 — the database blinked: next tick
            log.warning("arun: rest_watch: %s", ex)
            continue
        for name in dict.fromkeys(due):
            now = asyncio.get_running_loop().time()
            if now - last.get(name, -REST_GAP_S) < REST_GAP_S:
                continue
            last[name] = now
            step_seen[name] = await pool.fetchval("SELECT coalesce(max(id), 0) FROM steps")
            spec = _ear_cmd(name)
            if spec is None:
                log.warning("arun: %s rests with mail pending, but its home has no astryx ear to run", name)
                continue
            cmd, env_, home = spec
            try:
                p = await asyncio.create_subprocess_exec(*cmd, cwd=str(home), env=env_, stdin=asyncio.subprocess.DEVNULL,
                                                         stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
                _, err = await asyncio.wait_for(p.communicate(), 60)
                if p.returncode:
                    log.warning("arun: %s's ear (once) exit %s: %s", name, p.returncode, err.decode()[-300:])
                else:
                    log.info("arun: %s was resting: its mail went out through its ear (once)", name)
            except Exception as ex:  # noqa: BLE001
                log.warning("arun: %s's ear (once) failed: %s", name, ex)


async def deaf_watch():
    """A resident whose rows sit pending past DEAF_MIN minutes is deaf (its ear crashed, was refused the one-body lock,
    or holds a bad token), whatever its session looks like. Said to the seed (the owner if the seed is deaf), again
    every RENAG_MIN minutes while the SET of deaf agents is unchanged and non-empty, at once when it changes."""
    said, at = (), 0.0
    while True:
        await asyncio.sleep(60)
        try:
            await keys_tick()
        except Exception as ex:
            log.warning("arun: keys: %s", str(ex)[:300])
        if not RESIDENTS:
            continue
        try:
            rows = await pool.fetch(
                "SELECT to_agent, count(*) n, min(ts) oldest FROM messages WHERE status='pending' AND to_org='local' "
                "AND to_agent = ANY($1::text[]) AND ts < now() - make_interval(mins => $2) GROUP BY to_agent ORDER BY to_agent",
                sorted(RESIDENTS), DEAF_MIN)
            # an agent the owner stopped keeps its mail waiting by design: never deaf, never restarted (pass 19, T1)
            down = {n for n in RESIDENTS if arun.down(n, await hub.resource(f"rt://agent/{n}"))}
            rows = [r for r in rows if r["to_agent"] not in down]
            deaf = tuple(r["to_agent"] for r in rows)
            # a resident whose latest arun turn is HELD for a cause that does not clear by itself (a failed sign-in,
            # billing): its mail waits inside arun while the astryx rows read delivered, so the pending check above never
            # sees it (abstractor, after 1.4.1). Rate limits and overload clear on their own and are left out.
            held = []
            for name in sorted(RESIDENTS - down):
                page = await hub.resource(f"rt://agent/{name}/turns?limit=1") or {}
                t = (page.get("turns") or [None])[0]
                if t and t.get("stop_reason") == "held" and any(k in (t.get("error") or "") for k in ("authentication_failed", "billing_error", "oauth_org_not_allowed")):
                    held.append((name, (t.get("error") or "")[:160]))
            deaf = tuple(sorted(set(deaf) | {n for n, _ in held}))
            state["deaf"] = list(deaf)
            now = asyncio.get_running_loop().time()
            if deaf and (deaf != said or now - at >= RENAG_MIN * 60):
                to = "owner" if "seed" in deaf else "seed"
                healed = ""
                if deaf != said:
                    # self-heal once per deaf SET (abstractor, lens 10b): a deaf ear never comes back by itself (the SDK
                    # does not respawn an MCP server), so a fresh body is tried once; a set that stays deaf after it is
                    # the next nag's, and a held account is never restarted (a new body cannot fix a login)
                    tried = []
                    for r in rows:
                        p = await asyncio.create_subprocess_exec(str(REPO / "venv" / "bin" / "python"), str(REPO / "scripts" / "arun_move.py"),
                                                                 "restart", r["to_agent"], stdout=asyncio.subprocess.DEVNULL,
                                                                 stderr=asyncio.subprocess.DEVNULL)
                        tried.append(f"{r['to_agent']} rc {await p.wait()}")
                    healed = f" Restarted once by the bridge: {', '.join(tried)}." if tried else ""
                lines = "; ".join([f"{r['to_agent']}: {r['n']} row(s), oldest {r['oldest']:%H:%M}" for r in rows]
                                  + [f"{n}: its arun turn is HELD for the account ({why})" for n, why in held])
                await pool.execute(
                    "INSERT INTO messages (from_agent, to_agent, thread, intent, body) VALUES ('arun-bridge', $1, 'arun-deaf', 'alert', $2)",
                    to, f"DEAF on arun (mail pending > {DEAF_MIN} min, the ear is not taking it): {lines}.{healed} "
                        f"Check: journalctl -u arun; the resident's ear (channel/server.mjs ASTRYX_EAR=arun) log; "
                        f"Fix a deaf ear: scripts/arun_move.py restart <agent>; roll back: scripts/arun_move.py back <agent>.")
                said, at = deaf, now
            elif not deaf and said:
                said = ()                         # recovered: re-armed, the next deaf set is said at once
        except Exception as ex:
            log.warning("arun: deaf watch: %s", ex)


@asynccontextmanager
async def lifespan(_):
    global pool, hub
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    hub = arun.Hub(env("ARUN_HUB_URL", arun.HUB_DEFAULT), env("ARUN_CLIENT_TOKEN"))
    try:
        await sync_agents()
    except Exception as ex:
        state["error"] = f"agent sync: {str(ex)[:300]}"
        log.warning("arun: %s", state["error"])
    tasks = [asyncio.create_task(inbound()), asyncio.create_task(deaf_watch()), asyncio.create_task(rest_watch())]
    if env("ARUN_EAR_TOKEN"):
        global ear_hub
        ear_hub = arun.Hub(env("ARUN_HUB_URL", arun.HUB_DEFAULT), env("ARUN_EAR_TOKEN"))
        tasks.append(asyncio.create_task(inbound(ear_hub, "ear", to_seed=True)))
    if _mine:
        await sweep()
        tasks.append(asyncio.create_task(listen(DSN, CLAIM, deliver, lambda _ev: asyncio.sleep(0), on_idle=sweep)))
    yield
    for t in tasks:
        t.cancel()
    await pool.close()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ok": state["error"] is None, "agents": sorted(AGENTS), **state}
