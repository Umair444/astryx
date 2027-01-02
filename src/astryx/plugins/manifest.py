"""astryx · plugins · manifest: the astryx-plugin.json schema (docs/design/plugins.md §4) and its one validator.

Pure and dependency-free: the channel table imports it, and hooks import the table. `normalize` reads a schema-1 file
(#34's channel manifests) as schema 2; `validate` returns every problem it finds, in order ([] = valid).

    {
      "schema": 2,
      "id": "foodpanda", "name": "Foodpanda", "version": "1.0.0", "publisher": "foodpanda.pk",
      "description": "…", "icon": "icon.svg", "readme": "README.md", "shelves": ["food"],
      "mcp":      {"url": "https://…"} | {"command": ["python3", "server.py"]}
                  | {"container": {"image": "…", "digest": "sha256:…", "port": 8080, "memory": "256m", "cpus": 0.5}},
      "source":   {"git": "https://…", "commit": "<40 hex>"} | {"package": "https://…", "sha256": "<64 hex>"}
                  | {"path": "<a local folder>"},                     a sideload
      "tools":    {"<name>": {"readonly": true} | {"effect": "send" | "spend" | "delete", "shows": [<args>],
                                            "money": {"amount": <arg>, "currency": <arg> | "PKR", "minor_units": 2,
                                                      "payee": <arg>}} | {}},
      "triggers": [{"name": "…", "tool": "<a tool>", "schedule": "<cron>", "tz": "…", "args": {…}}],
      "senses":   [{"name": "…", "tool": "<a tool>"}],
      "skills":   ["skills/x.md"],
      "login":    {"kind": "oauth", "scopes": […]} | {"kind": "qr" | "key" | "none"},
      "settings": [{"key": "…", "type": "string" | "secret" | "bool" | "number" | "choice" | "url", "label": "…"}],
      "hosts":    ["api.example.com", "*.example.com"],
      "inbound":  "none" | "webhook" | "connection",
      "channel":  {"title", "person", "thread", "group", "dm", "capabilities", "markup", "link", "numbers",
                   "edit_window": <seconds a message stays editable>, "tombstones": <an unsend leaves a trace>},
      "notice":   "what the owner must know before turning it on"
    }

`tools` is the publisher's PROPOSAL (§4): the owner classifies at install, and admit reads the owner's classification.
A channel's name IS the plugin's id: its provider name, the from_org its messages carry, its people's channel. The id
rules keep every name safe to splice into SQL and unit names (lowercase letters, digits, dashes)."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

SCHEMA = 2
CAPABILITIES = ("edit", "unsend", "typing", "react", "poll", "media", "inbound", "contacts")
LOGINS = ("oauth", "qr", "key", "none")
EFFECTS = {"send": "reaches someone", "spend": "moves money", "delete": "removes something"}
INBOUND = ("none", "webhook", "connection")
SETTING_TYPES = ("string", "secret", "bool", "number", "choice", "url")
MARKUPS = {"plain": "", "markdown": "**", "whatsapp": "*"}      # how the sender's name is bolded (bridges.common.signed)
LINKS = ("reply", "code", "")

ID = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")                     # a tool's, trigger's or sense's name
PREFIX = re.compile(r"[a-z]{2,4}")
SEMVER = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")
SETTING_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
SETTING_REF = re.compile(r"\$setting\.([a-z][a-z0-9_]{0,40})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"(?:[a-z0-9][a-z0-9.-]{0,100}(?::[0-9]{1,5})?/)?[a-z0-9][a-z0-9._/-]{0,200}(?::[A-Za-z0-9._-]{1,128})?")
MEMORY = re.compile(r"[1-9][0-9]{0,5}[mg]")
HOST = re.compile(r"(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)+(:[0-9]{1,5})?")
CRON = re.compile(r"(\S+\s+){4}\S+")
ISO = re.compile(r"[A-Z]{3}")                                  # a currency code
HTTPS = re.compile(r"https://[^\s]{1,500}")

# the names a plugin can never take: core words and the channels astryx carries itself
CORE_NAMES = frozenset({"local", "owner", "frontend", "canvas", "sms", "email", "frontends", "plugin", "plugins",
                        "astryx", "seed", "web", "obs", "chat", "tier", "ear", "core", "pulse"})
# the channels astryx carries itself today (bridges/): a plugin of that exact name may hold its wire prefix, and only
# that one (old threads keep working, and no other plugin can read or pose as them)
HISTORIC = {"whatsapp": "wa", "telegram": "tg", "discord": "dc"}
# the wire's own prefixes that no channel row holds, each with the module that mints it: a channel plugin takes none of
# them, or its lane would claim (and its door refuse) rows that are the web chat's, the room's or arun's (abstractor-1
# Y1). tests/test_plugin_channel.py checks each minter still mints its prefix, and that every 2-4 letter prefix on the
# live wire (a thread's "<p>:", a name's "<p>-") is a channel's or one of these
WIRE_OWN = {"obs": "observatory/api/workspace.py", "chat": "observatory/api/main.py", "room": "src/astryx/hearing/room.py",
            "arun": "bridges/arun.py", "tier": "src/astryx/security/release.py", "plan": "src/astryx/workflow.py"}
# the tools every channel plugin answers, with the arguments core sends (§8); a channel lists the ones its
# capabilities need, under these names
CHANNEL_TOOLS = {"send": "always", "edit": "edit", "unsend": "unsend", "typing": "typing", "react": "react",
                 "poll": "poll"}
CORE = "astryx_"           # core's own questions to a plugin (gateway.ask) are named astryx_*; never one of its tools
ANSWERS = {"contacts": ("astryx_contacts", "astryx_chats", "astryx_history"), "sign-in": ("astryx_sign_in",)}   # by promise


def normalize(m):
    """A schema-1 manifest (#34) read as schema 2; anything else is returned as it is. Pure."""
    if not isinstance(m, dict) or m.get("schema") != 1:
        return m
    out = {k: v for k, v in m.items() if k not in ("schema", "kind", "runtime", "permissions", "setup", "auto_update")}
    out["schema"] = SCHEMA
    rt = m.get("runtime") if isinstance(m.get("runtime"), dict) else {}
    if rt.get("type") == "process":
        out["mcp"] = {"command": rt.get("command")}
        out["source"] = {"path": "."}                     # a schema-1 process plugin's code is its own folder
    elif rt.get("type") == "container":
        out["mcp"] = {"container": {k: v for k, v in rt.items() if k not in ("type", "shared")}}
    perms = m.get("permissions") if isinstance(m.get("permissions"), dict) else {}
    out["hosts"] = perms.get("hosts", [])
    setup = m.get("setup", "none")
    out["login"] = {"kind": {"token": "key", "qr": "qr", "oauth": "oauth"}.get(setup, "none")}
    out["inbound"] = "webhook" if perms.get("webhook") or setup == "webhook" else \
        ("connection" if m.get("kind") == "channel" else "none")
    if m.get("kind") == "channel" and isinstance(m.get("channel"), dict):
        caps = m["channel"].get("capabilities", [])
        out.setdefault("tools", {t: {"effect": "send"} for t, cap in CHANNEL_TOOLS.items()
                                 if cap == "always" or (isinstance(caps, list) and cap in caps)})
    return out


def _regex(v) -> str | None:
    """A chat-id pattern Python and Postgres both run anchored: no flags, no backreferences, no lookaround."""
    if not isinstance(v, str) or len(v) > 200:
        return "a string of at most 200 characters"
    if re.search(r"\(\?|\\[0-9kpPg]|'", v):
        return "no inline flags, lookaround, backreferences or quotes (Postgres runs it too)"
    try:
        re.compile(v)
    except re.error as e:
        return f"not a regex: {e}"
    return None


def _inside(v) -> bool:
    """A relative path inside the plugin."""
    return isinstance(v, str) and bool(v) and not v.startswith("/") and ".." not in v.split("/")


def _args_refs(v, out: list) -> None:
    """Every "$…" string in a trigger's arguments, at any depth."""
    if isinstance(v, str) and v.startswith("$"):
        out.append(v)
    elif isinstance(v, dict):
        for x in v.values():
            _args_refs(x, out)
    elif isinstance(v, list):
        for x in v:
            _args_refs(x, out)


def validate(m) -> list[str]:
    """Every problem with manifest `m` (schema 1 or 2), in order ([] = valid). Pure."""
    m = normalize(m)
    if not isinstance(m, dict):
        return ["the manifest is not a JSON object"]
    errs: list[str] = []
    err = errs.append

    def text(key, where=m, path="", limit=80, required=True):
        v = where.get(key)
        if v is None and not required:
            return None
        if not isinstance(v, str) or not v.strip():
            err(f"{path}{key}: required (text)")
            return None
        if len(v) > limit:
            err(f"{path}{key}: at most {limit} characters")
        return v

    if m.get("schema") != SCHEMA:
        err(f"schema: must be {SCHEMA} (or 1, a channel manifest)")
    pid = text("id")
    if pid is not None and not ID.fullmatch(pid):
        err("id: 3-32 lowercase letters, digits and dashes, starting with a letter")
    elif pid in CORE_NAMES:
        err(f"id: {pid!r} is a name astryx keeps for itself")
    text("name")
    text("publisher")
    text("description", limit=600)
    v = text("version")
    if v is not None and not SEMVER.fullmatch(v):
        err("version: semver (1.2.3)")
    for k in ("icon", "readme"):
        if k in m and not _inside(m[k]):
            err(f"{k}: a path inside the plugin")
    sh = m.get("shelves", [])
    if not isinstance(sh, list) or len(sh) > 5 or any(not isinstance(s, str) or not NAME.fullmatch(s) for s in sh):
        err("shelves: at most 5 lowercase labels")
    if not isinstance(m.get("notice", ""), str) or len(m.get("notice", "")) > 800:
        err("notice: at most 800 characters")

    # where the code is: exactly one of url, command, container
    mcp = m.get("mcp")
    where = [k for k in ("url", "command", "container") if isinstance(mcp, dict) and k in mcp]
    if len(where) != 1:
        err("mcp: exactly one of url (the publisher hosts it), command (a process) or container")
    elif where[0] == "url":
        if not isinstance(mcp["url"], str) or not HTTPS.fullmatch(mcp["url"]):
            err("mcp.url: an https URL")
    elif where[0] == "command":
        cmd = mcp["command"]
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
            err("mcp.command: the argv that starts it, run in the plugin's own folder")
    else:
        c = mcp["container"]
        if not isinstance(c, dict):
            err("mcp.container: an object")
        else:
            if not isinstance(c.get("image"), str) or not IMAGE.fullmatch(c["image"]):
                err("mcp.container.image: an image name")
            src = m.get("source") if isinstance(m.get("source"), dict) else {}
            if "git" not in src and "path" not in src and (not isinstance(c.get("digest"), str)
                                                           or not DIGEST.fullmatch(c["digest"])):
                err("mcp.container.digest: sha256:<64 hex> (a pulled image is pinned by digest; a built one by its "
                    "source's commit)")
            if "port" in c and (not isinstance(c["port"], int) or isinstance(c["port"], bool)
                                or not 1 <= c["port"] <= 65535):
                err("mcp.container.port: 1-65535")
            if "memory" in c and (not isinstance(c["memory"], str) or not MEMORY.fullmatch(c["memory"])):
                err("mcp.container.memory: like 256m or 1g")
            if "cpus" in c and (isinstance(c["cpus"], bool) or not isinstance(c["cpus"], (int, float))
                                or not 0 < c["cpus"] <= 4):
                err("mcp.container.cpus: more than 0, at most 4")

    # where it comes from: a hosted plugin has no source; the others exactly one
    src = m.get("source")
    if where and where[0] == "url":
        if src is not None:
            err("source: a hosted plugin (mcp.url) has none")
    elif where:
        kinds = [k for k in ("git", "package", "path") if isinstance(src, dict) and k in src]
        if src is None and where[0] == "container" and isinstance(mcp.get("container"), dict) \
                and DIGEST.fullmatch(str(mcp["container"].get("digest", ""))):
            pass                                                   # a pulled image: the digest is the pin
        elif len(kinds) != 1:
            err("source: exactly one of git (+ commit), package (+ sha256) or path (a sideload)")
        elif kinds[0] == "git":
            if not isinstance(src["git"], str) or not HTTPS.fullmatch(src["git"]):
                err("source.git: an https URL")
            if not isinstance(src.get("commit"), str) or not COMMIT.fullmatch(src["commit"]):
                err("source.commit: the 40-hex commit (never a branch or a tag)")
        elif kinds[0] == "package":
            if not isinstance(src["package"], str) or not HTTPS.fullmatch(src["package"]):
                err("source.package: an https URL")
            if not isinstance(src.get("sha256"), str) or not SHA256.fullmatch(src["sha256"]):
                err("source.sha256: 64 hex")
        elif not isinstance(src["path"], str) or not src["path"]:
            err("source.path: a folder")

    # tools: the publisher's proposal
    tools = m.get("tools", {})
    if not isinstance(tools, dict):
        err("tools: an object of tool name -> {readonly} or {effect}")
        tools = {}
    for name, t in tools.items():
        p = f"tools.{name}"
        if not NAME.fullmatch(str(name)):
            err(f"{p}: a tool name is lowercase letters, digits and _")
        if not isinstance(t, dict) or set(t) - {"readonly", "effect", "shows", "money"}:
            err(f"{p}: {{}}, {{\"readonly\": true}} or {{\"effect\": …}}")
            continue
        if "readonly" in t and not isinstance(t["readonly"], bool):
            err(f"{p}.readonly: true or false")
        if "effect" in t and t["effect"] not in EFFECTS:
            err(f"{p}.effect: one of {', '.join(EFFECTS)}")
        if t.get("readonly") and "effect" in t:
            err(f"{p}: read-only and an effect at once")
        if "shows" in t and ("effect" not in t or not isinstance(t["shows"], list) or not t["shows"]
                             or any(not isinstance(x, str) or not NAME.fullmatch(x) for x in t["shows"])):
            err(f"{p}.shows: an effect's argument names a human sees on core's Approve")
        mo = t.get("money")
        if mo is not None and (t.get("effect") != "spend" or not isinstance(mo, dict)
                               or not isinstance(mo.get("amount"), str) or not NAME.fullmatch(mo["amount"])
                               or ("payee" in mo and (not isinstance(mo["payee"], str) or not NAME.fullmatch(mo["payee"])))
                               or not isinstance(mo.get("currency"), str)
                               or not (ISO.fullmatch(mo["currency"]) or NAME.fullmatch(mo["currency"]))
                               or isinstance(mo.get("minor_units", 0), bool) or mo.get("minor_units", 0) not in range(5)):
            err(f"{p}.money: on a spend tool, {{amount: <arg>, currency: <arg> | PKR, minor_units: 0-4, payee?: <arg>}}")

    settings = m.get("settings", [])
    keys: set[str] = set()
    if not isinstance(settings, list):
        err("settings: a list")
        settings = []
    for i, s in enumerate(settings):
        p = f"settings[{i}]."
        if not isinstance(s, dict):
            err(f"settings[{i}]: an object")
            continue
        k = s.get("key")
        if not isinstance(k, str) or not SETTING_KEY.fullmatch(k):
            err(f"{p}key: lowercase letters, digits and _")
        elif k in keys:
            err(f"{p}key: {k!r} twice")
        else:
            keys.add(k)
        if s.get("type") not in SETTING_TYPES:
            err(f"{p}type: one of {', '.join(SETTING_TYPES)}")
        text("label", s, p)
        if s.get("type") == "choice" and (not isinstance(s.get("options"), list) or not s["options"]):
            err(f"{p}options: a choice needs its options")

    # triggers and senses: templates over the plugin's own tools
    for kind in ("triggers", "senses"):
        rows = m.get(kind, [])
        if not isinstance(rows, list):
            err(f"{kind}: a list")
            continue
        names: set[str] = set()
        for i, r in enumerate(rows):
            p = f"{kind}[{i}]."
            if not isinstance(r, dict):
                err(f"{kind}[{i}]: an object")
                continue
            n = r.get("name")
            if not isinstance(n, str) or not NAME.fullmatch(n):
                err(f"{p}name: lowercase letters, digits and _")
            elif n in names:
                err(f"{p}name: {n!r} twice")
            else:
                names.add(n)
            tool = r.get("tool")
            if kind == "triggers" and tool is None:
                pass                                               # a heartbeat: a schedule and no tool
            elif tool not in tools:
                err(f"{p}tool: one of this plugin's tools")
            elif kind == "triggers" and not tools[tool].get("readonly"):
                err(f"{p}tool: a trigger binds only a read-only tool")
            if kind == "triggers":
                if "schedule" in r and (not isinstance(r["schedule"], str) or not CRON.fullmatch(r["schedule"].strip())):
                    err(f"{p}schedule: a five-field cron")
                if tool is None and "schedule" not in r:
                    err(f"{p}: a trigger with no tool needs a schedule")
                if "tz" in r and not isinstance(r["tz"], str):
                    err(f"{p}tz: a time zone name")
                if not isinstance(r.get("args", {}), dict):
                    err(f"{p}args: an object")
                refs: list = []
                _args_refs(r.get("args", {}), refs)
                for ref in refs:
                    mm = SETTING_REF.fullmatch(ref)
                    if not mm or mm.group(1) not in keys:
                        err(f"{p}args: {ref!r} is not $setting.<one of its settings>, the whole value")

    sk = m.get("skills", [])
    if not isinstance(sk, list) or any(not _inside(x) or not str(x).endswith(".md") for x in sk):
        err("skills: markdown paths inside the plugin")

    if any(str(t).startswith(CORE) for t in m.get("tools") or {}):
        err(f"tools: names starting {CORE} are core's own calls, so no tool may take one")
    login = m.get("login", {"kind": "none"})
    url = str(m["mcp"].get("url") or "") if isinstance(m.get("mcp"), dict) else ""
    if not isinstance(login, dict) or login.get("kind") not in LOGINS:
        err(f"login.kind: one of {', '.join(LOGINS)}")
    elif login["kind"] == "oauth":
        if not url:
            err("login: oauth is for a plugin at its publisher's https url (mcp.url)")
        if not isinstance(login.get("scopes", []), list) or any(not isinstance(x, str) for x in login.get("scopes", [])):
            err("login.scopes: a list of names")

    hosts = m.get("hosts", [])
    if not isinstance(hosts, list) or any(not isinstance(h, str) or not HOST.fullmatch(h) for h in hosts):
        err("hosts: host names (api.example.com, *.example.com)")
    elif url and isinstance(login, dict) and login.get("kind") in ("key", "oauth"):
        at = urlsplit(url).netloc
        if not any(at == h or h.startswith("*.") and at.endswith(h[1:]) for h in hosts):
            err(f"hosts: name {at} too: a login is sent only to a host the manifest declares")
    if m.get("inbound", "none") not in INBOUND:
        err(f"inbound: one of {', '.join(INBOUND)}")

    ch = m.get("channel")
    if ch is not None:
        if not isinstance(ch, dict):
            err("channel: an object")
        else:
            text("title", ch, "channel.")
            for k in ("person", "thread"):
                if not isinstance(ch.get(k), str) or not PREFIX.fullmatch(ch[k]):
                    err(f"channel.{k}: 2-4 lowercase letters")
            if pid in HISTORIC:
                if ch.get("person") != HISTORIC[pid] or ch.get("thread") != HISTORIC[pid]:
                    err(f"channel: {pid} keeps its historical prefix {HISTORIC[pid]!r}")
            elif ch.get("person") in HISTORIC.values() or ch.get("thread") in HISTORIC.values():
                err("channel: the prefixes wa, tg and dc belong to whatsapp, telegram and discord")
            if {ch.get("person"), ch.get("thread")} & set(WIRE_OWN):
                err(f"channel: the prefixes {', '.join(sorted(WIRE_OWN))} are the wire's own")
            if not ch.get("group") and not ch.get("dm"):
                err("channel: a group or a dm pattern (which chat ids are groups, which are one person)")
            for k in ("group", "dm"):
                if ch.get(k, "") != "":
                    why = _regex(ch[k])
                    if why:
                        err(f"channel.{k}: {why}")
            caps = ch.get("capabilities", [])
            if not isinstance(caps, list) or any(c not in CAPABILITIES for c in caps):
                err(f"channel.capabilities: a list of {', '.join(CAPABILITIES)}")
                caps = []
            if ch.get("markup", "plain") not in MARKUPS:
                err(f"channel.markup: one of {', '.join(MARKUPS)}")
            if not isinstance(ch.get("numbers", False), bool):
                err("channel.numbers: true when its people are phone numbers")
            ew = ch.get("edit_window", 0)
            if not isinstance(ew, int) or isinstance(ew, bool) or not (ew == 0 or 60 <= ew <= 7 * 86400):
                err("channel.edit_window: seconds a message stays editable, 60 to a week (0: forever)")
            if not isinstance(ch.get("tombstones", False), bool):
                err("channel.tombstones: true when an unsent message leaves a trace (it is closed with a line instead)")
            if ch.get("link", "") not in LINKS:
                err("channel.link: reply, code or empty")
            for t, cap in CHANNEL_TOOLS.items():
                if (cap == "always" or cap in caps) and t not in tools:
                    err(f"channel: its {t!r} tool is missing (a channel answers core's fixed calls)")
            if m.get("inbound", "none") == "none" and "inbound" in caps:
                err("channel: it takes messages in, so inbound is webhook or connection")
    return errs


def unkept(m: dict, answered) -> list[str]:
    """Where the manifest and the server disagree (`answered`: every name the server lists). A tool declared, a channel's
    fixed calls included, must be there; core's own questions must match both ways, since core asks only what a manifest
    declares. Either way round a feature is dead with no error: the owner is told, not left to find out. A tool the server
    lists and the manifest doesn't is no disagreement: the owner classifies it at review."""
    m, answered = normalize(m), set(answered)
    promised = {"contacts": "contacts" in ((m.get("channel") or {}).get("capabilities") or ()),
                "sign-in": (m.get("login") or {}).get("kind") == "qr"}
    says = {"contacts": "the `contacts` capability", "sign-in": "`login: qr`"}
    gone = sorted(set(m.get("tools") or {}) - answered)
    out = [f"its manifest declares {', '.join(gone)}, but its server has no such tool"] if gone else []
    for what, names in ANSWERS.items():
        missing, there = [n for n in names if n not in answered], [n for n in names if n in answered]
        if promised[what] and missing:
            out.append(f"its manifest declares {says[what]}, but its server doesn't answer {', '.join(missing)}")
        elif there and not promised[what]:
            out.append(f"its server answers {', '.join(there)}, but its manifest doesn't declare {says[what]}")
    return out


def is_channel(m: dict) -> bool:
    return isinstance(normalize(m), dict) and isinstance(normalize(m).get("channel"), dict)


def runtime(m: dict) -> str:
    """hosted | process | container, for a valid manifest."""
    return next(k for k in ("url", "command", "container") if k in normalize(m)["mcp"]).replace(
        "url", "hosted").replace("command", "process")


def channel_fields(m: dict) -> dict:
    """The channel table's fields for a VALID channel manifest (core.channels.Channel's keywords)."""
    m = normalize(m)
    ch = m["channel"]
    return {"name": m["id"], "title": ch["title"], "person": ch["person"], "thread": ch["thread"],
            "group": ch.get("group", ""), "dm": ch.get("dm", ""), "connect": False, "link": ch.get("link", ""),
            "numbers": bool(ch.get("numbers", False)), "plugin": m["id"], "caps": tuple(ch.get("capabilities", ())),
            "markup": ch.get("markup", "plain"), "edit_window": ch.get("edit_window", 0),
            "tombstones": ch.get("tombstones", False)}


def secret_keys(m: dict) -> set[str]:
    return {s["key"] for s in normalize(m).get("settings", []) if isinstance(s, dict) and s.get("type") == "secret"}
