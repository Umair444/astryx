"""astryx · plugins · decide: the plugin system's decisions (docs/design/plugins.md §2), every one a pure function.

    plan(manifest, policy, installed, origin)  -> {"ok": True, …the install} | {"ok": False, "why": […]}     §4
    pin(tools_listed, skills)                  -> hex                                                       §4
    classes(manifest, owner, origin)           -> {tool: readonly | send | spend | delete | ask}            §4
    admit(caller, tool, grants, pins, law, usage, tree)  -> {"do": call | approve | deny, "why": …}         §5
    light(recent_calls)                        -> ok | relogin | limited | unknown                          §9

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
def pin(tools_listed: list[dict], skills: dict[str, bytes]) -> str:
    """One hash over what a plugin tells agents: each tool's name, description and input schema (as its server lists
    them), and each skill's bytes. A change to any of them is a change the owner accepts before the next call."""
    tools = sorted(({"name": t.get("name"), "description": t.get("description") or "",
                     "inputSchema": t.get("inputSchema") or {}} for t in tools_listed), key=lambda t: str(t["name"]))
    body = {"tools": tools, "skills": {p: hashlib.sha256(b).hexdigest() for p, b in sorted(skills.items())}}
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


# ----------------------------------------------------------------------------------------------------------- admit
def admit(caller: dict, tool: dict, grants: set[str], pins: dict[str, str], law: dict, usage: dict,
          tree: dict) -> dict:
    """May this call happen now?

    caller  {"entity": "agent:x" | "member:y", "agent": "x", "via": "agent" | "pulse" | "sense"}   from the transport
    tool    {"plugin", "name", "class", "hash"}      class from classes(); hash = pin() of what the server lists now
    grants  the plugins the acting agent is granted
    pins    {plugin: the hash the owner accepted}
    law     {"approved": bool (an approval row for this call), "allowance": {"left": int} | None (the owner's row)}
    usage   {entity: units used this period}; an entity with a limit and no reading → the call waits (fails closed)
    tree    {entity: {"parent": entity | None, "limit": int | None}}"""
    p, name, cls = tool.get("plugin"), tool.get("name"), tool.get("class", "ask")
    if p not in grants:
        return {"do": "deny", "why": f"{caller.get('agent')} isn't granted {p}"}
    if pins.get(p) is None or tool.get("hash") != pins[p]:
        return {"do": "deny", "why": f"{p}'s tools changed since the owner accepted them: waiting on the owner"}
    if caller.get("via") == "pulse" and cls != "readonly":
        return {"do": "deny", "why": f"a trigger binds only a read-only tool; {p}.{name} is {cls}"}
    over = _over(caller.get("entity"), usage, tree)
    if over:
        return {"do": "deny", "why": over}
    if cls == "readonly":
        return {"do": "call", "why": ""}
    if law.get("approved"):
        return {"do": "call", "why": "approved"}
    allow = law.get("allowance")
    if allow and cls != "ask" and int(allow.get("left", 0)) > 0:
        return {"do": "call", "why": "within the owner's allowance"}
    return {"do": "approve", "why": f"{p}.{name} is {cls}: it needs the owner's approval"}


def _over(entity, usage: dict, tree: dict) -> str:
    """The first of `entity` and its ancestors with no room left, in words; "" = room everywhere."""
    seen = set()
    while entity is not None and entity not in seen:
        seen.add(entity)
        node = tree.get(entity) or {}
        limit = node.get("limit")
        if limit is not None:
            if entity not in usage:
                return f"{entity}'s usage can't be read, so the call waits"
            if usage[entity] >= limit:
                return f"{entity} has used its limit ({usage[entity]} of {limit})"
        entity = node.get("parent")
    return ""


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
