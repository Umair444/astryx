"""astryx · plugins · decide: the plugin system's decisions (docs/design/plugins.md §2), every one a pure function.

    plan(manifest, policy, installed, origin)  -> {"ok": True, …the install} | {"ok": False, "why": […]}     §4
    pin(tools_listed, skills)                  -> hex                                                       §4
    classes(manifest, owner, origin)           -> {tool: readonly | send | spend | delete | ask}            §4
    admit(caller, tool, grants, pins, law, usage, tree)  -> {"do": call | approve | deny, "why": …}         §5
    light(recent_calls)                        -> ok | relogin | limited | unknown                          §9
    due(trigger, now, stats)                   -> (bool, why)                                               §6
    rows_of(result)                            -> [rows] | None (failed): what pulse's watch folds          §6
                                                  (wake = astryx.pulse.watch.step over them: one fold for SQL and tools)

No I/O, no clock, no globals: the caller reads the rows, these decide, the caller acts. Dicts in, dicts out, so a
test is a literal and a log line is the decision itself."""
from __future__ import annotations

import hashlib
import json

from . import manifest as M

ORIGINS = ("repo", "org", "catalog", "sideload")      # shipped in astryx · written by the org · a signed catalog · a folder or URL
TRUSTED = ("repo", "org")                             # may run as a plain process (§5: same-uid is detection-grade)


# ------------------------------------------------------------------------------------------------------------ plan
def plan(manifest, policy: dict, installed: list[dict], origin: str) -> dict:
    """What installing `manifest` means here, or why not.

    policy     {"sideload": bool}                      the org's (on the public site, the root org's) rules
    installed  [{"id", "version", "person"?, "thread"?, "core"?}]  every installed plugin AND every built-in channel
               ("core": true, its name as id, its prefixes), so a plugin can never take a name or a prefix another row
               holds; a plugin of a built-in channel's own name and historic prefix is that channel's plugin (§10)
    origin     one of ORIGINS"""
    errs = M.validate(manifest)
    if errs:
        return {"ok": False, "why": errs}
    m = M.normalize(manifest)
    why: list[str] = []
    if origin not in ORIGINS:
        why.append(f"origin: one of {', '.join(ORIGINS)}")
    if origin == "sideload" and not policy.get("sideload"):
        why.append("this org doesn't allow sideloaded plugins")
    rt = M.runtime(m)
    if rt == "process" and origin not in TRUSTED:
        why.append("a plugin from outside runs as a container or hosted, never as a plain process here")
    same = next((r for r in installed if r.get("id") == m["id"] and not r.get("core")), None)
    if same and same.get("version") == m["version"]:
        why.append(f"{m['id']} {m['version']} is already installed")
    ch = M.channel_fields(m) if M.is_channel(m) else None
    if ch:
        for r in installed:
            if r.get("id") == m["id"]:
                continue
            if r.get("id") == ch["name"] or ch["person"] in (r.get("person"), r.get("thread")) \
                    or ch["thread"] in (r.get("person"), r.get("thread")):
                why.append(f"its name or prefix is {r.get('id')}'s")
    if why:
        return {"ok": False, "why": why}
    src = m.get("source") or {}
    fetch = ({"git": src["git"], "commit": src["commit"]} if "git" in src else
             {"package": src["package"], "sha256": src["sha256"]} if "package" in src else
             {"path": src["path"]} if "path" in src else
             {"image": m["mcp"]["container"]["image"], "digest": m["mcp"]["container"]["digest"]} if rt == "container" else
             {})
    warnings = []
    if rt == "hosted" and any(t.get("readonly") for t in m.get("tools", {}).values()):
        warnings.append("read-only is the publisher's word: we can't see their server, so binding one of these "
                        "tools to a trigger is trust in the publisher")
    if rt == "container" and m.get("hosts"):
        warnings.append("hosts is a declaration for a container until an egress filter exists")
    if origin == "sideload":
        warnings.append("unverified: no catalog vouches for this plugin")
    return {"ok": True, "id": m["id"], "version": m["version"], "runtime": rt, "fetch": fetch,
            "build": rt == "container" and ("git" in src or "path" in src), "update": bool(same),
            "channel": ch, "proposed": {t: _proposal(v) for t, v in m.get("tools", {}).items()},
            "triggers": m.get("triggers", []), "senses": m.get("senses", []), "warnings": warnings}


def _proposal(t: dict) -> str:
    return "readonly" if t.get("readonly") else t.get("effect", "ask")


# ------------------------------------------------------------------------------------------------------------- pin
def pin(tools_listed: list[dict], skills: dict[str, bytes], ui_pages: dict[str, bytes] | None = None) -> str:
    """One hash over what a plugin tells agents and people: each tool's name, description and input schema (as its
    server lists them), each skill's bytes, and each card page's (ui://) bytes. A change to any of them is a change the
    owner accepts before the next call. For a hosted server this covers what it served when checked (detection)."""
    tools = sorted(({"name": t.get("name"), "description": t.get("description") or "",
                     "inputSchema": t.get("inputSchema") or {},
                     **({"ui": t.get("ui"), "visibility": t.get("visibility")} if t.get("ui") or t.get("visibility") else {})}
                    for t in tools_listed), key=lambda t: str(t["name"]))
    body = {"tools": tools, "skills": {p: hashlib.sha256(b).hexdigest() for p, b in sorted(skills.items())},
            "ui": {p: hashlib.sha256(b).hexdigest() for p, b in sorted((ui_pages or {}).items())}}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# --------------------------------------------------------------------------------------------------------- classes
def classes(manifest, owner: dict[str, str], origin: str) -> dict[str, str]:
    """Each tool's class as admit reads it. The owner's word wins; the publisher's proposal stands only for code
    astryx or the org wrote; anything else the owner hasn't classified is "ask" (approval on every call)."""
    m = M.normalize(manifest)
    out = {}
    for t, v in m.get("tools", {}).items():
        if t in owner:
            out[t] = owner[t]
        else:
            out[t] = _proposal(v) if origin in TRUSTED else "ask"
    return out


CLASSES = {"readonly": "only reads", "send": "reaches someone", "spend": "moves money", "delete": "removes something",
           "ask": "asks the owner every time"}


def tool_hash(t: dict) -> str:
    """One listed tool, as the owner accepted it: its name, description, input schema and, for a card, its page."""
    body = {"name": t.get("name"), "description": t.get("description") or "", "inputSchema": t.get("inputSchema") or {},
            **({"ui": t.get("ui"), "visibility": t.get("visibility")} if t.get("ui") or t.get("visibility") else {})}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def review(manifest, listed: list[dict], accepted: dict, origin: str, now_pin: str | None = None) -> dict:
    """What the owner sees before accepting (§4): what the server lists NOW, its pin, and per tool its proposed class,
    the class the owner gave it, whether it CHANGED since then, and what to pre-fill. A changed or new tool is never
    pre-filled with its old class (a rug pull keeps a tool's name and changes what it does underneath: one click must
    not ratify "only reads" for it; abstractor-1 U1): it starts at its proposal, which is "ask" outside the trusted
    origins. An acceptance kept without per-tool hashes counts every tool as changed once the pin moved. Pure."""
    m = M.normalize(manifest)
    acc = accepted or {}
    proposed = classes(manifest, {}, origin)
    had, hashes = acc.get("classes") or {}, acc.get("tools")
    now = now_pin or pin(listed, {})              # now_pin: gateway.pin_now's, which covers the card pages too
    moved = now != acc.get("pin")
    out = []
    for t in listed:
        n = t["name"]
        changed = n not in had or (moved and (hashes is None or hashes.get(n) != tool_hash(t)))
        cur = had.get(n)
        out.append({"name": n, "description": t.get("description") or "",
                    "params": sorted(((t.get("inputSchema") or {}).get("properties") or {}).keys()),
                    "proposed": proposed.get(n, "ask"), "current": cur, "changed": bool(acc.get("pin")) and changed,
                    "pick": proposed.get(n, "ask") if changed or cur is None else cur,
                    "money": ((m.get("tools") or {}).get(n) or {}).get("money")})
    names = {t["name"] for t in listed}
    return {"pin": now, "accepted": acc.get("pin") or "", "changed": moved, "tools": out,
            "added": sorted(names - set(had)) if had else [], "removed": sorted(set(had) - names)}


def acceptable(manifest, listed: list[dict], shown_pin: str, chosen: dict[str, str], now_pin: str | None = None) -> str:
    """Why the owner's accept can't stand ("" = it can): it must be for the pin the server lists NOW (the tools moved
    while the owner looked: review again), classify every tool listed and nothing else, with a known class, and a spend
    only for a tool whose money block says what it spends (admit refuses a spend without one anyway). Pure."""
    if shown_pin != (now_pin or pin(listed, {})):
        return "its tools changed while you looked: review it again"
    names = {t["name"] for t in listed}
    if set(chosen) != names:
        return "classify every tool it lists, and only those"
    bad = sorted(t for t, c in chosen.items() if c not in CLASSES)
    if bad:
        return f"a class is one of {', '.join(CLASSES)} ({', '.join(bad)})"
    tools = M.normalize(manifest).get("tools") or {}
    spend = sorted(t for t, c in chosen.items() if c == "spend" and not (tools.get(t) or {}).get("money"))
    if spend:
        return f"a spend needs the tool's money block in the manifest ({', '.join(spend)})"
    return ""


# ----------------------------------------------------------------------------------------------------------- admit
def call_hash(plugin: str, name: str, args: dict) -> str:
    """The exact call an approval binds: the tool and its arguments, canonical. A changed argument is a new call."""
    body = json.dumps({"tool": f"{plugin}.{name}", "args": args}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def money(spec: dict | None, args: dict) -> tuple[int, str] | None:
    """(minor units, currency) of a spend call, from its tool's `money` block; None when the tool declares none or the
    call doesn't carry a whole number. A literal ISO code (PKR) is the currency itself; otherwise it names an argument."""
    if not spec:
        return None
    amount = args.get(spec.get("amount"))
    cur = spec.get("currency", "")
    cur = cur if M.ISO.fullmatch(cur) else args.get(cur)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0 or not isinstance(cur, str) \
            or not M.ISO.fullmatch(cur):
        return None
    return amount, cur


def admit(caller: dict, tool: dict, grants: set[str], pins: dict[str, str], law: dict, usage: dict,
          tree: dict) -> dict:
    """May this call happen now?

    caller  {"entity": "agent:x" | "member:y" | "person:z", "agent": "x", "via": "agent" | "pulse" | "sense" | "card" | "channel",
             "card_of": the plugin whose card asked (the host knows the frame), "channel_of": the channel plugin
             core's host is delivering for}   from the transport, never an argument
    tool    {"plugin", "name", "class", "hash", "args", "params", "money"?}  class from classes(); hash = pin() of
            what the server lists now; params = the argument names its pinned inputSchema declares; money = the
            tool's manifest `money` block (§8b)
    grants  the plugins the caller is granted
    pins    {plugin: the hash the owner accepted}
    law     {"approved": [{"id": row id, "hash": call_hash(...)}, …] the UNUSED approval rows (single-use: the
             effect layer consumes the returned id atomically with the call, and no row consumed = no call),
             "allowance": {"left": calls} | {"left_minor": int, "currency": "PKR"}, with "covers": [entities]
             | None}   the owner's rows; an allowance applies only to a caller at or under an entity it covers
    usage   {entity: {"calls": n, …}} today, rolled up (core.limits.rollup); a limited entity with no reading waits
    tree    core.limits.tree_of: {entity: {"parents": [...], "calls": int | None, "tokens": int | None}}"""
    p, name, cls = tool.get("plugin"), tool.get("name"), tool.get("class", "ask")
    if p not in grants:
        return {"do": "deny", "why": f"{caller.get('agent') or caller.get('entity')} isn't granted {p}"}
    if pins.get(p) is None or tool.get("hash") != pins[p]:
        return {"do": "deny", "code": "pin", "why": f"{p}'s tools changed since the owner accepted them: waiting on the owner"}
    if str(name).startswith(M.CORE):
        return {"do": "deny", "why": f"{name} is core's own call, never a tool"}
    via = caller.get("via")
    if via not in ATTENDED + UNATTENDED + CORE:
        return {"do": "deny", "why": f"an unknown door ({via!r}) is denied"}
    if via == "card" and (not caller.get("card_of") or caller["card_of"] != p):
        return {"do": "deny", "why": "a card reaches only its own plugin's tools"}
    if via == "channel" and (caller.get("channel_of") != p or name not in M.CHANNEL_TOOLS):
        return {"do": "deny", "why": "core's channel host reaches only its own channel's fixed calls"}
    if via in UNATTENDED and cls != "readonly":
        return {"do": "deny", "why": f"no human is behind a {via} call, so it reaches only read-only tools; "
                                    f"{p}.{name} is {cls}"}
    extra = sorted(set(tool.get("args") or {}) - set(tool.get("params") or ()))
    if extra:
        return {"do": "deny", "why": f"arguments its pinned schema doesn't declare: {', '.join(map(repr, extra))}"}
    over = _over(caller.get("entity"), usage, tree)
    if over:
        return {"do": "deny", "why": over}
    if cls == "readonly" or via == "channel":     # a channel's reply already passed the wire's door (§8)
        return {"do": "call", "why": ""}
    amt = money(tool.get("money"), tool.get("args") or {})
    if cls == "spend" and not tool.get("money"):
        return {"do": "deny", "why": "a spend with no money block: core can't show what it spends, so there is "
                                     "nothing honest to approve (the owner declares its money block at install)"}
    if cls == "spend" and not amt:
        return {"do": "deny", "why": "the amount isn't a whole number in minor units with a currency, so it can't be "
                                     "shown honestly or approved"}
    h = call_hash(p, name, tool.get("args") or {})
    row = next((r for r in law.get("approved") or () if r.get("hash") == h), None)
    if row:
        return {"do": "call", "why": "approved", "approval": row.get("id")}
    allow = law.get("allowance") or {}
    if allow and not covered(caller.get("entity"), allow.get("covers"), tree):
        allow = {}                  # an allowance is the owner's money for those it names, never a card viewer's
    if cls == "spend":
        if amt and allow.get("currency") == amt[1] and amt[0] <= int(allow.get("left_minor", 0)):
            return {"do": "call", "why": "within the owner's allowance", "charge": amt}
    elif cls in ("send", "delete") and int(allow.get("left", 0)) > 0:
        return {"do": "call", "why": "within the owner's allowance", "charge_call": True}
    return {"do": "approve", "why": f"{p}.{name} is {cls}: it needs approval", "card": render(tool)}


def render(tool: dict) -> list[tuple[str, str]]:
    """What core's own Approve shows, outside any frame (§8b): EVERY argument of the actual call. For a spend, core's
    money line is always first (formatted from its declared units, never the raw number), then the payee if declared,
    then the tool's `shows`, then the rest. A string is shown quoted, as data, with control and format characters
    (bidi overrides, zero-widths) removed, so no argument can pose as core's text or reorder what is read."""
    args, spec = tool.get("args") or {}, tool.get("money") or {}
    amt = money(spec, args)
    lead = [a for a in (spec.get("amount"), spec.get("payee")) if amt and a in args]
    first = [a for a in (tool.get("shows") or []) if a in args and a not in lead]
    rest = sorted(a for a in args if a not in lead and a not in first)
    out = [("unclassified", "core doesn't know what this does")] if tool.get("class") == "ask" else []
    for a in lead + first + rest:
        if amt and a == spec.get("amount"):
            mu = int(spec.get("minor_units", 0))
            v = f"{amt[1]} {amt[0] // 10 ** mu:,}" + (f".{amt[0] % 10 ** mu:0{mu}d}" if mu else "")
        elif isinstance(args[a], str):
            v = json.dumps(_clean(args[a]), ensure_ascii=False)
        else:
            v = _clean(json.dumps(args[a], ensure_ascii=False))
        out.append((_clean(a), v))
    return out


def _clean(text: str) -> str:
    import unicodedata
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cf"))


def covered(entity, covers, tree: dict) -> bool:
    """May this caller spend the owner's allowance? Decided by the caller's OWN kind, never by node names, so an
    unknown kind or a new grouping falls on the safe side: an `agent:` under a covered node, or a `member:` the
    allowance names itself. A person (a customer on a card) never, and nor does any other kind."""
    covers = set(covers or ())
    kind = str(entity or "").split(":", 1)[0]
    if kind == "agent":
        return bool(set(_ancestors(entity, tree)) & covers)
    if kind == "member":
        return entity in covers
    return False


def payer_tool(spec: dict | None, cls: str) -> str:
    """Why a tool can't be one people pay from their own account ("" = it can): a SPEND whose money block names the
    `payer` argument (plugins §8b, abstractor-1 P1). Reads need no such row; nothing else lets a stranger act. Pure."""
    if cls != "spend":
        return "only a spend can be paid by its payer; for anything else a stranger has nothing at stake"
    m = (spec or {}).get("money") or {}
    if not m.get("payer"):
        return "its money block names no payer argument, so whose account pays isn't said"
    return ""


def carries_login(entity: str) -> bool:
    """May a call by `entity` carry the org's credential at a publisher (§15 login)? An ALLOWLIST of the org itself
    (abstractor-1 L1): its agents, the owner, core's channel door, and a card viewed by the owner or a member (attended:
    an effect waits for the owner). Every other kind, a person, a guest, a peer, any kind added later, carries
    nothing. Pure."""
    import re
    e = str(entity or "")
    return bool(re.fullmatch(r"agent:[^/\s]+|owner|core:channel|card:\d+/(owner|member:[^/\s]+)", e))


def sign_in(answer) -> dict:
    """A `login: qr` plugin's answer to core's astryx_sign_in, checked: {"state", "code", "account"}. `state` is unlinked |
    waiting | linked, or core's own `unreachable` for anything else, so a plugin that is down never reads as unlinked.
    `code` (to draw) only while waiting; `account` is the plugin's words, bounded. Pure."""
    a = answer if isinstance(answer, dict) else {}
    if a.get("state") not in ("unlinked", "waiting", "linked"):
        return {"state": "unreachable", "code": None, "account": None}
    text = lambda k, most: _clean(a[k])[:most] or None if isinstance(a.get(k), str) else None  # noqa: E731
    code = text("code", 2001) if a["state"] == "waiting" else None      # a QR code holds a little more than 2000
    return {"state": a["state"], "code": code if code and len(code) <= 2000 else None, "account": text("account", 80)}


def may_decide(asked_by: str, decider: str, people_tool: bool) -> bool:
    """Who may decide an approval (plugins §8b, abstractor-1 70086). The owner decides any (never one the owner's own
    entity asked). A person decides only one THEIR view of a card asked (`card:<id>/person:<x>` for `person:<x>`), and
    only for a tool the owner opened to people (`people_tool`: a for_people spend with a payer). Nobody else. Pure."""
    if decider == "owner":
        return asked_by != "owner"
    if decider.startswith("person:") and people_tool:
        return asked_by.startswith("card:") and asked_by.endswith("/" + decider)
    return False


ATTENDED = ("agent", "card")        # approvals reach a human: an agent's turn, a card's page (its own plugin only, §8b)
UNATTENDED = ("pulse", "sense")     # no human is: read-only tools only; any other door is denied (fails closed)
CORE = ("channel",)                 # core's channel host: its own channel's fixed calls only (§8), no approval asked


def _ancestors(entity, tree: dict) -> list:
    from astryx.core import limits as L
    return L.ancestors(entity, tree)


def _over(entity, usage: dict, tree: dict) -> str:
    """The first of `entity` and its ancestors with no calls left today, in words; "" = room everywhere (§11)."""
    from astryx.core import limits as L
    return L.over(entity, usage, tree, "calls")


# ----------------------------------------------------------------------------------------------------------- light
def light(recent_calls: list[dict]) -> str:
    """A login's state from the calls that used it, newest first ({"ok": bool, "status": int | None}). A failure
    that says nothing about the login (a 500, a timeout) is skipped: it doesn't turn a working login red."""
    for c in recent_calls:
        if c.get("ok"):
            return "ok"
        if c.get("status") in (401, 403) or c.get("state") == "auth_rejected":
            return "relogin"
        if c.get("status") == 429 or c.get("state") == "limited":
            return "limited"
    return "unknown"


def light_of(readings: list[dict]) -> str:
    """A harness login's light from its newest usage readings (newest first, {"state", "h5"}): fresh is ok, or limited
    when its 5-hour window is full; auth_rejected is relogin (a Claude session that needs /login); a reading that says
    nothing about the login (unavailable) is skipped. The same rule as a plugin login's (light)."""
    calls = []
    for r in readings:
        if r.get("state") == "auth_rejected":
            calls.append({"ok": False, "state": "auth_rejected"})
        elif r.get("state") == "fresh":
            full = r.get("h5") is not None and float(r["h5"]) >= 100
            calls.append({"ok": False, "state": "limited"} if full else {"ok": True})
        else:
            calls.append({"ok": False})
    return light(calls)


# ------------------------------------------------------------------------------------------------------------- due
K = 4                     # a trigger never fires faster than K × its tool's measured average latency (the owner's rule)
BACKOFF_MAX = 3600        # seconds: repeated failures double the wait, up to an hour; a trigger is never deleted


def due(trigger: dict, now: float, stats: dict) -> tuple[bool, str]:
    """Should pulse call this trigger's tool now? (§6) Times are epoch seconds.

    trigger  {"schedule": cron | None, "next_fire": epoch | None}   a schedule's due time is pulse's cron claim
    stats    {"avg_ms": the gateway's moving average | None, "last_start": epoch | None, "running": bool,
              "fails": consecutive failures, "in_flight": the org's trigger calls running, "ceiling": the org's cap}"""
    if stats.get("running"):
        return False, "its last call is still running"
    if int(stats.get("in_flight", 0)) >= int(stats.get("ceiling", 1 << 30)):
        return False, "the org's trigger calls in flight are at its ceiling"
    last = stats.get("last_start")
    fails = int(stats.get("fails", 0))
    if fails and last is not None and now < last + min(60 * 2 ** (fails - 1), BACKOFF_MAX):
        return False, f"backing off after {fails} failures"
    avg = stats.get("avg_ms")
    if avg and last is not None and now < last + K * avg / 1000:
        return False, f"its tool takes {avg / 1000:.1f}s; it fires at most every {K * avg / 1000:.0f}s"
    if trigger.get("schedule"):
        nf = trigger.get("next_fire")
        return (nf is not None and now >= nf), "" if nf is not None and now >= nf else "not yet"
    return True, ""


def rows_of(result) -> list | None:
    """A tool's result as the rows a watch folds: structured rows as they are; a dict with "rows"; MCP text content as
    one row per non-empty text; nothing for an empty result. Empty = no wake, as for an empty SQL result. None = the
    call FAILED (MCP's isError): a failure counts toward due()'s backoff and never wakes anyone with its error text."""
    if result is None:
        return []
    if isinstance(result, dict) and result.get("isError"):
        return None
    if isinstance(result, dict):
        if isinstance(result.get("structuredContent"), (list, dict)):
            return rows_of(result["structuredContent"])
        if isinstance(result.get("rows"), list):
            return list(result["rows"])
        if isinstance(result.get("content"), list):
            return [c["text"] for c in result["content"]
                    if isinstance(c, dict) and c.get("type") == "text" and str(c.get("text", "")).strip()]
        return [result] if result else []
    if isinstance(result, list):
        return [r for r in result if r not in (None, "", [], {})]
    if isinstance(result, str):
        return [result] if result.strip() else []
    return [result]
