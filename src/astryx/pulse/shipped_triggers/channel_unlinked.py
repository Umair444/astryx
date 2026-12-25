"""The shipped CHANNEL watch: says when a channel's plugin has lost its account, on the channels that still work.

A plugin the owner signs in to with his phone (`login: qr`) can be signed out by the platform at any time, and then its
channel goes quiet, which reads as "nobody wrote". Every 5 minutes this asks each such plugin, on and accepted, where its
sign-in stands (gateway.sign_in). Signed out is said at once; no answer only after SILENT_S, since a restart takes a moment;
a sign-in under way says nothing.

It tells the owner wherever else his agent reaches him (the route table's own doorbells), never on a channel that is down,
and wakes its agent, who is told when no other channel is left.

GRADE: detection. With no second channel he sees it only when he looks.

Install (init.sh's chanunlinked node and devtools/cog_add_org.py do, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.channel_unlinked import channel_unlinked  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why)
import asyncio
import time

from astryx import trigger
from astryx.core import channels, routes
from astryx.plugins import gateway, manifest, runtime, store
from astryx.pulse.nag import nag

SILENT_S = 15 * 60
EVERY = {1: 12 * 3600}
AGENT = "seed"                           # whose doorbell an alarm of the org's own rings (bridges: "else seed's")


def watched(entries: list[dict]) -> list[dict]:
    """PURE. The channel plugins that sign in with a phone, on and accepted."""
    return [e for e in entries if manifest.is_channel(e["manifest"]) and runtime.networked(e)
            and (manifest.normalize(e["manifest"]).get("login") or {}).get("kind") == "qr"]


def signed_in(entry: dict) -> str:
    return asyncio.run(gateway.sign_in(gateway.transport(entry, runtime.sock_of(entry)), False))["state"]


def judge(states: dict[str, str], silent: dict[str, float], now: float) -> tuple[dict[str, str], bool, dict[str, float]]:
    """PURE. ({channel: why it is down}, is every other one known to be linked, {channel: since when it hasn't answered})."""
    silent = {c: silent.get(c, now) for c, s in states.items() if s == "unreachable"}
    down = {c: "is signed out" for c, s in states.items() if s == "unlinked"}
    down |= {c: "has stopped answering" for c, t in silent.items() if now - t >= SILENT_S}
    return down, all(s == "linked" for c, s in states.items() if c not in down), silent


def doorbells(rows: list[dict], down) -> list[str]:
    """PURE. The thread of AGENT's own chat with the owner on every channel that isn't down."""
    from bridges.routing import resolve
    out = []
    for name, ch in channels.BY_NAME.items():
        home = resolve([routes.as_route(r) for r in rows if r["channel"] == name]).doorbell(AGENT)
        if home and name not in down:
            out.append(f"{ch.thread}:{home['chat']}")
    return out


@trigger("*/5 * * * *",
         note="channel watch: tells the owner, on his other channels, when a channel's plugin is signed out or has stopped "
              "answering, twice a day while it lasts, and when it is back.")
def channel_unlinked(ctx):
    entries, now = {e["id"]: e for e in watched(store.read())}, time.time()
    down, sure, ctx.state["silent"] = judge({c: signed_in(e) for c, e in entries.items()}, ctx.state.get("silent") or {}, now)
    before = ctx.state.get("last")
    say, ctx.state["last"] = nag(1 if down else 0 if sure else None, before, now, EVERY, down)
    if not say:
        return None
    title = lambda c: channels.BY_NAME[c].title if c in channels.BY_NAME else c  # noqa: E731
    if say == "recovered":
        back = [c for c in before["about"] if c in entries]        # one he turned off or removed isn't back
        if not back:
            return None
        body = f"{', '.join(map(title, back))}: working again."
    else:
        body = " ".join(f"{title(c)} {why}: nothing comes in or goes out through it." for c, why in down.items()) + (
            " Open Plugins in astryx to fix it.")
    told = doorbells(ctx.sql("SELECT id, channel, chat, agent, purpose, rule, person FROM route WHERE purpose = 'standing'"), down)
    for thread in told:
        ctx.say("owner", body, thread=thread)
    return body + (" The owner was told on his other channels." if told else
                   " No other channel reaches the owner: this is seen only by whoever looks here.")
