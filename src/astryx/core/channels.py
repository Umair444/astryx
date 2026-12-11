"""astryx · channels — THE one table of the messaging channels the org speaks on (owner 11-16: "channels stuff should be
a standard … we can't patch it by each channel. later we will add slack and teams too").

Each channel is one row: its name (the from_org its bridge stamps, its provider's NAME, the unit
astryx-<name>, bridges/<name>.py), the prefix of its people's wire names (wa-<id>) and of its threads (wa:<chat>), and
the SHAPE of its chat ids: which are groups (people talking among themselves, where only what addresses an agent is
owed a reply) and which are one person. Every place that used to list channels by hand reads this instead, so adding a
channel is one row here plus its bridge and provider files; tests/test_channels.py adds a fake one and proves every
reader takes it.

Pure and dependency-free on purpose: hooks (a 5 s Stop hook), the pulse, the observatory, the cli and the bridges all
import it. The id rules are regexes that Python (re.fullmatch) and Postgres (~, anchored) both run, so the SQL and the
code can never disagree. Prefixes are the wire's, already in the database: they are recorded here, never renamed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Channel:
    name: str                 # provider NAME, unit astryx-<name>, bridges/<name>.py
    title: str
    person: str               # a person's wire name is <person>-<id>
    thread: str               # a conversation's thread is <thread>:<chat>
    group: str                # a chat id that is a GROUP (regex, whole id; "" = this channel has none)
    dm: str = ""              # a chat id that is ONE person ("" = this channel has none)
    token_key: str = ""       # the .env key holding its bot token ("" = connected another way: a QR, the web)
    token_ask: str = ""       # how the cli asks for that token
    token_shape: str = ""     # what such a token looks like (regex, whole token), judged before the platform is asked
    secret_key: str = ""      # a secret the bridge needs that this org GENERATES (no platform issues it): its .env key
    secret_ask: str = ""      # how the cli asks for it (Enter generates one)
    connect: bool = True      # the owner connects it from the channel screen and `astryx connect`
    org: str = ""             # the from_org its bridge stamps ("" = its name); reserved, so no peer can pose as it
    owner_rows: bool = True   # its bridge delivers rows addressed to the owner on its threads (owner_surfaces)
    numbers: bool = False     # its people are phone numbers: found by number, shown as +<digits>
    steps: tuple[str, ...] = ()   # how the owner gets its token, shown on the channel screen
    link: str = "reply"       # how a person proves an account of theirs ("Your channels"): "reply" (YES from it),
                              # "code" (a code sent to it, typed back on the web: a channel that only sends), "" none
    plugin: str = ""          # the installed plugin that carries it ("" = astryx's own bridge, unit astryx-<name>)
    caps: tuple[str, ...] = ()    # a plugin's capabilities (astryx.plugins.manifest.CAPABILITIES)
    markup: str = "plain"     # how a plugin's platform bolds the sender's name (manifest.MARKUPS)

    @property
    def stamp(self) -> str:
        return self.org or self.name


# WhatsApp, Telegram and Discord were rows here until channel plugins replaced them (ui-review/2026-12-04/
# PLUGINS-PLAN.md): a plugin of that name adds its row back, under its historical prefix (wa, tg, dc), which no
# other plugin may take (astryx.plugins.manifest.HISTORIC); orgname keeps the names reserved.
CHANNELS: tuple[Channel, ...] = (
    # the web's own: a named person on a canvas page (cv-<name>, threads cv:<id>); no chat is a group
    Channel("canvas", "Canvas", person="cv", thread="cv", group="", connect=False, link=""),
    # SMS through the org's gateway (bridges/sms.py): text out to one number (92 + ten digits), nothing comes back in
    Channel("sms", "SMS", person="sms", thread="sms", group="", dm=r"92\d{10}", connect=False, numbers=True,
            link="code"),
    # email through the org's mail server (bridges/email.py): one address is one chat (em:<address>, lowercase), out only
    Channel("email", "Email", person="em", thread="em", group="", dm=r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+",
            connect=False, link="code"),
    # a deployed third-party frontend (bridges/frontends.py): one user's conversation with one pinned agent
    Channel("frontends", "Frontends", person="fe", thread="fe", group="", dm=r".+", connect=False, org="frontend",
            owner_rows=False, link=""),
)


def _plugin_rows(base: tuple[Channel, ...]) -> tuple[Channel, ...]:
    """The rows the company's installed channel plugins add (astryx.plugins.store: <estate>/plugins/installed.json),
    each from its manifest. A manifest that is invalid, or whose name or prefixes another row holds, adds nothing and
    says so on stderr: a plugin can never take over a thread prefix or pose as another channel. Any failure to read
    is no plugins (the table must always import: hooks run on it)."""
    try:
        from astryx.plugins import manifest, store
        rows = store.read()
    except Exception:  # noqa: BLE001
        return ()
    out: list[Channel] = []
    for r in rows:
        m = r.get("manifest") or {}
        if m.get("kind") != "channel":
            continue
        errs = manifest.validate(m)
        f = None if errs else manifest.channel_fields(m)
        taken = [c for c in (*base, *out) if f and (c.name == f["name"] or c.stamp == f["name"]
                 or c.person == f["person"] or c.thread == f["thread"])]
        if errs or taken:
            import sys
            print(f"channels: plugin {m.get('id')!r} adds no channel: "
                  f"{'; '.join(errs) or 'its name or prefix is ' + taken[0].name + chr(39) + 's'}", file=sys.stderr)
            continue
        out.append(Channel(**f))
    return tuple(out)


def plugin_signature() -> tuple:
    """What this table's plugin rows (and a process's plugin providers) were built from: each channel plugin's id,
    version and on/off. A process that holds the table compares it to tell that an install, an enable or an update
    happened under it (a settings save changes nothing here)."""
    try:
        from astryx.plugins import store
        return tuple(sorted((r.get("id"), r.get("version"), bool(r.get("enabled"))) for r in store.read()
                            if (r.get("manifest") or {}).get("kind") == "channel"))
    except Exception:  # noqa: BLE001
        return ()


CHANNELS = (*CHANNELS, *_plugin_rows(CHANNELS))
BY_NAME = {c.name: c for c in CHANNELS}


def _home() -> str:
    try:
        from astryx.plugins import store
        h = store.home()
    except Exception:  # noqa: BLE001
        return ""
    return h if h in BY_NAME and BY_NAME[h].plugin else ""


HOME = _home()     # the plugin channel that carries the owner's un-threaded messages ("" = the web chat: no bridge)


def plugins() -> tuple[Channel, ...]:
    """The channels a plugin carries (served by the one astryx-channels unit, not a unit each)."""
    return tuple(c for c in CHANNELS if c.plugin)


def bridged() -> tuple[Channel, ...]:
    """The channels astryx's own bridges carry, each its own unit astryx-<name>."""
    return tuple(c for c in CHANNELS if not c.plugin)


def chat_kind(channel: str, chat: str) -> str:
    """'group' | 'dm' | 'unknown', from the chat id's own shape (the one rule: release.py's audience gate, routing's
    public glyphs and owed's group test all read it)."""
    c = BY_NAME.get(channel)
    chat = str(chat or "")
    if c is None:
        return "unknown"
    if c.group and re.fullmatch(c.group, chat):
        return "group"
    if c.dm and re.fullmatch(c.dm, chat):
        return "dm"
    return "unknown"


def group_thread_sql(col: str) -> str:
    """SQL: the thread in `col` is a GROUP conversation on some channel (no bind-parameter characters in it)."""
    return "(" + (" OR ".join(f"{col} ~ '^{c.thread}:({c.group})$'" for c in CHANNELS if c.group) or "false") + ")"


def thread_like_sql(col: str, params: bool = False) -> str:
    """SQL: the thread in `col` belongs to a channel whose bridge delivers the owner's rows. `params`: the statement carries bind parameters, so
    a LIKE's % is doubled for the driver."""
    pct = "%%" if params else "%"
    return "(" + (" OR ".join(f"{col} LIKE '{c.thread}:{pct}'" for c in CHANNELS if c.owner_rows) or "false") + ")"


def of_thread(thread: str | None) -> Channel | None:
    t = str(thread or "")
    return next((c for c in CHANNELS if t.startswith(c.thread + ":")), None)


def connectable() -> tuple[Channel, ...]:
    return tuple(c for c in CHANNELS if c.connect)


def daily_cap(channel: str, get) -> int:
    """The owner's bound on what the org sends a day on a channel that reaches people outside it: <NAME>_DAILY_CAP
    (SMS_DAILY_CAP, EMAIL_DAILY_CAP), default 50. `get` reads the org's .env (the caller's own reader)."""
    return int(get(f"{channel.upper()}_DAILY_CAP", "50") or 50)


def linkable() -> tuple[Channel, ...]:
    """The channels a person can link an account of theirs on ("Your channels"), each proven its own way (`link`)."""
    return tuple(c for c in CHANNELS if c.link)


def wired(env: dict) -> list[str]:
    """The channels this org has set up: the ones whose token or generated secret is in its .env (init.sh makes a
    bridge's unit for exactly these; their routes are rows, made on the rail)."""
    return [c.name for c in CHANNELS if (c.token_key or c.secret_key) and env.get(c.token_key or c.secret_key)]


if __name__ == "__main__":       # shell's door to the table: `python -m astryx.core.channels wired [--env FILE]`
    import argparse
    import sys

    from astryx import config, paths
    ap = argparse.ArgumentParser(prog="astryx.core.channels")
    ap.add_argument("cmd", choices=["wired"])
    ap.add_argument("--env", default=str(paths.estate(__file__) / ".env"))
    a = ap.parse_args()
    print("\n".join(wired(config.read_env(a.env))))
    sys.exit(0)
