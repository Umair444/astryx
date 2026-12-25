"""astryx · plugins · reads: what core asks a channel plugin about the people on it (docs/plugins.md, `contacts`).

    sources()                     the org's channel plugins that share contacts, on and accepted by the owner
    contacts(src, query, lookup)  [{id, kind, number, name}]   `lookup` only for a number a person typed
    chats(src)                    [{id, kind, name, last}]     kind: person | group | other
    history(src, chat, limit)     [{id, at, from_me, sender, sender_name, text, media}], the newest first

Each raises gateway.Unanswered when the plugin gave no usable answer: no answer is never an empty one."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import gateway as G, manifest as M, runtime, store

PAGE = 1000
MAYBE = (str, type(None))
CONTACT = {"id": str, "kind": str, "number": MAYBE, "name": str}
CHAT = {"id": str, "kind": str, "name": str, "last": MAYBE}
MESSAGE = {"id": str, "at": MAYBE, "from_me": bool, "sender": MAYBE, "sender_name": MAYBE, "text": str, "media": MAYBE}


@dataclass(frozen=True)
class Source:
    channel: str
    where: dict


def shares_contacts(entry: dict) -> bool:
    m = M.normalize(entry["manifest"])
    return M.is_channel(m) and "contacts" in M.channel_fields(m)["caps"] and runtime.networked(entry)


def sources(base: Path | None = None) -> list[Source]:
    return [Source(e["id"], G.transport(e, runtime.sock_of(e, base))) for e in store.read(base) if shares_contacts(e)]


def _rows(answer: dict, key: str, shape: dict) -> list[dict]:
    """The answer's rows, each of the promised shape: a plugin is outside code, and one odd row makes the read unusable."""
    rows = answer.get(key)
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and all(k in r and isinstance(r[k], t) for k, t in shape.items()) for r in rows):
        raise G.Unanswered(f"{key}: not as promised")
    return rows


async def contacts(src: Source, query: str, lookup: bool = False) -> list[dict]:
    return _rows(await G.ask(src.where, "contacts", query=query, lookup=lookup), "contacts", CONTACT)


async def chats(src: Source) -> list[dict]:
    return _rows(await G.ask(src.where, "chats"), "chats", CHAT)


async def history(src: Source, chat: str, limit: int) -> list[dict]:
    out, cursor = [], ""
    while len(out) < limit:
        d = await G.ask(src.where, "history", chat=chat, limit=min(limit - len(out), PAGE), cursor=cursor)
        out += _rows(d, "messages", MESSAGE)
        following = d.get("cursor") or ""
        if not following or following == cursor:
            break
        cursor = following
    return out[:limit]
