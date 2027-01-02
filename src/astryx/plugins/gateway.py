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

This door is advisory: an agent at the org's uid can skip it (§5). It runs on the connection it is given, the org's own
role's; every statement here also names `tenant = cog.tenant()`, so a mis-roled connection finds nothing rather than
another org's rows. Making it the only way out of a public cog, through the pool role with a ticket, is plan-12850's."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from . import decide as D, login, manifest as M

TIMEOUT = 30.0


# ------------------------------------------------------------------------------------------------------- transport
def transport(entry: dict, sock: Path | None = None) -> dict:
    """Where an installed plugin's MCP server is: {"url"} for a hosted one, {"url", "uds"} for a local one (its own
    unix socket, so it needs no port). Pure."""
    m = M.normalize(entry["manifest"])
    hosts = list(m.get("hosts") or [])
    if "url" in m["mcp"]:
        return {"url": m["mcp"]["url"], "uds": None, "hosts": hosts}
    if entry.get("endpoint", "").startswith("http"):
        return {"url": entry["endpoint"], "uds": None, "hosts": hosts}
    # over its socket the port is never dialled; MCP servers guard DNS rebinding by Host (localhost:*), so one is named
    return {"url": "http://localhost:8080/mcp", "uds": str(sock) if sock else None, "hosts": hosts}


def may_carry_secret(where: dict) -> str:
    """Why the org's secret may NOT go to `where` ("" = it may): only over the plugin's own unix socket, or https to a
    host its manifest declares. Never plain http, never an undeclared host, never a fallback. Pure."""
    if where.get("uds"):
        return ""
    from urllib.parse import urlsplit
    u = urlsplit(where.get("url") or "")
    if u.scheme != "https":
        return "the plugin's login goes only over https or its own socket"
    host = (u.hostname or "") + (f":{u.port}" if u.port else "")
    for h in where.get("hosts") or ():
        if host == h or (h.startswith("*.") and host.endswith(h[1:])):
            return ""
    return f"{u.hostname} isn't one of the plugin's declared hosts"


@asynccontextmanager
async def session(where: dict, secret: str = "", timeout: float = TIMEOUT):
    """An initialized MCP client session to the plugin, the org's login attached as a bearer token."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, follow_redirects=False,
                                 transport=httpx.AsyncHTTPTransport(uds=where["uds"]) if where.get("uds") else None)

    if secret and may_carry_secret(where):
        raise PermissionError(may_carry_secret(where))
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    async with streamablehttp_client(where["url"], headers=headers, timeout=timeout,
                                     httpx_client_factory=factory) as (r, w, _):
        async with ClientSession(r, w) as s:
            await asyncio.wait_for(s.initialize(), timeout)
            yield s


@asynccontextmanager
async def signed(entry: dict, where: dict, timeout: float = TIMEOUT):
    """session() as the org itself: with its credential at the publisher, when it has one. login.Refused when that can't
    be used, or the publisher turns it down; signing in is the owner's, never a call's."""
    secret = await login.bearer(entry["id"], where["url"])
    if secret and (why := may_carry_secret(where)):
        raise login.Refused(f"{entry['id']}'s login can't be sent there: {why}")
    try:
        async with session(where, secret, timeout) as s:
            yield s
    except BaseExceptionGroup as g:
        r = _turned_down(g)
        if r is None:
            raise
        if r.status_code == 401:
            login.stale(entry["id"], secret)
        raise login.Refused(f"{entry['id']} doesn't accept the org's sign-in" if secret else
                            f"{entry['id']} needs the owner to sign in") from None


def _turned_down(e: BaseException):
    """The publisher's refusal of the credential inside what the client raised: a 401, or a 403 that says the sign-in
    doesn't cover this. None for anything else (a plain 403 is about the call)."""
    r = getattr(e, "response", None)
    if r is not None and (r.status_code == 401 or r.status_code == 403
                          and "insufficient_scope" in r.headers.get("www-authenticate", "")):
        return r
    return next((x for x in map(_turned_down, getattr(e, "exceptions", ())) if x is not None), None)


def _tools(listed) -> list[dict]:
    """The listed tools as the pin reads them; a tool with a card (MCP Apps `_meta.ui.resourceUri`) carries its `ui`
    uri and `visibility`, a tool without one carries neither (so its pin is what it always was). Core's own calls
    (astryx_*) are not tools: no agent sees them and the owner has nothing to classify."""
    out = []
    for t in listed.tools:
        if t.name.startswith(M.CORE):
            continue
        d = {"name": t.name, "description": t.description or "", "inputSchema": t.inputSchema or {}}
        ui = ((t.meta or {}).get("ui") or {}) if isinstance(t.meta, dict) else {}
        if isinstance(ui, dict) and ui.get("resourceUri"):
            d["ui"] = str(ui["resourceUri"])
        if isinstance(ui, dict) and (ui.get("resourceUri") or ui.get("visibility") is not None):
            d["visibility"] = sorted(ui.get("visibility") or ["app", "model"])   # who may call it: the model, a card
        out.append(d)
    return out


BEFORE_REDEEM = None      # tests only: an awaitable hook(conn) run after admit's snapshot, before redeem (G3 races)
APP_MIME = "text/html;profile=mcp-app"       # MCP Apps (stable 2026-01-26): the only page a card may be
PAGE_MAX = 512 * 1024


class PinUnreadable(Exception):
    """A card page the pin needs can't be read as it must be: the plugin fails closed (not listed, not callable)."""


async def pages(s, tools: list[dict], timeout: float = TIMEOUT) -> dict[str, bytes]:
    """Every card page the tools name, read with resources/read: a ui:// uri, the exact mimeType, at most PAGE_MAX
    bytes, within the call timeout. Anything else is PinUnreadable, never "no page" (abstractor-1 70052)."""
    import base64
    out = {}
    for uri in sorted({t["ui"] for t in tools if t.get("ui")}):
        if not uri.startswith("ui://"):
            raise PinUnreadable(f"{uri!r} isn't a ui:// page")
        try:
            res = await asyncio.wait_for(s.read_resource(uri), timeout)
        except Exception as e:  # noqa: BLE001
            raise PinUnreadable(f"{uri} didn't read ({type(e).__name__})") from None
        c = next((c for c in res.contents if str(c.uri) == uri), None)
        if c is None or c.mimeType != APP_MIME:
            raise PinUnreadable(f"{uri} isn't served as {APP_MIME}")
        body = c.text.encode() if getattr(c, "text", None) is not None else base64.b64decode(getattr(c, "blob", "") or "")
        if not body or len(body) > PAGE_MAX:
            raise PinUnreadable(f"{uri} is empty or larger than {PAGE_MAX} bytes")
        out[uri] = body
    return out


async def pin_now(s, tools: list[dict], skills: dict | None = None, timeout: float = TIMEOUT) -> tuple[str, dict]:
    """(the pin of what the server offers NOW, its card pages): THE one pin every caller computes (the gateway, the
    agent door, the owner's review). A plugin with no cards pins exactly as before cards existed."""
    ui = await pages(s, tools, timeout)
    return D.pin(tools, skills or {}, ui or None), ui


def _strip(obj, secrets: list[str]):
    """The plugin's answer with the org's own secrets' literal text cut out. Detection-grade: an echo encoded (base64,
    URL-encoded) or split across fields gets through."""
    text = json.dumps(obj)
    for x in secrets:
        text = text.replace(x, "[secret]")
    return json.loads(text)


# ---------------------------------------------------------------------------------------------------------- redeem
async def law(conn, plugin: str, tool: str, args: dict, pin: str) -> tuple[dict, dict | None]:
    """The owner's rows for this call: its unused, unexpired approvals (bound to this exact call AND these exact tools)
    and the tool's allowance."""
    h = D.call_hash(plugin, tool, args)
    rows = await conn.fetch("SELECT id FROM plugin_approvals WHERE tenant = cog.tenant() AND call_hash = $1 AND pin = $2 "
                            "AND approved_at IS NOT NULL AND declined_at IS NULL AND used_at IS NULL AND expires > now() "
                            "ORDER BY id", h, pin)
    a = await conn.fetchrow("SELECT * FROM plugin_allowances WHERE tenant = cog.tenant() AND plugin = $1 AND tool = $2",
                            plugin, tool)
    allowance = None
    if a and not a["for_people"]:                  # a for_people row spends nothing of the org's: it only opens the
        # tool to its payer (plugins §8b), so it is never an allowance here
        fresh = a["period_start"].timestamp() + a["period"].total_seconds() <= time.time()
        allowance = {"id": a["id"], "covers": list(a["covers"])}
        if a["cap_minor"] is not None:
            allowance |= {"currency": a["currency"], "left_minor": a["cap_minor"] - (0 if fresh else a["spent_minor"])}
        else:
            allowance |= {"left": a["cap_calls"] - (0 if fresh else a["spent_calls"])}
    return {"approved": [{"id": r["id"], "hash": h} for r in rows], "allowance": allowance}, allowance


# One statement each: the decision admit made from a snapshot is honoured only if the row still allows it NOW.
# the WHOLE predicate law() read, again at the moment of redeem: a Decline pressed after admit's snapshot wins
CONSUME = """UPDATE plugin_approvals SET used_at = now() WHERE tenant = cog.tenant() AND id = $1 AND call_hash = $2
  AND pin = $3 AND approved_at IS NOT NULL AND declined_at IS NULL AND used_at IS NULL AND expires > now() RETURNING id"""
ASK = """INSERT INTO plugin_approvals (plugin, tool, call_hash, pin, card, asked_by) VALUES ($1,$2,$3,$4,$5::jsonb,$6)
  ON CONFLICT (tenant, call_hash, pin) WHERE approved_at IS NULL AND declined_at IS NULL AND used_at IS NULL DO NOTHING
  RETURNING id"""
PENDING_MAX = 20          # pending cards one entity may have waiting on a human: past it, a call is denied
RESERVE_MINOR = """UPDATE plugin_allowances SET
    spent_minor  = CASE WHEN period_start + period <= now() THEN $2 ELSE spent_minor + $2 END,
    spent_calls  = CASE WHEN period_start + period <= now() THEN 0 ELSE spent_calls END,
    period_start = CASE WHEN period_start + period <= now() THEN period_start
                     + floor(extract(epoch FROM now() - period_start) / extract(epoch FROM period)) * period
                   ELSE period_start END
  WHERE tenant = cog.tenant() AND id = $1 AND (CASE WHEN period_start + period <= now() THEN 0 ELSE spent_minor END) + $2 <= cap_minor
  RETURNING id"""
RESERVE_CALL = """UPDATE plugin_allowances SET
    spent_calls  = CASE WHEN period_start + period <= now() THEN 1 ELSE spent_calls + 1 END,
    spent_minor  = CASE WHEN period_start + period <= now() THEN 0 ELSE spent_minor END,
    period_start = CASE WHEN period_start + period <= now() THEN period_start
                     + floor(extract(epoch FROM now() - period_start) / extract(epoch FROM period)) * period
                   ELSE period_start END
  WHERE tenant = cog.tenant() AND id = $1 AND (CASE WHEN period_start + period <= now() THEN 0 ELSE spent_calls END) + 1 <= cap_calls
  RETURNING id"""
OPEN = """INSERT INTO plugin_calls (caller, via, plugin, tool, call_hash, approval, trigger, class, basis)
  VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id"""
CLOSE = "UPDATE plugin_calls SET ms = $2, ok = $3, status = $4, bytes = $5 WHERE tenant = cog.tenant() AND id = $1"


async def redeem(conn, caller: dict, plugin: str, tool: str, args: dict, verdict: dict, allowance: dict | None,
                 cls: str, pin: str, trigger: int | None = None) -> int | None:
    """Consume what the call spends and open its ledger row, in ONE transaction; None = the row no longer allows it
    (another call took the approval or the last of the allowance first), so there is no call."""
    async with conn.transaction():
        if verdict.get("approval") is not None:
            if await conn.fetchval(CONSUME, verdict["approval"], D.call_hash(plugin, tool, args), pin) is None:
                return None
        elif "charge" in verdict:
            if await conn.fetchval(RESERVE_MINOR, allowance["id"], verdict["charge"][0]) is None:
                return None
        elif verdict.get("charge_call"):
            if await conn.fetchval(RESERVE_CALL, allowance["id"]) is None:
                return None
        basis = ("approval" if verdict.get("approval") is not None else
                 "allowance" if "charge" in verdict or verdict.get("charge_call") else
                 "channel" if caller.get("via") == "channel" else "read")   # what let it run: the reconciler's input
        return await conn.fetchval(OPEN, caller["entity"], caller["via"], plugin, tool,
                                   D.call_hash(plugin, tool, args), verdict.get("approval"), trigger, cls, basis)


# ---------------------------------------------------------------------------------------------------------- limits
async def limits_now(conn) -> tuple[dict, dict]:
    """(usage, tree) for admit's walk (§11): the limit rows, the org's tree, and today's calls per caller rolled up.
    No row at all: nothing is limited, and nothing more is read."""
    from astryx.core import limits as L
    rows = [dict(r) for r in await conn.fetch("SELECT entity, calls_day, tokens_day FROM limits WHERE tenant = cog.tenant()")]
    if not rows:
        return {}, {}
    from astryx.core import charter
    agents = {}
    for name in charter.roster():
        p = charter.resolve(name)
        agents[name] = str(p.parent.relative_to(charter.AGENTS)) if p and p.parent != charter.AGENTS else ""
    members = [r["wire_name"] for r in await conn.fetch(
        "SELECT DISTINCT x.wire_name FROM identity x JOIN identity_handle h ON h.identity_id = x.id AND h.tenant = x.tenant "
        "WHERE x.tenant = cog.tenant() AND h.channel = 'web'")]
    tree = L.tree_of(agents, members, rows)
    calls = await conn.fetch("SELECT caller, count(*) AS n FROM plugin_calls WHERE tenant = cog.tenant() AND "
                             "ts >= date_trunc('day', now()) GROUP BY caller")
    return L.rollup(tree, {r["caller"]: {"calls": r["n"]} for r in calls}), tree


# ------------------------------------------------------------------------------------------------------ core's own calls
class Unanswered(Exception):
    """The plugin gave core no answer: it is down, slow, too old to know the call, or refused it."""


async def ask(where: dict, call: str, timeout: float = 20.0, **args) -> dict:
    """Core's own question to a plugin (astryx_<call>): its sign-in, and a channel's contacts, chats and history. Not a
    tool call: no agent asks it, so there is nothing to admit, and no ledger row, because what comes back is a live
    credential or people's names and words."""
    from .channel import result_of
    try:
        async with session(where, timeout=timeout) as s:
            res = await asyncio.wait_for(s.call_tool(M.CORE + call, args), timeout)
    except Exception as e:  # noqa: BLE001 — a dead socket, a timeout and a protocol error all mean no answer
        raise Unanswered(f"{call}: {type(e).__name__}") from None
    if res.isError:
        raise Unanswered(f"{call}: refused")
    return result_of(res.model_dump(mode="json", exclude_none=False))


async def sign_in(where: dict, start: bool) -> dict:
    """Where a `login: qr` plugin's sign-in stands (decide.sign_in's answer); `start` asks it for a code. The plugin ends a
    sign-in nobody answers by itself."""
    try:
        return D.sign_in(await ask(where, "sign_in", 10.0, start=start))
    except Unanswered:
        return D.sign_in(None)


# ------------------------------------------------------------------------------------------------------------- run
async def run(conn, caller: dict, entry: dict, tool: str, args: dict, **law) -> dict:
    """One plugin tool call through the door (_run), as the org at its publisher (§15) or as nobody: a person's call, a
    card's viewer among them, carries no credential of the org's."""
    try:
        return await _run(conn, caller, entry, tool, args, **law)
    except login.Refused as e:
        return {"do": "deny", "code": "login", "why": str(e)}


async def _run(conn, caller: dict, entry: dict, tool: str, args: dict, *, where: dict, classes: dict[str, str],
               pins: dict[str, str], grants: set[str], skills: dict[str, bytes] | None = None,
               usage: dict | None = None, tree: dict | None = None,
               timeout: float = TIMEOUT, trigger: int | None = None) -> dict:
    """`classes` is the owner's classification (decide.classes); `pins` the hashes the owner accepted; `grants` what the
    caller is granted; `usage`/`tree` the limits (§11)."""
    plugin = entry["id"]
    m = M.normalize(entry["manifest"])
    spec = (m.get("tools") or {}).get(tool) or {}
    ours = D.carries_login(caller.get("entity", ""))
    async with signed(entry, where, timeout) if ours else session(where, timeout=timeout) as s:
        listed = _tools(await asyncio.wait_for(s.list_tools(), timeout))
        params = next((list((t["inputSchema"].get("properties") or {}).keys()) for t in listed if t["name"] == tool),
                      [])
        try:
            pin, ui_pages = await pin_now(s, listed, skills, timeout)
        except PinUnreadable as e:
            return {"do": "deny", "code": "pin", "why": f"{plugin}'s card can't be pinned: {e}"}
        rules, allowance = await law(conn, plugin, tool, args, pin)
        t = {"plugin": plugin, "name": tool, "class": classes.get(tool, "ask"), "args": args, "params": params,
             "hash": pin, "money": spec.get("money"), "shows": spec.get("shows")}
        if usage is None and tree is None:
            usage, tree = await limits_now(conn)
        verdict = D.admit(caller, t, grants, pins, rules, usage or {}, tree or {})
        if verdict["do"] == "deny":
            return verdict
        if verdict["do"] == "approve":
            h = D.call_hash(plugin, tool, args)
            aid = await conn.fetchval(ASK, plugin, tool, h, pin, json.dumps(verdict["card"]), caller["entity"])
            if aid is None:                       # this exact call already waits on a human: the same card, once
                aid = await conn.fetchval("SELECT id FROM plugin_approvals WHERE tenant = cog.tenant() AND call_hash = $1 AND pin = $2 AND "
                                          "approved_at IS NULL AND declined_at IS NULL AND used_at IS NULL", h, pin)
            elif await conn.fetchval("SELECT count(*) FROM plugin_approvals WHERE tenant = cog.tenant() AND asked_by = $1 AND approved_at IS NULL "
                                     "AND declined_at IS NULL AND used_at IS NULL", caller["entity"]) > PENDING_MAX:
                await conn.execute("DELETE FROM plugin_approvals WHERE id = $1", aid)
                return {"do": "deny", "why": f"{caller['entity']} already has {PENDING_MAX} approvals waiting"}
            return {**verdict, "approval": aid}
        if BEFORE_REDEEM is not None:              # a test's await point between the snapshot and the redeem (G3)
            await BEFORE_REDEEM(conn)
        call_id = await redeem(conn, caller, plugin, tool, args, verdict, allowance, t["class"], pin, trigger)
        if call_id is None:
            return {"do": "deny", "why": "another call used this approval or allowance first"}
        started, ok, status, out = time.monotonic(), False, None, None
        unknown = t["class"] != "readonly"        # a side effect that may have run after we stopped waiting
        try:
            res = await asyncio.wait_for(s.call_tool(tool, args), timeout)
            out = _strip(res.model_dump(mode="json", exclude_none=True), login.secrets_of(plugin))
            ok = not out.get("isError")
        except asyncio.TimeoutError:
            ok = None if unknown else False
            out = {"isError": True, "content": [{"type": "text", "text": f"timed out after {timeout:.0f}s" + (
                ": the outcome is UNKNOWN (it may have run). Don't retry; check with the publisher (the order, the "
                "payment) first. A retry needs a new approval." if unknown else "")}]}
        except Exception as e:  # noqa: BLE001 — the ledger row must close whatever the plugin did
            status = getattr(getattr(e, "response", None), "status_code", None)
            ok = None if unknown and status is None else False
            out = {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}" + (
                ": the outcome is UNKNOWN; check before retrying" if ok is None else "")}]}
        finally:
            await conn.execute(CLOSE, call_id, int((time.monotonic() - started) * 1000), ok, status,
                               len(json.dumps(out)) if out is not None else 0)
        lt = next((x for x in listed if x["name"] == tool), {})
        if ok and lt.get("ui") and caller.get("via") == "agent":   # a card: what the person will see, pinned (§8b)
            import hashlib
            import secrets
            cid = await conn.fetchval(CARD, plugin, tool, lt["ui"], hashlib.sha256(ui_pages[lt["ui"]]).hexdigest(), pin,
                                      caller["entity"], json.dumps(args), json.dumps(out), secrets.token_urlsafe(24))
            return {**verdict, "result": out, "ui_card": cid}
        return {**verdict, "result": out}


class CallFailed(Exception):
    """A channel call that didn't happen, or that the plugin says failed: why, in a line."""


async def channel_call(conn, entry: dict, where: dict, tool: str, args: dict, agent: str = "") -> dict:
    """One of a channel's fixed calls (send, edit, …), as core's channel door: admitted, pinned, on the ledger, and charged
    to the agent whose words it carries (§11: a chatty agent's cost never hides under core); core's own notes to core."""
    from .channel import result_of
    acc, pid = entry.get("accepted") or {}, entry["id"]
    out = await run(conn, {"entity": f"agent:{agent}" if agent else "core:channel", "agent": agent or "core", "via": "channel",
                           "channel_of": pid}, entry, tool, args, where=where, classes=acc.get("classes") or {},
                    pins={pid: acc["pin"]} if acc.get("pin") else {}, grants={pid})
    if out.get("do") != "call" or (out.get("result") or {}).get("isError"):
        raise CallFailed(out.get("why") or f"{pid}.{tool} failed")
    return result_of(out["result"])


async def send_without_ledger(entry: dict, where: dict, chat: str, text: str) -> None:
    """The one send that needs no database: core's own word that the database is gone. The owner's acceptance is still
    asked (the pin, from the store's file); what it can't do is write its ledger row, so its caller does once it can (OWED)."""
    from . import runtime
    if not runtime.networked(entry):
        raise CallFailed(f"{entry['id']} is off or waits for the owner's review")
    async with session(where) as s:
        pin, _ = await pin_now(s, _tools(await asyncio.wait_for(s.list_tools(), TIMEOUT)))
        if pin != entry["accepted"]["pin"]:
            raise CallFailed(f"{entry['id']}'s tools changed since the owner accepted them")
        res = await asyncio.wait_for(s.call_tool("send", {"chat": chat, "text": text}), TIMEOUT)
    if res.isError:
        raise CallFailed(f"{entry['id']}.send failed")


OWED = """INSERT INTO plugin_calls (ts, caller, via, plugin, tool, call_hash, class, basis, ms, ok)
  VALUES ($1, 'core:alarm', 'channel', $2, 'send', $3, 'send', 'channel', 0, true)"""
CARD = """INSERT INTO plugin_cards (key, plugin, tool, uri, page_sha, pin, made_by, args, result)
  VALUES ($9, $1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb) RETURNING key"""
RUNNING_SQL = """SELECT EXISTS (SELECT 1 FROM plugin_calls WHERE tenant = cog.tenant() AND trigger = %s AND ms IS NULL
  AND ts > now() - make_interval(secs => %s))"""


def running_bound(timeout: float = TIMEOUT) -> float:
    """How long an open call counts as running: the timeout plus slack. Past it, a killed gateway's row no longer holds
    the trigger (the stuck-guard direction is the one to avoid)."""
    return timeout * 2 + 30
