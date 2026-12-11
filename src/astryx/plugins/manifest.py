"""astryx · plugins · manifest: the astryx-plugin.json schema and its one validator.

Pure and dependency-free (the channel table imports it, and hooks import the table). validate() returns every problem
it finds, in order; an empty list is a manifest the framework will run. channel_fields() is what the channel table
makes a row from.

    {
      "schema": 1,
      "id": "echo", "name": "Echo", "version": "0.1.0", "publisher": "astryx",
      "description": "…", "icon": "icon.svg", "readme": "README.md",
      "kind": "channel",
      "channel": {"title": "Echo", "person": "ec", "thread": "ec", "group": "g-.+", "dm": "u-.+",
                  "capabilities": ["edit", "unsend", "typing", "react", "poll", "media"],
                  "markup": "plain", "link": "reply"},
      "settings": [{"key": "token", "type": "secret", "label": "Bot token", "help": "…", "required": true}],
      "setup": "token",
      "runtime": {"type": "container", "image": "ghcr.io/o/echo", "digest": "sha256:…", "port": 8080,
                  "memory": "256m", "cpus": 0.5, "shared": false}
               | {"type": "process", "command": ["python3", "server.py"]},
      "auto_update": false,   true: a newer catalog version installs by itself (a platform that changes under it)
      "notice": "",           what the owner must know and accept before turning it on (a risk the platform carries)
      "permissions": {"hosts": ["api.example.com"], "webhook": false}
    }

A channel's name IS the plugin's id: its provider name, the from_org its messages carry, its people's channel. The
id rules keep every name safe to splice into SQL and unit names (lowercase letters, digits, dashes)."""
from __future__ import annotations

import re

SCHEMA = 1
KINDS = ("channel",)
CAPABILITIES = ("edit", "unsend", "typing", "react", "poll", "media", "inbound", "contacts")
SETUPS = ("token", "qr", "oauth", "webhook", "none")
SETTING_TYPES = ("string", "secret", "bool", "number", "choice", "url")
MARKUPS = {"plain": "", "markdown": "**", "whatsapp": "*"}      # how the sender's name is bolded (bridges.common.signed)
LINKS = ("reply", "code", "")
RUNTIMES = ("container", "process")

ID = re.compile(r"[a-z][a-z0-9-]{1,30}[a-z0-9]")
PREFIX = re.compile(r"[a-z]{2,4}")
SEMVER = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")
SETTING_KEY = re.compile(r"[a-z][a-z0-9_]{0,40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
IMAGE = re.compile(r"(?:[a-z0-9][a-z0-9.-]{0,100}(?::[0-9]{1,5})?/)?[a-z0-9][a-z0-9._/-]{0,200}(?::[A-Za-z0-9._-]{1,128})?")   # [registry[:port]/]name[:tag]
MEMORY = re.compile(r"[1-9][0-9]{0,5}[mg]")
HOST = re.compile(r"(\*\.)?[a-z0-9-]+(\.[a-z0-9-]+)+(:[0-9]{1,5})?")

# the names a plugin can never take: core words and the channels astryx carries itself
CORE_NAMES = frozenset({"local", "owner", "frontend", "canvas", "sms", "email", "frontends", "plugin", "plugins",
                        "astryx", "seed", "web", "obs", "chat", "tier", "ear"})
# the channels astryx once carried itself (removed for plugins): their wire prefixes are in the database forever, so
# only a plugin of that exact name may hold them, and only with its historical prefix (old threads keep working, and
# no other plugin can read or pose as them)
HISTORIC = {"whatsapp": "wa", "telegram": "tg", "discord": "dc"}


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


def validate(m) -> list[str]:
    """Every problem with manifest `m`, in order ([] = valid)."""
    if not isinstance(m, dict):
        return ["the manifest is not a JSON object"]
    errs: list[str] = []

    def need(key, typ, where=m, path=""):
        v = where.get(key)
        if not isinstance(v, typ) or (isinstance(v, str) and not v.strip()):
            errs.append(f"{path}{key}: required ({typ.__name__ if isinstance(typ, type) else 'value'})")
            return None
        return v

    if m.get("schema") != SCHEMA:
        errs.append(f"schema: must be {SCHEMA}")
    pid = need("id", str)
    if pid is not None and not ID.fullmatch(pid):
        errs.append("id: 3-32 lowercase letters, digits and dashes, starting with a letter")
    elif pid in CORE_NAMES:
        errs.append(f"id: {pid!r} is a name astryx keeps for itself")
    for k in ("name", "publisher", "description"):
        v = need(k, str)
        if v is not None and len(v) > (600 if k == "description" else 80):
            errs.append(f"{k}: too long")
    v = need("version", str)
    if v is not None and not SEMVER.fullmatch(v):
        errs.append("version: semver (1.2.3)")
    for k in ("icon", "readme"):
        v = m.get(k)
        if v is not None and (not isinstance(v, str) or v.startswith("/") or ".." in v.split("/")):
            errs.append(f"{k}: a path inside the plugin")
    if not isinstance(m.get("kind"), str) or m.get("kind") not in KINDS:
        errs.append(f"kind: one of {', '.join(KINDS)}")

    ch = m.get("channel")
    if m.get("kind") == "channel":
        if not isinstance(ch, dict):
            errs.append("channel: required for a channel plugin")
        else:
            need("title", str, ch, "channel.")
            for k in ("person", "thread"):
                v = ch.get(k)
                if not isinstance(v, str) or not PREFIX.fullmatch(v):
                    errs.append(f"channel.{k}: 2-4 lowercase letters")
            if pid in HISTORIC:
                if ch.get("person") != HISTORIC[pid] or ch.get("thread") != HISTORIC[pid]:
                    errs.append(f"channel: {pid} keeps its historical prefix {HISTORIC[pid]!r}")
            elif ch.get("person") in HISTORIC.values() or ch.get("thread") in HISTORIC.values():
                errs.append("channel: the prefixes wa, tg and dc belong to whatsapp, telegram and discord")
            if not ch.get("group") and not ch.get("dm"):
                errs.append("channel: a group or a dm pattern (which chat ids are groups, which are one person)")
            for k in ("group", "dm"):
                if ch.get(k, "") != "":
                    why = _regex(ch[k])
                    if why:
                        errs.append(f"channel.{k}: {why}")
            caps = ch.get("capabilities", [])
            if not isinstance(caps, list) or any(not isinstance(c, str) or c not in CAPABILITIES for c in caps):
                errs.append(f"channel.capabilities: a list of {', '.join(CAPABILITIES)}")
            if not isinstance(ch.get("markup", "plain"), str) or ch.get("markup", "plain") not in MARKUPS:
                errs.append(f"channel.markup: one of {', '.join(MARKUPS)}")
            if not isinstance(ch.get("numbers", False), bool):
                errs.append("channel.numbers: true when its people are phone numbers")
            if not isinstance(ch.get("link", ""), str) or ch.get("link", "") not in LINKS:
                errs.append("channel.link: reply, code or empty")

    settings = m.get("settings", [])
    seen = set()
    if not isinstance(settings, list):
        errs.append("settings: a list")
        settings = []
    for i, s in enumerate(settings):
        p = f"settings[{i}]."
        if not isinstance(s, dict):
            errs.append(f"settings[{i}]: an object")
            continue
        k = s.get("key")
        if not isinstance(k, str) or not SETTING_KEY.fullmatch(k):
            errs.append(f"{p}key: lowercase letters, digits and _")
        elif k in seen:
            errs.append(f"{p}key: {k!r} twice")
        else:
            seen.add(k)
        if not isinstance(s.get("type"), str) or s.get("type") not in SETTING_TYPES:
            errs.append(f"{p}type: one of {', '.join(SETTING_TYPES)}")
        need("label", str, s, p)
        if s.get("type") == "choice" and (not isinstance(s.get("options"), list) or not s["options"]):
            errs.append(f"{p}options: a choice needs its options")
    if not isinstance(m.get("setup", "none"), str) or m.get("setup", "none") not in SETUPS:
        errs.append(f"setup: one of {', '.join(SETUPS)}")

    rt = m.get("runtime")
    if not isinstance(rt, dict) or not isinstance(rt.get("type"), str) or rt.get("type") not in RUNTIMES:
        errs.append(f"runtime: an object whose type is one of {', '.join(RUNTIMES)}")
    elif rt["type"] == "container":
        if not isinstance(rt.get("image"), str) or not IMAGE.fullmatch(rt["image"]):
            errs.append("runtime.image: an image name")
        if not isinstance(rt.get("digest"), str) or not DIGEST.fullmatch(rt["digest"]):
            errs.append("runtime.digest: sha256:<64 hex> (images are pinned by digest)")
        port = rt.get("port")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            errs.append("runtime.port: the port it serves the contract on")
        if "memory" in rt and (not isinstance(rt["memory"], str) or not MEMORY.fullmatch(rt["memory"])):
            errs.append("runtime.memory: like 256m or 1g")
        if not isinstance(rt.get("shared", False), bool):
            errs.append("runtime.shared: true or false (one container for every company on the machine)")
        if "cpus" in rt and (isinstance(rt["cpus"], bool) or not isinstance(rt["cpus"], (int, float))
                             or not 0 < rt["cpus"] <= 4):
            errs.append("runtime.cpus: more than 0, at most 4")
    else:
        cmd = rt.get("command")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
            errs.append("runtime.command: the argv that starts it, run in the plugin's own folder")

    if not isinstance(m.get("auto_update", False), bool):
        errs.append("auto_update: true or false")
    if not isinstance(m.get("notice", ""), str) or len(m.get("notice", "")) > 800:
        errs.append("notice: what the owner must know before turning it on, at most 800 characters")

    perms = m.get("permissions", {})
    if not isinstance(perms, dict):
        errs.append("permissions: an object")
    else:
        hosts = perms.get("hosts", [])
        if not isinstance(hosts, list) or any(not isinstance(h, str) or not HOST.fullmatch(h) for h in hosts):
            errs.append("permissions.hosts: host names (api.example.com, *.example.com)")
        if not isinstance(perms.get("webhook", False), bool):
            errs.append("permissions.webhook: true or false")
    return errs


def channel_fields(m: dict) -> dict:
    """The channel table's fields for a VALID channel manifest (core.channels.Channel's keywords)."""
    ch = m["channel"]
    return {"name": m["id"], "title": ch["title"], "person": ch["person"], "thread": ch["thread"],
            "group": ch.get("group", ""), "dm": ch.get("dm", ""), "connect": False, "link": ch.get("link", ""),
            "numbers": bool(ch.get("numbers", False)), "plugin": m["id"], "caps": tuple(ch.get("capabilities", ())),
            "markup": ch.get("markup", "plain")}


def secret_keys(m: dict) -> set[str]:
    return {s["key"] for s in m.get("settings", []) if isinstance(s, dict) and s.get("type") == "secret"}
