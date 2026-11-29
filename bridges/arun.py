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

Config (.env): ARUN_HUB_URL (default http://127.0.0.1:8471/mcp), ARUN_CLIENT_TOKEN (the client token; never printed).
Run: uvicorn bridges.arun:app --host 127.0.0.1 --port 8487   (repo root)
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI

from .common import env, listen
from astryx.core import arun, charter

DSN = env("ASTRYX_DSN")
log = logging.getLogger("arun-bridge")
AGENTS = arun.agents()
# the rows this bridge delivers: names are checked by arun.NAME, so they quote safely
CLAIM = "to_agent IN (" + ",".join(f"'{n}'" for n in sorted(AGENTS)) + ")" if AGENTS else "false"

pool: asyncpg.Pool | None = None
hub: arun.Hub | None = None
state = {"synced": [], "sent": 0, "received": 0, "error": None}


async def sync_agents():
    for name, e in sorted(AGENTS.items()):
        path = charter.resolve(name)
        if path is None:
            log.warning("arun: %s has no charter in agents/: not put", name)
            continue
        args = {"name": name, "charter": path.read_text()}
        args.update({k: e[k] for k in ("harness", "model", "credential", "pool") if e.get(k)})
        try:                                       # one bad entry (no model, a harness the runtime lacks) never blocks the rest
            await hub.tool("agent", args)
        except Exception as ex:
            state["error"] = f"agent {name}: {str(ex)[:300]}"
            log.warning("arun: %s", state["error"])
            continue
        state["synced"].append(name)


async def deliver(row):
    sender = row["from_agent"] if row["from_org"] == "local" else f"{row['from_agent']}@{row['from_org']}"
    args = {"from": sender, "to": row["to_agent"], "body": row["body"], "key": f"ax-{row['id']}"}
    if row["thread"]:
        args["thread"] = row["thread"]
    try:
        r = await hub.tool("send", args)
    except Exception as ex:                        # the hub is down or refused: the row stays pending, retried next pass
        state["error"] = str(ex)[:300]
        log.warning("arun: send of %s failed: %s", row["id"], ex)
        return
    await pool.execute("UPDATE messages SET status='delivered', delivered_at=now(), rt_id=$2, delivery=$3 "
                       "WHERE id=$1 AND status='pending'", row["id"], r.get("id"),
                       json.dumps({"ok": True, "via": "arun", "rt_id": r.get("id")}))
    state["sent"] += 1


async def sweep():
    """A row that landed while the hub was down rings no bell again: re-offer what is still pending (after a failure
    only; the bell delivers everything else, and key ax-<id> makes a repeat the same message anyway)."""
    if state["error"] is None and state["sent"] + state["received"] > 0:
        return
    for row in await pool.fetch(f"SELECT * FROM messages WHERE status='pending' AND to_org='local' AND ({CLAIM}) ORDER BY id"):
        await deliver(row)


async def inbound():
    after = await pool.fetchval("SELECT after FROM arun_cursor") or 0
    while True:
        try:
            r = await hub.tool("receive", {"after": after, "wait": 25})
            for m in r.get("messages", []):
                reply = await pool.fetchval("SELECT id FROM messages WHERE rt_id=$1", m.get("reply_to")) if m.get("reply_to") else None
                await pool.execute(
                    "INSERT INTO messages (from_agent, to_agent, thread, intent, body, rt_id, delivery) "
                    "VALUES ($1,$2,$3,'chat',$4,$5,$6) ON CONFLICT (tenant, rt_id) WHERE rt_id IS NOT NULL DO NOTHING",
                    m["from"], m["to"], m.get("thread"), m["body"], m["id"],
                    json.dumps({"reply_to_id": reply}) if reply else None)
                after = max(after, m["id"])
                state["received"] += 1
            await pool.execute("INSERT INTO arun_cursor (after) VALUES ($1) ON CONFLICT (tenant) DO UPDATE SET after=$1", after)
            state["error"] = None
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            state["error"] = str(ex)[:300]
            log.warning("arun: receive failed: %s", ex)
            await asyncio.sleep(5)                 # the hub is down: back off, never spin


@asynccontextmanager
async def lifespan(_):
    global pool, hub
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    hub = arun.Hub(env("ARUN_HUB_URL", "http://127.0.0.1:8471/mcp"), env("ARUN_CLIENT_TOKEN"))
    try:
        await sync_agents()
    except Exception as ex:
        state["error"] = f"agent sync: {str(ex)[:300]}"
        log.warning("arun: %s", state["error"])
    tasks = [asyncio.create_task(inbound())]
    if AGENTS:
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
