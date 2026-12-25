"""astryx · plugins · channel: a channel plugin's inbound and outbound as pure decisions (docs/design/plugins.md §7, §8).

    parse(ev)                                  -> (event, "") | (None, why)    what a plugin posted, checked
    ingress(ev, ch, route, who)                -> {"do": "drop", "why"} | {"do": "message" | "reaction", …}
    tally(poll, voter, name, selected, now)    -> {"do": "drop", "why"} | {"do": "vote", …}
    target(row, ch, home)                      -> where an unstamped wire row goes: ("chat", id) | ("doorbell", None)
                                                  | ("skip", why) | ("refuse", why)
    egress(text, files, polls, ch, chat, ph, sign)  -> [step]    what to call on the plugin for one reply, in order
    result_of(result)                          -> the dict a channel tool answered ({"message_id"}, {"poll_id"})

A plugin never names a sender: it says which platform account wrote (sender.id), and core decides who that is
(identity_of, from what people linked themselves). The effects (the route book, identity, the link reply, media files,
the wire insert, the plugin call through the gateway, the receipt) are the host's, bridges/channels.py, which only
moves bytes between these and them.

The calls core makes on a channel, and their arguments (a plugin's send declares `file` only if it carries files):
    send(chat, text) · send(chat, file={name, data: base64}) · edit(chat, message_id, text) · unsend(chat, message_id)
    typing(chat) · react(chat, message_id, emoji) · poll(chat, question, options, multi)"""
from __future__ import annotations

import json

EVENTS = ("message", "reaction", "poll_vote")
TEXT_MAX = 16000
MEDIA_MAX = 10


def parse(ev) -> tuple[dict | None, str]:
    """A plugin's inbound event, checked: its kind, the chat, the account that wrote. Anything else is the plugin's
    words and is read as data."""
    if not isinstance(ev, dict) or ev.get("event") not in EVENTS:
        return None, f"event: one of {', '.join(EVENTS)}"
    s = ev.get("sender") if isinstance(ev.get("sender"), dict) else {}
    uid = str(s.get("id") or "").strip()
    if not uid or len(uid) > 200 or any(c.isspace() for c in uid):
        return None, "sender.id: the platform's id of who sent it"
    chat = str(ev.get("chat") or "").strip()
    if ev["event"] != "poll_vote" and (not chat or len(chat) > 300):
        return None, "chat: the platform's chat id"
    rep = ev.get("reply_to") if isinstance(ev.get("reply_to"), dict) else {}
    media = [m for m in (ev.get("media") or [])[:MEDIA_MAX] if isinstance(m, dict)] if isinstance(ev.get("media"), list) else []
    return {"event": ev["event"], "chat": chat, "uid": uid, "name": str(s.get("name") or "")[:120],
            "username": str(s.get("username") or "")[:120], "text": str(ev.get("text") or "").strip()[:TEXT_MAX],
            "media": media, "reply_id": str(rep.get("id") or ""), "reply_text": str(rep.get("text") or "").strip(),
            "message_id": str(ev.get("message_id") or ""), "emoji": str(ev.get("emoji") or "").strip()[:40],
            "poll_id": str(ev.get("poll_id") or ""), "selected": ev.get("selected") if isinstance(ev.get("selected"), list) else [],
            "addressed": ev.get("addressed") is True}, ""


def fallback(ch, uid: str) -> str:
    """An unlinked account's wire name: <person>-<its id's local part>, never with an '@' (the wire reads agent@org)."""
    import re
    return f"{ch.person}-{re.sub(r'[^A-Za-z0-9._-]', '-', uid.split('@', 1)[0])}"


def ingress(ev: dict, ch, route: dict | None, who: str) -> dict:
    """A parsed message or reaction -> what the host does. `route` is the chat's route (None: no route), `who` the
    sender's wire name as identity_of minted it ("owner" only for the owner's own linked accounts).

    A message from anyone but the owner on a closed chat is `closed`: the host still lets it answer a link request
    ("YES" from an account being linked), and drops it otherwise, before any media is fetched. On a mention-only route
    (rule "wake": "tagged") a message reaches its agent only when the plugin says it is `addressed` to us (it tags our
    account or replies to our message). A reaction is a signal from the owner only (a stranger's thumbs-up on an open
    group is not addressed to an agent), and the host delivers it only on a message an agent sent."""
    if route is None:
        return {"do": "drop", "why": "no route"}
    thread = f"{ch.thread}:{ev['chat']}"
    closed = who != "owner" and not route.get("open")
    if ev["event"] == "reaction":
        if who != "owner":
            return {"do": "drop", "why": "a reaction is the owner's signal"}
        if not ev["emoji"]:
            return {"do": "drop", "why": "cleared"}
        return {"do": "reaction", "who": who, "thread": thread, "emoji": ev["emoji"], "message_id": ev["message_id"]}
    if not ev["text"] and not ev["media"]:
        return {"do": "drop", "why": "empty"}
    if route.get("wake") == "tagged" and not ev["addressed"]:
        return {"do": "drop", "why": "not addressed to us (a mention-only route)"}
    meta = {"sender_id": ev["uid"], "username": ev["username"], "display_name": ev["name"]}
    if ev.get("message_id"):                   # not `message_id`, which names a message WE sent (reactions, quotes)
        meta["inbound_id"] = ev["message_id"]
    if ev["reply_id"]:
        meta.update(reply_to_id=ev["reply_id"], reply_to_body=ev["reply_text"])
    return {"do": "message", "who": who, "thread": thread, "said": ev["text"], "closed": closed, "meta": meta,
            "media": ev["media"], "label": "" if who == "owner" else f"{ev['name'] or ev['uid']}: "}


def tally(poll: dict | None, ch, voter: str, name: str, selected: list, now: str) -> dict:
    """A vote -> the poll's new state. The voter's CURRENT selections (indices or option texts) replace their last; the
    poll must be one this channel posted (its chat on this channel's threads)."""
    import re
    chat = str((poll or {}).get("chat") or "")
    if not chat.startswith(ch.thread + ":") and any(rx and re.fullmatch(rx, chat) for rx in (ch.group, ch.dm)):
        chat = f"{ch.thread}:{chat}"                # the WhatsApp bridge stored a poll's chat bare (abstractor-1 W4)
    if not poll or not chat.startswith(ch.thread + ":"):
        return {"do": "drop", "why": "no such poll"}
    opts = json.loads(poll["options"]) if isinstance(poll["options"], str) else list(poll["options"])
    picked = [opts[s] if isinstance(s, int) else s for s in selected
              if (isinstance(s, int) and not isinstance(s, bool) and 0 <= s < len(opts)) or (isinstance(s, str) and s in opts)]
    votes = json.loads(poll["votes"]) if isinstance(poll.get("votes"), str) else (poll.get("votes") or {})
    voters = [v for v in votes.get("voters", []) if str(v.get("jid")) != voter]
    if picked:
        voters.append({"jid": voter, "name": name or "?", "selected": picked, "voted_at": now})
    agg = {o: sum(1 for v in voters if o in (v.get("selected") or [])) for o in opts}
    return {"do": "vote", "chat": chat, "agg": agg, "voters": voters,
            "change": f'{name or voter} → {", ".join(picked) if picked else "(retracted)"}'}


def target(row: dict, ch, home: bool = False) -> tuple[str, str | None]:
    """Where an UNSTAMPED wire row goes on this channel:
      ("chat", id)        its thread's chat (<thread>:<chat>); or, un-threaded (empty or an auto-minted t-), its
                          addressee's (<person>-<chat>) when that id is one of the channel's chat ids
      ("doorbell", None)  the HOME channel only: the owner's un-threaded rows, and a person's whose name isn't a chat id
                          (the name core mints for an unlinked WhatsApp sender drops its @domain). An unclear
                          destination lands with the owner, never a third party (abstractor-1 Z1; the bridge's way)
      ("skip", why)       another surface's row, left pending for its consumer
      ("refuse", why)     a THREAD whose chat fits neither of the channel's shapes: never handed to a platform that may
                          resolve a name fuzzily (2026-07-25: wa:owner reached a stranger)"""
    import re
    thread, to = row.get("thread") or "", row.get("to_agent") or ""
    fits = lambda c: any(rx and re.fullmatch(rx, c) for rx in (ch.group, ch.dm))  # noqa: E731
    if thread.startswith(ch.thread + ":"):
        chat = thread[len(ch.thread) + 1:]
        return ("chat", chat) if fits(chat) else ("refuse", f"{chat!r} isn't one of {ch.name}'s chat ids")
    if thread and not thread.startswith("t-"):
        return "skip", "a named thread of another surface"
    if to.startswith(ch.person + "-") and fits(to[len(ch.person) + 1:]):
        return "chat", to[len(ch.person) + 1:]
    if home and (to == "owner" or to.startswith(ch.person + "-")):
        return "doorbell", None
    return "skip", "not this channel's row"


def egress(text: str, files: list[str], polls: list[tuple], ch, chat: str, ph, sign) -> list[dict]:
    """One reply -> the calls, in order. `text` is already signed; `ph` the progress bubble to replace (None: none);
    `sign(line)` signs a line of core's. A step is {"call", "args", "part"}, or {"file": path} (the host reads it under
    the SENDER's roots), or {"fail": part, "why"} for what this channel can't carry. A text that edits a bubble falls
    back to a send ("else")."""
    caps, out = set(ch.caps), []
    if text:
        send = {"call": "send", "args": {"chat": chat, "text": text[:TEXT_MAX]}, "part": "text"}
        out.append({"call": "edit", "args": {"chat": chat, "message_id": ph, "text": text[:TEXT_MAX]}, "part": "text",
                    "else": send} if ph is not None and "edit" in caps else send)
    for f in files:
        out.append({"file": f} if "media" in caps else {"fail": "file", "why": "this channel carries no files"})
    for q, opts, multi in polls:
        if "poll" in caps:
            out.append({"call": "poll", "args": {"chat": chat, "question": q[:300], "options": [o[:100] for o in opts],
                                                 "multi": multi}, "part": "poll", "record": (q, opts, multi)})
        else:                                     # no native polls: the options as text
            lines = "\n".join(f"{i}. {o}" for i, o in enumerate(opts, 1))
            out.append({"call": "send", "args": {"chat": chat, "text": sign(f"{q}\n{lines}")}, "part": "poll"})
    return out


def result_of(result: dict | None) -> dict:
    """A channel tool's answer as a dict: its structuredContent, or text that is a JSON object; {} otherwise."""
    res = result or {}
    if isinstance(res.get("structuredContent"), dict):
        sc = res["structuredContent"]
        return sc.get("result") if isinstance(sc.get("result"), dict) else sc
    try:
        j = json.loads("".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict)))
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}
