"""astryx whatsapp bridge — WhatsApp as an owner surface on the wire.

Platform translation ONLY; everything shared lives in common.py:

  inbound   wacli webhook (HMAC-signed) -> row INSERT into messages -> native
            channel delivery wakes the agent
  outbound  agent `send`s to the surface identity -> wire doorbell -> wacli
            send -> row marked delivered. WhatsApp is the owner's HOME surface:
            un-threaded owner-bound messages deliver here (tg:/dc: threads are
            the other bridges' and are skipped).
  progress  the agent's hook steps render as a typing indicator plus one
            message edited per event. Purely event-driven; edits serialized
            per job and coalesced to the latest step (WhatsApp round-trip is
            the pacing, not a timer). Edits only work ~15 min — deliver()
            falls back to a fresh message.
  media     inbound attachments land in media/; audio arrives transcribed.
            Outbound [[file:/abs/path]] ships the file via the store outbox.
  polls     [[poll:]] -> wacli send poll; creations AND votes recorded in the
            shared `polls` table whoever sent them (FromMe included — a vote
            from the linked phone must still count); votes wake the ASKING
            agent with the delta.

Config: .env for secrets; its routes are rows (astryx.core.routes). A sender's name is its PERSON's (common.identity_of: the
owner's own numbers are `owner`, a linked member's their name); an unlinked sender is `wa-<number>`, on open routes.

Run: uvicorn bridges.whatsapp:app --host "$(scripts/docker_host_ip.sh)" --port 8477  (repo root)
     (the docker host address: 172.17.0.1 on docker-ce Linux; ASTRYX_DOCKER_HOST_IP overrides)
"""

import asyncio
import hashlib
import hmac
import json
import os
import re
import shlex
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from fastapi import FastAPI, Request, Response

from .embed_root import Refused, owner_only, read_checked
from .common import (cards_for, Outcome, media_path, route_target, wire_chat, describe_media,
                     env, listen, Book,
                     reacted_message, reaction_signal,
                     record_poll, resolve_quoted_body, split_files, split_polls,
                     update_poll_votes, vote_body, vote_changes, wire_insert,
                     door_open, door_org_ok, live_steps_ok, released)
from .progress import Progress
from .pulse_witness import PulseWitness
from .providers.whatsapp import WhatsAppProvider, run_wacli

PROVIDER = WhatsAppProvider()          # wacli send logic

DSN = env("ASTRYX_DSN")
SECRET = env("WA_WEBHOOK_SECRET").encode()
WA_CLI = shlex.split(env("WA_CLI", "docker exec wacli-sync wacli"))
DATA_HOST = env("WA_DATA_HOST")       # wacli store dir on the host (media on/off switch)
DATA_CTR = env("WA_DATA_CTR", "/data")    # same dir as the wacli process sees it
WA_DOCKER = WA_CLI[2] if WA_CLI[:2] == ["docker", "exec"] else ""
# OUR OWN ids on WhatsApp: the linked number and its LID (a group tags us as either), comma-separated digits. A route
# whose rule says "wake": "tagged" reaches its agent only when a message tags one of them or replies to our message
WA_SELF_IDS = {x.strip() for x in env("WA_SELF_IDS", "").split(",") if x.strip().isdigit()}


def tags_us(text: str, m: dict) -> bool:
    """A message ADDRESSED to us on a mention-only surface: it @-tags our number or LID, or it replies to a message we
    sent (wacli flattens the quote to ReplyToSenderJID). Without our ids configured nothing can be told apart: refuse."""
    if not WA_SELF_IDS:
        return False
    if any(re.search(rf"@{i}(?!\d)", text or "") for i in WA_SELF_IDS):
        return True
    q = (jid_str(m.get("ReplyToSenderJID")) or "").split("@")[0].split(":")[0]
    return q in WA_SELF_IDS
from .common import signed as _signed  # noqa: E402  the sender label, one rule for every shared-identity channel
from astryx.core import address, channels  # noqa: E402  reaches_sql: a linked person answered on this channel's threads
from .common import identity_of, link_reply, renew  # noqa: E402  the one minter of a sender's wire name (identity-channels P1)
BOOK = Book("whatsapp")      # this bridge's routes, from the route table (common.Book)


pool: asyncpg.Pool | None = None
seen_msgids: dict[str, float] = {}       # webhook dedup (wacli retries)


def wa_name(jid: str) -> str:
    """An unlinked WhatsApp sender's wire name: wa-<the number's digits>."""
    return f"wa-{''.join(c for c in str(jid).split('@')[0] if c.isdigit()) or 'unknown'}"


def routes() -> list[dict]:
    return BOOK.routes()


#: A destination we can address DETERMINISTICALLY: a WhatsApp JID, or a bare phone number.
#: Anything else is a NAME, and a name is resolved by wacli against the mutable contact
#: store — impure, and the vector for the 2026-07-25 misdelivery. See deliver().
_ADDRESSABLE = re.compile(r"^\d{5,20}(@(s\.whatsapp\.net|g\.us|lid))?$")


def _is_addressable(chat: str) -> bool:
    return bool(_ADDRESSABLE.match((chat or "").strip()))


def jid_str(v) -> str:
    if isinstance(v, dict):
        return f"{v.get('User', '')}@{v.get('Server', '')}"
    return str(v or "")


# The transient-retry rules (what may be retried, how often, the last-stderr-line rule) live in the provider, the one
# implementation every send shares (steward #62329); this is the bridge's own spelling of a call through it.
async def wacli(*args: str) -> str:
    return await run_wacli(WA_CLI, *args)


def find_id(obj) -> str | None:
    """Fish a message id out of whatever JSON shape wacli returns."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == "id" and isinstance(v, str) and v:
                return v
            got = find_id(v)
            if got:
                return got
    if isinstance(obj, list):
        for v in obj:
            got = find_id(v)
            if got:
                return got
    return None


# ---------------------------------------------------------------------- media
# A message id is the SENDING client's string (a1 #62931), and it becomes a path under the store and an
# argv element. Every live store dir name fits this (10 215 measured 10-25: 18-34 alphanumerics, one
# with an inner hyphen): no "/", no ".", no quote, no leading "-". Anything else is refused, never fetched.
MSGID_OK = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{0,127}")


def _under(p: Path, root: Path) -> bool:
    """p, resolved, sits inside root (a belt under MSGID_OK: a symlink in the store can't walk out)."""
    try:
        return p.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _partial(name: str) -> bool:
    """wacli's download in progress (`.wacli-download-<n>`: still encrypted or short) shares the message's dir with the
    finished file for a moment; taking it delivered an unreadable voice note (owner 14855, 11-19). Wait past it."""
    return name.startswith(".wacli-download-")


async def fetch_media(chat: str, msgid: str, media: str) -> Path | str:
    """Inbound attachment -> host Path (or an excuse string). sync
    --download-media already saves every file under store/media/<chat>/<msgid>/,
    so no second download (and no store-lock contention): we wait for it."""
    if not DATA_HOST:
        return f"<{media} attached, media dir not configured>"
    if not MSGID_OK.fullmatch(msgid):
        return f"<{media} attached, refused: its message id is not a WhatsApp id>"
    rel = f"store/media/{chat.replace('@', '_')}/{msgid}"
    base = Path(DATA_HOST) / rel
    dst = None                             # the copy's one name in the media store, however many tries it takes
    for _ in range(20):
        try:
            # ANY file under the message's dir: wacli names a photo message-*, but a document keeps
            # its own filename (store/media/<chat>/<msgid>/document/resume.pdf, msg 62886)
            files = [p for p in base.rglob("*") if p.is_file() and os.access(p, os.R_OK)
                     and _under(p, base) and not _partial(p.name)]
        except PermissionError:
            files = []
        if files:                          # copied into the org's media store: wacli's store keeps its own retention
            dst = dst or media_path("whatsapp", files[0].name)
            try:
                await asyncio.to_thread(shutil.copyfile, files[0], dst)   # a video is large: never on the event loop
                return dst
            except OSError:
                dst.unlink(missing_ok=True)
                return files[0]
        if WA_DOCKER:                      # store unreadable from host: copy out
            try:
                proc = await asyncio.create_subprocess_exec(      # argv, never a shell (a1 #62931 R1)
                    "docker", "exec", WA_DOCKER, "find", f"{DATA_CTR}/{rel}", "-type", "f",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
                ctr_path = next((l.strip() for l in out.decode().splitlines() if not _partial(Path(l.strip()).name)), "")
                if ctr_path:
                    dst = dst or media_path("whatsapp", Path(ctr_path).name)   # a token: two resume.pdf never collide
                    with open(dst, "wb") as f:
                        proc = await asyncio.create_subprocess_exec(
                            "docker", "exec", WA_DOCKER, "cat", ctr_path, stdout=f)
                        await asyncio.wait_for(proc.wait(), timeout=30)
                    if dst.stat().st_size > 0:
                        return dst
            except Exception:
                pass
        await asyncio.sleep(1)
    if dst is not None:
        dst.unlink(missing_ok=True)        # an empty copy-out is no file
    return f"<{media} attached, file never landed in the store>"


async def send_files(chat: str, files: list[str], out: Outcome | None = None, *, agent: str):
    """Attachments. `out` is optional; when supplied, every skipped or failed upload reaches
    the receipt instead of vanishing. `agent` (the row's from_agent) is REQUIRED: each path is
    judged against the SENDER's roots before the bridge reads it (bridges/embed_root.py,
    a1 #49775), because this bridge reads as its own uid and would otherwise ship any file."""
    def _fail(detail):
        if out is not None:
            out.failed("file", detail)
    if not DATA_HOST:
        if files and out is not None:
            # NOT a failure: WA_DATA_HOST unset is the documented media on/off switch for
            # this surface (see :55), i.e. an operator decision, not broken config. The
            # text portion genuinely delivered, so failing the row here would install a
            # false failure. But the caller did attach something that was silently
            # dropped, so it is REPORTED. (gemini, msg 5981.)
            out.noted("file", f"media disabled on this surface (WA_DATA_HOST unset) — "
                              f"{len(files)} attachment(s) not sent")
        return
    outbox = Path(DATA_HOST) / "astryx-outbox"
    outbox.mkdir(exist_ok=True)
    route = routes().chat(chat)
    for f in files:
        try:                              # never silent: the body may still say "attached"
            name, data = read_checked(f, agent, owner_only("whatsapp", route))
        except Refused as e:
            _fail(f"refused: {e}")
            continue
        dst = outbox / f"{int(time.time())}-{name}"
        try:
            dst.write_bytes(data)
            res = await wacli("--json", "send", "file", "--to", chat,
                              "--file", f"{DATA_CTR}/astryx-outbox/{dst.name}")
        except Exception as e:
            _fail(e)
            continue
        if out is not None:                    # its id, so a reply quoting the file reaches its agent (medic 15971)
            try:
                out.sent(find_id(json.loads(res)))
            except ValueError:
                out.sent()


# ---------------------------------------------------------------------- polls
async def send_poll(chat: str, agent: str, question: str, options: list[str], multi: int):
    args = ["--json", "send", "poll", "--to", chat, "--question", question]
    for o in options:
        args += ["--option", o]
    if multi != 1:
        args += ["--multi", str(multi)]
    pid = find_id(json.loads(await wacli(*args)))
    # GEMINI, msg 4669 (its hunk, kept verbatim in intent): a poll that lands but never
    # records is one whose votes can never come back to its author — the vote-return path
    # keys on the polls row, so `if pid:` silently conditioned the entire feedback loop on
    # a value that can be absent without error.
    if not pid:
        raise RuntimeError("wacli returned no message id for the poll — not recorded, "
                           "so its votes can never return to the sender")
    await record_poll(pool, pid, chat, agent, question, options, multi)


async def refresh_poll(chat: str, pid: str) -> tuple[dict, dict] | None:
    """Pull live state from wacli's store and persist it; returns
    (new_state, previous_votes) for delta reporting."""
    try:
        d = (json.loads(await wacli("--json", "poll", "show", "--to", chat,
                                    "--id", pid)) or {}).get("data")
    except Exception:
        d = None
    if not d:
        return None
    await pool.execute(
        """INSERT INTO polls (msg_id, chat, agent, question, options, multi, votes)
           VALUES ($1,$2,NULL,$3,$4,$5,'{}')
           ON CONFLICT (msg_id) DO UPDATE SET question=EXCLUDED.question,
             options=EXCLUDED.options, multi=EXCLUDED.multi""",
        pid, chat, d.get("question", ""), json.dumps(d.get("options", [])),
        d.get("selectable_count", 1) or 1)
    old = await update_poll_votes(pool, pid, d.get("aggregates", {}),
                                  d.get("voters", []))
    return d, old


# -------------------------------------------------------------------- inbound
app = FastAPI()


@app.get("/health")
async def health():
    return {"ok": True, "routes": len(routes()), "jobs": sorted({a for a, _c in progress.jobs})}


async def stored_text(chat: str, msgid: str, waits=(2, 5, 12)) -> str:
    """The text wacli's store holds for a message whose webhook arrived empty (an undecrypted
    placeholder). Retries briefly: the decrypt-retry lands seconds later."""
    for w in waits:
        await asyncio.sleep(w)
        try:
            d = json.loads(await wacli("messages", "show", "--chat", chat, "--id", msgid, "--json"))
        except Exception:
            continue
        t = ((d.get("data") or {}).get("Text") or "").strip()
        if t:
            return t
    return ""


async def stored_media(chat: str, msgid: str) -> str:
    """The media type wacli's store holds for an event whose payload named none. Its webhook omits
    Media for a captioned document (msg 62886: the caption arrived, the PDF did not), its store
    does not. wacli stores before it posts, so one read and no wait. The price: one `wacli messages
    show` per inbound TEXT event (every non-media, non-reaction one), fine at a household's volume."""
    if not MSGID_OK.fullmatch(msgid):
        return ""
    try:
        d = json.loads(await wacli("messages", "show", "--chat", chat, "--id", msgid, "--json"))
    except Exception:
        return ""
    return ((d.get("data") or {}).get("MediaType") or "").strip()


@app.post("/hook")
async def hook(request: Request):
    body = await request.body()
    sig = request.headers.get("X-Wacli-Signature", "")
    want = "sha256=" + hmac.new(SECRET, body, hashlib.sha256).hexdigest()
    if not SECRET or not hmac.compare_digest(sig, want):
        return Response(status_code=403)
    try:
        m = json.loads(body)
    except json.JSONDecodeError:
        return Response(status_code=400)

    chat = jid_str(m.get("Chat"))
    route = routes().chat(chat)                   # the owner's routes and the agents' connections: one table
    if route is None:
        return {"ok": True}                       # not a surface we serve
    await renew(pool, route)                      # a connection lives on while someone writes

    msgid = m.get("ID") or ""
    now = time.time()
    for k in [k for k, t in seen_msgids.items() if now - t > 3600]:
        del seen_msgids[k]
    if msgid and msgid in seen_msgids:
        return {"ok": True}
    # NOT marked seen yet: a message WhatsApp couldn't decrypt first arrives as an EMPTY event and
    # its decrypted twin comes later with the SAME id. Marking the empty one seen discarded the real
    # message as a duplicate (owner, 2026-10-09: "my whatsapp message in astryx group didn't reach
    # you"). An id is marked seen only once it carries something we act on (below).

    # ---- polls: bookkeeping runs BEFORE the FromMe drop — a vote cast from the
    # linked phone itself arrives as FromMe and must still count.
    pv = m.get("PollVote") or {}
    if pv.get("PollMessageID"):
        pid = pv["PollMessageID"]
        res = await refresh_poll(chat, pid)
        if res:
            d, old = res
            rec = await pool.fetchrow("SELECT agent FROM polls WHERE msg_id=$1", pid)
            ask = (rec and rec["agent"]) or route["agent"]
            changes = vote_changes(old, d.get("voters", []))
            voter_jid = jid_str(m.get("SenderJID"))
            sender = await identity_of(pool, "whatsapp", voter_jid, wa_name(voter_jid), route)
            await wire_insert(pool, sender, "whatsapp", ask, f"wa:{chat}", "poll",
                              vote_body(d.get("question", "?"), changes,
                                        d.get("aggregates", {})), route=route)
        return {"ok": True}
    pc = m.get("Poll") or {}
    if pc.get("Question") and msgid:
        # record any poll posted on a routed surface, whoever created it
        await record_poll(pool, msgid, chat, None, pc.get("Question", ""),
                          pc.get("Options", []), pc.get("SelectableCount", 1) or 1)
        if m.get("FromMe"):
            return {"ok": True}
        # a human posted a poll at the agent: deliver it as readable chat
        sender_jid = jid_str(m.get("SenderJID"))
        await wire_insert(
            pool,
            await identity_of(pool, "whatsapp", sender_jid, wa_name(sender_jid), route),
            "whatsapp", route["agent"], f"wa:{chat}", "poll",
            f'posted a poll ({msgid}): "{pc.get("Question")}" — '
            + " | ".join(pc.get("Options", [])), route=route)
        return {"ok": True}

    # ---- reactions: a reaction has no text, so the empty-text drop below discarded every one (owner
    # 10-18: "does whatsapp chat reactions respond back to u?"). Discord and Telegram already deliver
    # them through reaction_signal; this is the same path. It runs BEFORE the FromMe drop: the bridge
    # never sends a reaction, so a FromMe reaction is the linked account's holder, the owner (the poll
    # branch above reasons the same way). Only the OWNER's reaction, to a message an agent SENT here
    # (its WhatsApp id stored as delivery.message_id), is delivered: a family thumbs-up on an open
    # surface is not addressed to an agent. A removal carries no emoji and says nothing.
    if m.get("ReactionToID"):
        emoji = (m.get("ReactionEmoji") or "").strip()
        if not emoji or (msgid and msgid in seen_msgids):
            return {"ok": True}
        rj = jid_str(m.get("SenderJID"))
        if not (m.get("FromMe") or await identity_of(pool, "whatsapp", rj, wa_name(rj), route) == "owner"):
            return {"ok": True}
        agent, snippet = await reacted_message(pool, f"wa:{chat}", m["ReactionToID"])
        if agent is None:
            return {"ok": True}
        if msgid:
            seen_msgids[msgid] = now
        await reaction_signal(pool, "whatsapp", f"wa:{chat}", "owner", emoji, agent, snippet)
        return {"ok": True}

    if m.get("FromMe"):
        return {"ok": True}                       # our own sends echo back; drop

    text = (m.get("Text") or "").strip()
    # A MENTION-ONLY surface (rule "wake": "tagged"; owner 15092: a busy team group must not burn an agent's tokens on
    # chatter): a message reaches the agent only when it tags us. Decided before any media is fetched or described; an
    # event with no text yet (an undecryptable first copy) is decided below, once its text is known
    quiet = route.get("wake") == "tagged"
    if quiet and (text or (m.get("Media") or {}).get("Type") or m.get("MediaType")) and not tags_us(text, m):
        return {"ok": True}
    # media rides as a nested object in the webhook payload: Media.Type
    media = ((m.get("Media") or {}).get("Type") or m.get("MediaType") or "").strip()
    if not media and msgid and not m.get("ReactionToID") and not m.get("ReactionEmoji") and not m.get("Revoked"):
        media = await stored_media(chat, msgid)
    if media and msgid:
        got = await fetch_media(chat, msgid, media)
        got = await describe_media(got, media) if isinstance(got, Path) else got
        text = f"{text}\n{got}" if text else got
    if not text and msgid and not m.get("ReactionToID") and not m.get("ReactionEmoji") and not m.get("Revoked"):
        # an EMPTY event that isn't a reaction or a revoke: wacli's store may hold the text by now (it
        # writes a later event for this id there BEFORE posting it). Fetch it from there. A reaction is
        # keyed on ReactionToID, not the emoji: a removal (or an undecryptable reaction) has none.
        text = await stored_text(chat, msgid)
    if not text or (quiet and not tags_us(text, m)):
        return {"ok": True}
    if msgid and msgid in seen_msgids:
        # re-checked AFTER the awaits above: wacli gives a POST 5s, so the store poll outlives it and the
        # twin can land (and be delivered) meanwhile. Without this, both rows reach the wire.
        return {"ok": True}
    if msgid:
        seen_msgids[msgid] = now

    sender_jid = jid_str(m.get("SenderJID"))
    sender = await identity_of(pool, "whatsapp", sender_jid, wa_name(sender_jid), route)    # the one minter: a linked person's name
    if await link_reply(pool, "whatsapp", route, sender_jid, text):    # YES to "link this number to <person>"
        return {"ok": True}
    if sender != "owner":
        if not route.get("open"):                 # closed surface: the owner only
            return {"ok": True}
        text = f"{m.get('PushName') or sender_jid}: {text}"

    # INBOUND CONTEXT (carried in meta so an agent sees WHO sent it and WHAT it replied to;
    # from_agent collapses a trusted sender to 'owner', so identity would otherwise be lost).
    meta = {"sender_jid": sender_jid,
            "phone": "".join(c for c in sender_jid.split("@")[0] if c.isdigit()),
            "push_name": m.get("PushName") or ""}
    # wacli FLATTENS a quoted reply to ReplyToID / ReplyToSenderJID / ReplyToDisplay (not
    # whatsmeow's nested ContextInfo). ReplyToDisplay carries the quoted text; when it's empty
    # we resolve the id against what we stored (our own sends carry it as delivery.message_id).
    rid = m.get("ReplyToID") or ""
    if rid:
        meta["reply_to_id"] = str(rid)
        meta["reply_to_sender_jid"] = jid_str(m.get("ReplyToSenderJID")) or ""
        meta["reply_to_body"] = ((m.get("ReplyToDisplay") or "").strip()
                                 or await resolve_quoted_body(pool, rid))

    said = text

    agents = await wire_chat(pool, sender, "whatsapp", route["agent"], f"wa:{chat}", text, meta, route=route, said=said)

    # progress shows for ANYONE's ask on an org route (owner 11-15: "it should appear to everyone"), scoped to the work
    # this chat asked for: on_step's step_line(thread=...) drops a step whose turn another thread opened (medic 12159)
    if live_steps_ok(route):                      # S1c: never on a tiered route (its second egress)
        for agent in agents:                      # a team: each member's live steps show it working
            progress.open(agent, chat, f"wa:{chat}")
        asyncio.get_event_loop().create_task(typing(chat))
    return {"ok": True}


async def typing(chat: str):
    try:
        await wacli("presence", "typing", "--to", chat)
    except Exception:
        pass


# ------------------------------------------------------------------- progress
async def _post(agent: str, chat: str, line: str):
    out = await wacli("--json", "send", "text", "--to", chat, "--message", signed(agent, line, chat))
    return find_id(json.loads(out))


async def _edit(agent: str, chat: str, ph, line: str):
    await wacli("messages", "edit", "--chat", chat, "--id", ph, "--message", signed(agent, line, chat))


async def _finish(agent: str, chat: str, ph, steps: int):
    """A bubble of steps only, at its turn's end: one true closing line, not a revoke (a revoke leaves a "This message
    was deleted" tombstone in the group, read as a retraction; medic 12418)."""
    await wacli("messages", "edit", "--chat", chat, "--id", ph,
                "--message", signed(agent, f"✓ finished · {steps} step{'s' if steps != 1 else ''}", chat))


# the live steps bubble: one lifecycle for every channel (bridges/progress.py); WhatsApp's four acts
# WhatsApp edits a message only for 15 min, and its "finished" line stays, so a reopened job edits it back
progress = Progress(lambda: pool, post=_post, edit=_edit, finish=_finish, typing=typing,
                    edit_window=15 * 60, finish_keeps=True)
on_step = progress.on_step


# ------------------------------------------------------------------- outbound
def signed(agent: str, text: str, chat) -> str:
    """WhatsApp shows one number for every agent, so the text names its sender: a bold
    label line, then the body. Idempotent (an edited bubble is never signed twice). A route
    with `"signed": false` stays unlabelled: an agent speaking there in the owner's voice."""
    return _signed(agent, text, routes().chat(chat), "*")     # bridges/common.signed, WhatsApp's bold


_skipped_threads: set = set()

# The owner doorbell's HOME surface, pinned by NAME (forge, plan-2457 msg 13041). The
# un-routed fallback used to be `next(iter(routes()))` — the FIRST route positionally —
# so reordering the routes (an edit that looks like formatting) would have
# silently moved every un-routed owner-bound message: both org-dark alarms redirecting
# to the career seat's direct number, or worse, the FAMILY group at index 2. Nothing
# pinned it. Same family as the 2026-07-25 name-fuzzy misdelivery documented above,
# arriving through ordering instead of matching. The seed route IS the designed owner
# surface (owner.md: he reads the org in the group); if it is ever absent, this
# REFUSES rather than guesses — a doorbell rotting pending is caught by
# doorbell_proof, a doorbell delivered to the family group is caught by nobody.
HOME_AGENT = "seed"


async def deliver(row):
    """Deliver a wire message to WhatsApp and record the outcome in the row's
    `delivery` field, so a send awaiting this result can read where it landed."""
    thread = row["thread"] or ""
    stamped = None
    if released(row) is not None:
        # plan-9139 S1c: a RELEASED row goes only where its stamp names, with the body from the tier store; the
        # thread (tier-<sender>) carries no destination. Another bridge's release is left pending for that bridge.
        stamped = await door_open(pool, row, "whatsapp", routes())
        if stamped is None:
            return
        chat = stamped[0]["chat"]
    elif any(thread.startswith(f"{c.thread}:") or (not thread.startswith("wa:")
                                                    and (row["to_agent"] or "").startswith(f"{c.person}-"))
             for c in channels.CHANNELS if c.name != "whatsapp"):
        return                       # another bridge's surface (the one channel table), judged by the THREAD first: a
        #                              linked person answered here under another channel's name (cv-x.2 on wa:) is ours
    elif thread.startswith("wa:"):
        chat = thread[3:]            # the thread carries the destination
        if not _is_addressable(chat):
            # REFUSE a name. wacli's --to accepts "recipient JID, phone, OR contact/group/
            # chat name" and FUZZY-MATCHES the last kind against the mutable contact store.
            # On 2026-07-25 `thread='wa:owner'` therefore resolved to a saved contact whose
            # name merely contained "owner", and a career-tier brief was delivered to a THIRD
            # PARTY. Everything upstream of this line is honest — the routes table matches
            # agents exactly — but this branch never consults it: the destination arrives
            # verbatim in the thread and went straight to the CLI unvalidated.
            # A JID or a bare phone number is a PURE FUNCTION of its input; a name is resolved
            # against a store that changes underneath us, so the same string can address a
            # different person tomorrow. Refusing here converts the org's worst outbound
            # failure from detection-after-the-fact into prevention, at the only place that
            # can see it. Fail CLOSED: we do not guess a destination for a message we cannot
            # address safely — a misdelivered tier-private message cannot be recalled.
            err = (f"unaddressable destination {chat!r}: not a JID or phone number. wacli "
                   f"would fuzzy-match it against saved contacts and could deliver to the "
                   f"wrong person (as it did 2026-07-25). Address explicitly — "
                   f"wa:<digits>@s.whatsapp.net or wa:<digits>@g.us — or send un-threaded "
                   f"to use the sending agent's home route.")
            print(f"whatsapp: REFUSED outbound msg {row['id']} — {err}", flush=True)
            await pool.execute(
                "UPDATE messages SET status=$2, delivered_at=now(), delivery=$3 WHERE id=$1",
                row["id"], "dead",
                json.dumps({"ok": False, "handle": f"whatsapp:{chat}",
                            "message_id": None, "rendered": None, "error": err}))
            return
    elif thread and not thread.startswith("t-"):
        # `t-…` is EXEMPT because it is not a named surface: the wire's send tool
        # auto-mints a t-thread when an agent names none, so "send to the owner,
        # un-threaded" arrives here AS a t-thread. The first cut of this fix skipped
        # those too — and the very message announcing the fix was refused by it (msg
        # 8125, caught by its own delivery probe): every owner escalation, org-news
        # drop and decision request would have silently stopped reaching his phone.
        # The doorbell to the owner's configured org surface (owner.md: he reads the
        # org in the group) is a DESIGNED route, not a guess.
        #
        # A NAMED thread that is not wa: is a conversation happening SOMEWHERE ELSE —
        # an internal wire thread (t-…), the observatory's estate chat (obs:estate-…),
        # a proposals thread. Delivering it here means INVENTING a destination for a
        # message that named none, and the destination this branch invents is a GROUP.
        #
        # memory proved the consequence (2026-08-14, msgs 7988/8123): its reply on
        # `memory-proposals` — addressed to nobody on WhatsApp — landed in the ASTRYX
        # group (delivery record on msg 7987), and every estate-chat answer would have
        # taken the same path. The other two bridges already refuse threads that are
        # not theirs (telegram.py:75, discord.py:107); this branch was the one
        # bridge that guessed. Measured before removing: 3 messages in 14 days rode
        # this fallthrough, every one an internal thread that had no business on a
        # multi-party surface.
        #
        # Fail CLOSED, same law as the name-refusal above: an actuator that delivers
        # to humans does not act on an unknown destination. The cost of refusing is a
        # skipped delivery with a reason; the cost of guessing is an unrecallable
        # broadcast to the wrong audience. The UNTHREADED doorbell below is untouched —
        # a message with no thread at all is the designed "reach the owner" path.
        # The watcher re-fetches ALL pending rows on every wire event, so without
        # memory this line would repeat for the row's whole life. Once per process is
        # enough for a human reading the log; the row itself stays pending because its
        # consumer is the observatory (which marks it on serve), not this bridge. The shapes this bridge DOES
        # serve are named once in bridges/owner_surfaces.py: change a branch here, change it there.
        if row["id"] not in _skipped_threads:
            _skipped_threads.add(row["id"])
            print(f"whatsapp: skipped outbound msg {row['id']} — thread {thread!r} names "
                  f"no WhatsApp destination (internal/other-surface thread; send "
                  f"un-threaded or wa:<jid> to reach WhatsApp)", flush=True)
        return
    else:                            # UNTHREADED: the owner doorbell, by design.
        rt = routes()
        route = rt.doorbell(row["from_agent"]) or rt.doorbell(HOME_AGENT)
        chat = route and route["chat"]
        if not chat and row["id"] not in _skipped_threads:
            _skipped_threads.add(row["id"])
            print(f"whatsapp: REFUSED un-routed doorbell msg {row['id']} — no route for "
                  f"sender {row['from_agent']!r} and no {HOME_AGENT!r} home route in "
                  f"the routes; refusing to guess a destination", flush=True)
    if not chat:
        return
    if not stamped and not await door_org_ok(pool, row, "whatsapp", routes(), chat):
        return                       # S1c: an unstamped row only to a declared org route
    agent = row["from_agent"]
    text, files = split_files(await cards_for(pool, stamped[1] if stamped else row["body"], row["to_agent"] or ""))  # a card's key never leaves (§8b)
    text, polls = split_polls(text, max_options=12)
    text = signed(agent, text, chat)
    out = Outcome()
    try:
        # a reply is not the end of the work (owner 11-15): the job stays, bubble-less, so further steps for THIS chat
        # open a new bubble under the reply (bridges/progress.py)
        ph = await progress.take(agent, chat, keep=live_steps_ok(routes().chat(chat)))
        sent = False
        if text and ph and len(text) < 3500:
            try:                                  # reuse the live progress bubble
                await wacli("messages", "edit", "--chat", chat,
                            "--id", ph, "--message", text)
                out.sent(ph)
                sent = True
            except Exception:
                pass                              # falls through to a normal send below
        if text and not sent:
            res = await PROVIDER.send(chat, text)
            if res.ok:
                out.sent(res.message_id)
            else:
                out.failed("text", res.error or "provider reported not-ok")
        await send_files(chat, files, out, agent=agent)
        for q, opts, multi in polls:
            try:
                await send_poll(chat, agent, q, opts, multi)
            except Exception as e:
                # GEMINI, msg 4669: was `except Exception: pass`, so a failed poll left
                # the group a question with no options and the row said delivered.
                out.failed("poll", e)
                # NO RETRACTION HERE, and the verb is not the reason — it exists.
                # `wacli messages revoke --chat <jid> --id <msgid>` is real (gemini
                # verified it against --help, msg 5981; confirmed independently here).
                # Two better reasons, both surface-specific:
                #  1. UNREACHABLE IN THIS FAILURE MODE. The trigger is find_id() returning
                #     nothing, and --id is required — so there is no id to revoke exactly
                #     when we would want to. Retraction is only reachable in the narrower
                #     case where the poll came back WITH an id and the DB write then
                #     failed, which is a different bug from the one this patch repairs.
                #  2. A REVOKE IS VISIBLE. It leaves a "This message was deleted"
                #     tombstone in the family group, in Umair's voice, in front of his
                #     family. A quietly orphaned poll is a strictly better failure on this
                #     surface than a tombstone they watch appear. Even where reachable,
                #     retraction stays OFF here by decision, not by omission.
                # Warn instead — best-effort, and its own failure must not mask the real
                # one above.
                try:
                    await PROVIDER.send(chat, (
                        f"⚠️ that poll did not register — votes on it cannot reach "
                        f"{agent}. Please reply in text instead. ({type(e).__name__})"))
                except Exception:
                    pass
        try:
            await wacli("presence", "paused", "--to", chat)
        except Exception:
            pass                                  # cosmetic only — never fails the row
    except Exception as e:
        out.failed("deliver", e)
    if stamped:                      # no chat id and no private text back on the wire: the marker, the release
        await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), "
                           "delivery = coalesce(delivery, '{}'::jsonb) || $3::jsonb WHERE id=$1", row["id"], out.status,
                           out.receipt("whatsapp:release", row["body"], door="released", classified=True))
    else:
        await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), delivery=$3 WHERE id=$1",
                           row["id"], out.status,
                           out.receipt(f"whatsapp:{chat}", text, door="org-unstamped"))


# ---------------------------------------------------------------------- app
# the rows this bridge delivers (its listen predicate; tests/test_bridge_door runs it on a fixture DB): the owner's,
# a wa- person's, and one of our people on a wa: thread (a linked person, answered under their person's name)
CLAIM = f"(to_agent='owner' OR to_agent LIKE 'wa-%' OR {address.reaches_sql('whatsapp')})"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    await BOOK.refresh(pool)                       # the routes, before the first message
    _book = asyncio.create_task(BOOK.follow(pool))   # then every few seconds (a rail edit lands with no restart)

    # The pulse-liveness witness rides listen()'s own loop (no second timer). It reads
    # max(triggers.last_eval) and, if the one clock looks dead, doorbells the owner
    # UN-THREADED — the designed "reach the owner" path (deliver() refuses a named,
    # non-wa thread; only a threadless/​t- message routes to his DM). See pulse_witness.py.
    async def _read_pulse_age():
        row = await pool.fetchrow(
            "SELECT extract(epoch FROM now() - max(last_eval))::float AS age "
            "FROM triggers WHERE enabled")
        return row["age"] if row else None

    async def _ring_owner(body: str):
        await wire_insert(pool, "pulse-witness", "local", "owner", None, "chat", body)

    witness = PulseWitness(_read_pulse_age, _ring_owner)
    task = asyncio.create_task(listen(
        DSN, CLAIM, deliver, on_step,
        on_idle=witness.tick))
    yield
    _book.cancel()
    task.cancel()
    await pool.close()

app.router.lifespan_context = lifespan
