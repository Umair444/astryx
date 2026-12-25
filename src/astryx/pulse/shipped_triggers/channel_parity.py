"""The shipped CHANNEL PARITY: says when what people write, or what an agent sends, is lost between a platform and the wire.

A broken channel and a quiet one look the same from inside: no new rows. The platform's own history tells them apart. Every
15 minutes, for each chat the owner routes on a channel a plugin carries, two joins by the platform's message id:

  heard   a person's message in the history with no row on the wire (delivery.inbound_id), unless core's own intake
          (channel.ingress) would have dropped it: a stranger on a closed chat, a mention-only route, an empty message
  sent    a row stamped delivered whose id the history doesn't hold

Only between a floor and a ceiling: since the plugin took the channel over and the chat was routed, at most LOOKBACK back and
no older than the history read reaches; and GRACE old, so nothing in flight counts. A channel that is off or doesn't answer is
unknown here; channel_unlinked says that. It reads ids and times, and people's words only to ask the intake; none are kept.

GRADE: detection, of the newest DEPTH messages of a chat. Not seen: a send that never became a row, or one stamped delivered
with no id; a message on a mention-only route, whose history doesn't say whether it was meant for us. Named though nothing broke: a
message of ours deleted for everyone, which the platform no longer lists.

Install (init.sh's chanparity node and devtools/cog_add_org.py do, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.channel_parity import channel_parity  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why); the plugins are imported where they are used (channel_unlinked.py says why)
import asyncio
import time
from datetime import datetime, timedelta, timezone

from astryx import trigger
from astryx.core import channels, routes
from astryx.pulse.alarm import nag

DEPTH = 100
GRACE = timedelta(minutes=45)
LOOKBACK = timedelta(days=7)
EVERY = {1: 12 * 3600}
BUDGET_S = 20                             # of the pulse's 30: a chat not reached is unknown this time

ROUTES = ("SELECT id, channel, chat, agent, purpose, rule, person, opened FROM route WHERE purpose = 'standing' "
          "AND channel = ANY(%s) ORDER BY id")
WHO = "SELECT identity_who(%s, %s, %s, false) AS who"
HEARD = "SELECT delivery->>'inbound_id' AS id FROM messages WHERE thread = %s AND from_org = %s AND ts > %s"
SENT = ("SELECT id, from_agent, ts, coalesce(delivery->'message_ids', jsonb_build_array(delivery->>'message_id')) AS ids "
        "FROM messages WHERE thread = %s AND from_org = 'local' AND status = 'delivered' "
        "AND delivery->>'message_id' IS NOT NULL AND ts > %s AND ts < %s ORDER BY id")


def when(iso: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def lost(history: list[dict], heard: set[str], sent: list[dict], taken, floor: datetime, ceiling: datetime) -> dict[str, tuple]:
    """PURE given `taken` (would core's intake take this message?). {platform id: ("heard", at) | ("sent", at, agent, row id)}.
    A full read reaches back only to its oldest message."""
    times = [t for m in history if (t := when(m["at"]))]
    if len(history) >= DEPTH and times:
        floor = max(floor, min(times))
    out = {m["id"]: ("heard", t) for m in history if not m["from_me"] and m["sender"] and (t := when(m["at"]))
           and floor < t < ceiling and m["id"] not in heard and taken(m)}
    held = {m["id"] for m in history if m["from_me"]}
    out |= {i: ("sent", r["ts"], r["from_agent"], r["id"]) for r in sent if r["ts"] > floor for i in r["ids"] if i not in held}
    return out


def chat_lost(ctx, source, ch, since: datetime, row: dict, now: datetime) -> dict[str, tuple]:
    from astryx.plugins import channel as C, reads
    route, thread = routes.as_route(row), f"{ch.thread}:{row['chat']}"
    floor, ceiling = max(since, row["opened"], now - LOOKBACK), now - GRACE

    def taken(m: dict) -> bool:
        who = ctx.sql(WHO, (ch.name, m["sender"], C.fallback(ch, m["sender"])))[0]["who"]
        d = C.ingress({"event": "message", "chat": row["chat"], "uid": m["sender"], "name": "", "username": "", "text": m["text"],
                       "media": [m["media"]] if m["media"] else [], "reply_id": "", "addressed": False}, ch, route, who)
        return d["do"] == "message" and not d["closed"]
    history = asyncio.run(reads.history(source, row["chat"], DEPTH))
    heard = {r["id"] for r in ctx.sql(HEARD, (thread, ch.name, floor))}
    return lost(history, heard, ctx.sql(SENT, (thread, floor, ceiling)), taken, floor, ceiling)


def line(ch, agent: str, found: dict[str, tuple]) -> str:
    """PURE. One chat's losses: counts, times, row ids; never the chat's id or a word of it."""
    heard = sorted(v[1] for v in found.values() if v[0] == "heard")
    sent = sorted((v[1], v[2], v[3]) for v in found.values() if v[0] == "sent")
    at = lambda t: f"{t.astimezone():%m-%d %H:%M}"  # noqa: E731
    return "; ".join(filter(None, (
        heard and f"{len(heard)} message(s) people wrote on {agent}'s {ch.title} chat never reached the wire, the first at {at(heard[0])}",
        sent and f"{len(sent)} message(s) sent on {agent}'s {ch.title} chat are stamped delivered and {ch.title} doesn't have them: "
        + ", ".join(f"msg {i} from {who} at {at(t)}" for t, who, i in sent[:5]))))


@trigger("*/15 * * * *",
         note="channel parity: names a message a person wrote that never reached the wire, or one stamped delivered that the "
              "platform doesn't have, on every chat a channel plugin carries.")
def channel_parity(ctx):
    from astryx.plugins import reads, store
    from astryx.plugins.gateway import Unanswered
    now, end = datetime.now(timezone.utc), time.monotonic() + BUDGET_S
    carried = {c.name: c for c in channels.plugins()}
    sources = {s.channel: s for s in reads.sources() if s.channel in carried}
    entries = {e["id"]: e for e in store.read()}
    found, lines, sure = {}, [], True
    for row in ctx.sql(ROUTES, (sorted(sources),)):
        ch, entry = carried[row["channel"]], entries[row["channel"]]
        since = when(entry.get("carries")) or when(entry["installed"])
        if not routes.as_route(row).get("enabled"):
            continue
        if time.monotonic() > end:
            sure = False
            break
        try:
            got = chat_lost(ctx, sources[ch.name], ch, since, row, now)
        except Unanswered:
            sure = False
            continue
        if got:
            found |= got
            lines.append(line(ch, row["agent"], got))
    say, ctx.state["last"] = nag(1 if found else 0 if sure and sources else None, ctx.state.get("last"), time.time(), EVERY, found)
    if say != "alarm":                    # nothing new missing isn't "recovered": what was lost stays lost
        return None
    return "LOST MESSAGES. " + ". ".join(lines) + "."
