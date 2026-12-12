"""astryx · plugins · gateway: the one door every plugin tool call passes (docs/design/plugins.md §5). The effect edge.

decide.py decides; this module only reads the rows a decision needs, asks decide, and acts:

    run(conn, caller, entry, tool, args, …)  -> {"do": call|approve|deny, "why", "result"?, "approval"?}

  1. connect to the plugin's MCP server (hosted: streamable HTTP; local: the same over its unix socket)
  2. list its tools, hash them with its skills and card pages (decide.pin): the pin admit compares
  3. read the law: this exact call's unused approval rows, the tool's allowance
  4. decide.admit
  5. approve: one plugin_approvals row carrying core's own card (decide.render); the human answers it in the app
     call:    REDEEM in one transaction with the ledger row (consume the approval WHERE used_at IS NULL; reserve the
              allowance WHERE spent + amount <= cap); no row returned, no call
  6. the call, with a hard timeout; its secret is attached here and stripped from whatever comes back
  7. close the ledger row: ms, ok, status, bytes

Locally this door is advisory: an agent at the org's uid can skip it (§5). On the cog it is the only way out."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from . import decide as D, manifest as M

TIMEOUT = 30.0


# ------------------------------------------------------------------------------------------------------- transport
def transport(entry: dict, sock: Path | None = None) -> dict:
    """Where an installed plugin's MCP server is: {"url"} for a hosted one, {"url", "uds"} for a local one (its own
    unix socket, so it needs no port). Pure."""
    m = M.normalize(entry["manifest"])
    if "url" in m["mcp"]:
        return {"url": m["mcp"]["url"], "uds": None}
    if entry.get("endpoint", "").startswith("http"):
        return {"url": entry["endpoint"], "uds": None}
    # over its socket the port is never dialled; MCP servers guard DNS rebinding by Host (localhost:*), so one is named
    return {"url": "http://localhost:8080/mcp", "uds": str(sock) if sock else None}


@asynccontextmanager
async def session(where: dict, secret: str = "", timeout: float = TIMEOUT):
    """An initialized MCP client session to the plugin, the org's login attached as a bearer token."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, follow_redirects=False,
                                 transport=httpx.AsyncHTTPTransport(uds=where["uds"]) if where.get("uds") else None)

    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    async with streamablehttp_client(where["url"], headers=headers, timeout=timeout,
                                     httpx_client_factory=factory) as (r, w, _):
        async with ClientSession(r, w) as s:
            await asyncio.wait_for(s.initialize(), timeout)
            yield s


def _tools(listed) -> list[dict]:
    return [{"name": t.name, "description": t.description or "", "inputSchema": t.inputSchema or {}}
            for t in listed.tools]


def _strip(obj, secret: str):
    """The plugin's answer with the org's own secret cut out, wherever it echoes it."""
    if not secret:
        return obj
    return json.loads(json.dumps(obj).replace(secret, "[secret]"))


# ---------------------------------------------------------------------------------------------------------- redeem
async def law(conn, plugin: str, tool: str, args: dict) -> tuple[dict, dict | None]:
    """The owner's rows for this call: its unused approvals (bound to this exact call) and the tool's allowance."""
    h = D.call_hash(plugin, tool, args)
    rows = await conn.fetch("SELECT id FROM plugin_approvals WHERE call_hash = $1 AND approved_at IS NOT NULL "
                            "AND declined_at IS NULL AND used_at IS NULL ORDER BY id", h)
    a = await conn.fetchrow("SELECT * FROM plugin_allowances WHERE plugin = $1 AND tool = $2", plugin, tool)
    allowance = None
    if a:
        fresh = a["period_start"].timestamp() + a["period"].total_seconds() <= time.time()
        allowance = {"id": a["id"], "covers": list(a["covers"])}
        if a["cap_minor"] is not None:
            allowance |= {"currency": a["currency"], "left_minor": a["cap_minor"] - (0 if fresh else a["spent_minor"])}
        else:
            allowance |= {"left": a["cap_calls"] - (0 if fresh else a["spent_calls"])}
    return {"approved": [{"id": r["id"], "hash": h} for r in rows], "allowance": allowance}, allowance


# One statement each: the decision admit made from a snapshot is honoured only if the row still allows it NOW.
CONSUME = "UPDATE plugin_approvals SET used_at = now() WHERE id = $1 AND used_at IS NULL RETURNING id"
RESERVE_MINOR = """UPDATE plugin_allowances SET
    spent_minor  = CASE WHEN period_start + period <= now() THEN $2 ELSE spent_minor + $2 END,
    spent_calls  = CASE WHEN period_start + period <= now() THEN 0 ELSE spent_calls END,
    period_start = CASE WHEN period_start + period <= now() THEN now() ELSE period_start END
  WHERE id = $1 AND (CASE WHEN period_start + period <= now() THEN 0 ELSE spent_minor END) + $2 <= cap_minor
  RETURNING id"""
RESERVE_CALL = """UPDATE plugin_allowances SET
    spent_calls  = CASE WHEN period_start + period <= now() THEN 1 ELSE spent_calls + 1 END,
    spent_minor  = CASE WHEN period_start + period <= now() THEN 0 ELSE spent_minor END,
    period_start = CASE WHEN period_start + period <= now() THEN now() ELSE period_start END
  WHERE id = $1 AND (CASE WHEN period_start + period <= now() THEN 0 ELSE spent_calls END) + 1 <= cap_calls
  RETURNING id"""
OPEN = """INSERT INTO plugin_calls (caller, via, plugin, tool, call_hash, approval) VALUES ($1, $2, $3, $4, $5, $6)
  RETURNING id"""
CLOSE = "UPDATE plugin_calls SET ms = $2, ok = $3, status = $4, bytes = $5 WHERE id = $1"


async def redeem(conn, caller: dict, plugin: str, tool: str, args: dict, verdict: dict, allowance: dict | None,
                 cls: str) -> int | None:
    """Consume what the call spends and open its ledger row, in ONE transaction; None = the row no longer allows it
    (another call took the approval or the last of the allowance first), so there is no call."""
    async with conn.transaction():
        if verdict.get("approval") is not None:
            if await conn.fetchval(CONSUME, verdict["approval"]) is None:
                return None
        elif "charge" in verdict:
            if await conn.fetchval(RESERVE_MINOR, allowance["id"], verdict["charge"][0]) is None:
                return None
        elif verdict.get("charge_call"):
            if await conn.fetchval(RESERVE_CALL, allowance["id"]) is None:
                return None
        return await conn.fetchval(OPEN, caller["entity"], caller["via"], plugin, tool,
                                   D.call_hash(plugin, tool, args), verdict.get("approval"))


# ------------------------------------------------------------------------------------------------------------- run
async def run(conn, caller: dict, entry: dict, tool: str, args: dict, *, where: dict, classes: dict[str, str],
              pins: dict[str, str], grants: set[str], skills: dict[str, bytes] | None = None,
              ui_pages: dict[str, bytes] | None = None, usage: dict | None = None, tree: dict | None = None,
              secret: str = "", timeout: float = TIMEOUT) -> dict:
    """One plugin tool call through the door. `classes` is the owner's classification (decide.classes); `pins` the
    hashes the owner accepted; `grants` what the caller is granted; `usage`/`tree` the limits (§11)."""
    plugin = entry["id"]
    m = M.normalize(entry["manifest"])
    spec = (m.get("tools") or {}).get(tool) or {}
    async with session(where, secret, timeout) as s:
        listed = _tools(await asyncio.wait_for(s.list_tools(), timeout))
        params = next((list((t["inputSchema"].get("properties") or {}).keys()) for t in listed if t["name"] == tool),
                      [])
        rules, allowance = await law(conn, plugin, tool, args)
        t = {"plugin": plugin, "name": tool, "class": classes.get(tool, "ask"), "args": args, "params": params,
             "hash": D.pin(listed, skills or {}, ui_pages), "money": spec.get("money"), "shows": spec.get("shows")}
        verdict = D.admit(caller, t, grants, pins, rules, usage or {}, tree or {})
        if verdict["do"] == "deny":
            return verdict
        if verdict["do"] == "approve":
            aid = await conn.fetchval(
                "INSERT INTO plugin_approvals (plugin, tool, call_hash, card, asked_by) VALUES ($1,$2,$3,$4::jsonb,$5) "
                "RETURNING id", plugin, tool, D.call_hash(plugin, tool, args), json.dumps(verdict["card"]),
                caller["entity"])
            return {**verdict, "approval": aid}
        call_id = await redeem(conn, caller, plugin, tool, args, verdict, allowance, t["class"])
        if call_id is None:
            return {"do": "deny", "why": "another call used this approval or allowance first"}
        started, ok, status, out = time.monotonic(), False, None, None
        try:
            res = await asyncio.wait_for(s.call_tool(tool, args), timeout)
            out = _strip(res.model_dump(mode="json", exclude_none=True), secret)
            ok = not out.get("isError")
        except asyncio.TimeoutError:
            out = {"isError": True, "content": [{"type": "text", "text": f"timed out after {timeout:.0f}s"}]}
        except Exception as e:  # noqa: BLE001 — the ledger row must close whatever the plugin did
            status = getattr(getattr(e, "response", None), "status_code", None)
            out = {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}"}]}
        finally:
            await conn.execute(CLOSE, call_id, int((time.monotonic() - started) * 1000), ok, status,
                               len(json.dumps(out)) if out is not None else 0)
        return {**verdict, "result": out}
