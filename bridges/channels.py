"""astryx channels host — every installed channel plugin on the wire (docs/design/plugins.md §8). It decides nothing:
astryx.plugins.channel decides, common.py does what every chat bridge does, and this moves bytes between them.

  outbound  a pending row on a channel's threads -> the door (common.door_open / door_org_ok) -> channel.egress -> each
            call through the gateway as core's channel door (its own channel's fixed calls, one ledger row each)
  inbound   the plugin POSTs /in on <its data folder>/inbound.sock with its token; the socket says which plugin it is
            (a container sees /data/inbound.sock). channel.parse + ingress decide; identity_of names the sender
  progress  one bubble per job (bridges/progress.py), for a channel that can edit

Run: python -m bridges.channels   (repo root; ASTRYX_CHANNELS_PORT, default 8486: /health on loopback, never /in)"""
import asyncio
import base64
import hmac
import json
import socket
import time
from pathlib import Path

import asyncpg
import uvicorn
from fastapi import FastAPI, HTTPException, Request

from .common import (Book, Outcome, describe_media, door_open, door_org_ok, env, identity_of, link_reply, listen,
                     live_steps_ok, media_path, reacted_message, reaction_signal, record_poll, released, renew,
                     resolve_quoted_body, signed, split_files, split_polls, update_poll_votes, vote_body, wire_chat,
                     wire_insert)
from .embed_root import Refused, owner_only, read_checked
from .progress import Progress
from astryx.core import address, channels  # noqa: E402  after .common, which puts src/ on the path
from astryx.plugins import channel as C, gateway as G, manifest as M, runtime, store  # noqa: E402

DSN, PORT = env("ASTRYX_DSN"), int(env("ASTRYX_CHANNELS_PORT", "8486") or 8486)
INBOUND_MAX = 32 * 1024 * 1024
pool: asyncpg.Pool | None = None


class PluginError(Exception):
    pass


class Lane:
    """One channel plugin: its routes, its bubbles, its calls."""

    def __init__(self, entry: dict, ch: channels.Channel, base: Path | None = None):
        acc = entry.get("accepted") or {}
        self.entry, self.ch, self.name, self.book = entry, ch, ch.name, Book(ch.name)
        self.token = store.token_of(ch.name, base)
        self.where = G.transport(entry, runtime.sock_of(entry, base))
        self.inbound_sock = None if self.where.get("uds") is None else Path(runtime.inbound_of(entry, base))
        self.down = ""                             # why its inbound isn't served ("" = it is)
        self.classes, self.pins = acc.get("classes") or {}, ({entry["id"]: acc["pin"]} if acc.get("pin") else {})
        self.bold = M.MARKUPS.get(ch.markup, "")
        self.progress = (Progress(lambda: pool, post=self._post, edit=self._edit, finish=self._finish,
                                  typing=self.typing if "typing" in ch.caps else None,
                                  edit_window=ch.edit_window or None, finish_keeps=ch.tombstones)
                         if "edit" in ch.caps else None)
        self.home, self.skipped = store.home(base) == entry["id"], set()
        self.claim = (f"((to_agent='owner' OR to_agent LIKE '{ch.person}-%') AND (thread LIKE '{ch.thread}:%' OR to_agent "
                      f"LIKE '{ch.person}-%')) OR {address.reaches_sql(ch.name)} OR (to_agent='owner' AND thread LIKE "
                      f"'tier-%' AND delivery->'release'->>'channel' = '{ch.name}')"
                      + (" OR (to_agent='owner' AND (thread IS NULL OR thread LIKE 't-%'))" if self.home else ""))

    def sign(self, agent: str, text: str, chat: str) -> str:
        return signed(agent, text, self.book.routes().chat(chat), self.bold)

    async def call(self, tool: str, args: dict, agent: str = "") -> dict:
        """One of the channel's fixed calls, through the gateway: admitted, pinned, on the ledger, and charged to the
        agent whose words it carries (§11: a chatty agent's cost never hides under core); core's own notes to core."""
        async with pool.acquire() as conn:
            out = await G.run(conn, {"entity": f"agent:{agent}" if agent else "core:channel", "agent": agent or "core",
                                     "via": "channel", "channel_of": self.entry["id"]}, self.entry, tool, args, where=self.where,
                              classes=self.classes, pins=self.pins, grants={self.entry["id"]})
        if out.get("do") != "call" or (out.get("result") or {}).get("isError"):
            raise PluginError(out.get("why") or f"{self.name}.{tool} failed")
        return C.result_of(out["result"])

    async def _post(self, agent, chat, line):
        return (await self.call("send", {"chat": chat, "text": self.sign(agent, line, chat)}, agent)).get("message_id")

    async def _edit(self, agent, chat, ph, line):
        await self.call("edit", {"chat": chat, "message_id": ph, "text": self.sign(agent, line, chat)}, agent)

    async def _finish(self, agent, chat, ph, steps):
        if self.ch.tombstones:                     # an unsend would leave "this message was deleted": one true line
            await self._edit(agent, chat, ph, f"✓ finished · {steps} step{'s' if steps != 1 else ''}")
        elif "unsend" in self.ch.caps:
            await self.call("unsend", {"chat": chat, "message_id": ph}, agent)

    async def typing(self, chat):
        try:
            await self.call("typing", {"chat": chat})
        except PluginError:
            pass                                   # cosmetic: never fails a message

    async def note(self, chat: str, line: str) -> None:
        try:
            await self.call("send", {"chat": chat, "text": line})
        except PluginError:
            pass

    # ------------------------------------------------------------------------------------------------------ outbound
    async def deliver(self, row) -> None:
        stamped = None
        if released(row) is not None:              # a tier release: only where its stamp names, the body from the store
            if (stamped := await door_open(pool, row, self.name, self.book.routes())) is None:
                return
            chat = str(stamped[0]["chat"])
        else:
            kind, chat = C.target(dict(row), self.ch, self.home)
            if kind == "doorbell":                 # the owner's own: the sender's home route, else seed's; never a guess
                rt = self.book.routes()
                chat = (route := rt.doorbell(row["from_agent"]) or rt.doorbell("seed")) and str(route["chat"])
                kind = "chat" if chat else "skip"
            if kind == "refuse":
                await pool.execute("UPDATE messages SET status='dead', delivered_at=now(), delivery=$2 WHERE id=$1",
                                   row["id"], json.dumps({"ok": False, "handle": f"{self.name}:?", "message_id": None,
                                                          "rendered": None, "error": chat}))
                return
            if kind == "skip":                     # left pending for its own consumer; said once
                if row["id"] not in self.skipped:
                    self.skipped.add(row["id"])
                    print(f"{self.name}: msg {row['id']} names no {self.name} chat: left for its surface", flush=True)
                return
            if not await door_org_ok(pool, row, self.name, self.book.routes(), chat):
                return
        agent, route, out = row["from_agent"], self.book.routes().chat(chat), Outcome()
        text, files = split_files(await cards_for(stamped[1] if stamped else row["body"], row["to_agent"] or ""))
        text, polls = split_polls(text, max_options=12)
        text = self.sign(agent, text, chat)
        try:
            ph = await self.progress.take(agent, chat, keep=live_steps_ok(route)) if self.progress else None
            for st in C.egress(text, files, polls, self.ch, chat, ph, lambda line: self.sign(agent, line, chat)):
                await self.step(st, agent, chat, route, out)
        except Exception as e:  # noqa: BLE001 — the receipt says so
            out.failed("deliver", e)
        if stamped:                                # no chat id and no private text back on the wire
            await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), delivery = coalesce(delivery, "
                               "'{}'::jsonb) || $3::jsonb WHERE id=$1", row["id"], out.status,
                               out.receipt(f"{self.name}:release", row["body"], door="released", classified=True))
        else:
            await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), delivery=$3 WHERE id=$1", row["id"],
                               out.status, out.receipt(f"{self.name}:{chat}", text, door="org-unstamped"))

    async def step(self, st: dict, agent: str, chat: str, route, out: Outcome) -> None:
        if "fail" in st:
            return out.failed(st["fail"], st["why"])
        if "file" in st:
            try:                                   # the SENDER's roots, not the host's reach (embed_root.py)
                name, data = read_checked(st["file"], agent, owner_only(self.name, route))
            except Refused as e:
                out.failed("file", f"refused: {e}")
                return await self.note(chat, f"(file {Path(st['file']).name} was NOT sent — {e})")
            st = {"call": "send", "args": {"chat": chat, "file": {"name": name, "data": base64.b64encode(data).decode()}},
                  "part": "file"}
        try:
            got = await self.call(st["call"], st["args"], agent)
        except PluginError as e:
            if st.get("else"):
                return await self.step(st["else"], agent, chat, route, out)
            out.failed(st["part"], e)
            return await self.note(chat, f"(a {st['part']} failed to send)") if st["part"] == "file" else None
        out.sent(got.get("message_id"))
        if st.get("record"):                       # an unrecorded poll is made LOUD, never silently uncounted
            q, opts, multi = st["record"]
            try:
                await record_poll(pool, str(got["poll_id"]), f"{self.ch.thread}:{chat}", agent, q, opts, multi)
            except Exception as e:  # noqa: BLE001
                out.failed("poll-record", e)
                await self.note(chat, f"⚠️ that poll was not recorded — votes on it cannot reach {agent}. DO NOT VOTE "
                                      f"ON IT. Please reply in text instead.")

    # ------------------------------------------------------------------------------------------------------- inbound
    async def inbound(self, ev: dict) -> dict:
        fb = C.fallback(self.ch, ev["uid"])
        if ev["event"] == "poll_vote":
            rec = await pool.fetchrow("SELECT * FROM polls WHERE msg_id=$1", ev["poll_id"])
            d = C.tally(dict(rec) if rec else None, self.ch, ev["uid"], ev["name"], ev["selected"],
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            if d["do"] == "drop":
                return {"ok": True, "dropped": d["why"]}
            await update_poll_votes(pool, ev["poll_id"], d["agg"], d["voters"])
            route = self.book.routes().chat(d["chat"].split(":", 1)[1])
            await wire_insert(pool, await identity_of(pool, self.name, ev["uid"], fb, route), self.name,
                              rec["agent"] or (route and route["agent"]) or "seed", d["chat"], "poll",
                              vote_body(rec["question"], [d["change"]], d["agg"]), route=route)
            return {"ok": True}
        route = self.book.routes().chat(ev["chat"])
        who = await identity_of(pool, self.name, ev["uid"], fb, route) if route else ""
        d = C.ingress(ev, self.ch, route, who)
        if d["do"] == "drop":
            return {"ok": True, "dropped": d["why"]}
        if d["do"] == "reaction":
            agent, snippet = await reacted_message(pool, d["thread"], d["message_id"])
            if agent is None:
                return {"ok": True, "dropped": "not on an agent's message"}
            await reaction_signal(pool, self.name, d["thread"], who, d["emoji"], agent, snippet)
            return {"ok": True}
        await renew(pool, route)
        if await link_reply(pool, self.name, route, ev["uid"], d["said"]):
            return {"ok": True, "linked": True}
        if d["closed"]:
            return {"ok": True, "dropped": "closed chat"}
        text = "\n".join([d["said"], *[await self.media(m) for m in d["media"]]]).strip()
        meta = d["meta"]
        if meta.get("reply_to_id") and not meta.get("reply_to_body"):
            meta["reply_to_body"] = await resolve_quoted_body(pool, meta["reply_to_id"])
        agents = await wire_chat(pool, who, self.name, route["agent"], d["thread"], d["label"] + text, meta,
                                 route=route, said=d["label"] + text)
        if live_steps_ok(route) and self.progress is not None:   # never on a tiered route (its second egress)
            for agent in agents:
                self.progress.open(agent, ev["chat"], d["thread"])
            if "typing" in self.ch.caps:
                asyncio.get_running_loop().create_task(self.typing(ev["chat"]))
        return {"ok": True, "agents": agents}

    async def media(self, m: dict) -> str:
        name = Path(str(m.get("name") or "file.bin")).name[:120] or "file.bin"
        try:
            data = base64.b64decode(m.get("data") or "", validate=True)
        except ValueError:
            return f"<file {name} attached, not readable>"
        dst = media_path(self.name, name)
        dst.write_bytes(data)
        return await describe_media(dst, str(m.get("kind") or ""))


CARD_RE = __import__("re").compile(r"\[\[card:([A-Za-z0-9_-]{24,64})\]\]")


async def cards_for(body: str, to: str) -> str:
    """A channel can't draw a card (§8b): each [[card:<key>]] becomes the card's text and, when the org has a front
    (ASTRYX_FRONT_URL) and the card's agent doesn't reach the tier, a link signed for THIS recipient (person:<to>) that
    expires. The card's key never leaves: a link carries its id, its viewer and its expiry, signed."""
    if "[[card:" not in body:
        return body
    import time
    from astryx.plugins import card as K
    base = env("ASTRYX_FRONT_URL").rstrip("/")
    for key in set(CARD_RE.findall(body)):
        row = await pool.fetchrow("SELECT id, plugin, tool, result, made_by FROM plugin_cards WHERE tenant = cog.tenant() "
                                  "AND key = $1", key)
        if row is None:
            body = body.replace(f"[[card:{key}]]", "")
            continue
        res = row["result"] if isinstance(row["result"], dict) else json.loads(row["result"])
        line = K.summary(row["plugin"], row["tool"], res)
        if base and to and not K.reaches_tier(row["made_by"]):
            try:
                from astryx.security import release
                line += f"\n{base}/card/{K.token(release.mac_key(), row['id'], f'person:{to}', int(time.time()) + K.TOKEN_TTL)}"
            except Exception:  # noqa: BLE001 — no release key: the text alone, never an unsigned link
                pass
        body = body.replace(f"[[card:{key}]]", line)
    return body


LANES: dict[str, Lane] = {}                        # by inbound socket path


def lanes(base: Path | None = None) -> list[Lane]:
    return [Lane(store.get(c.plugin, base), c, base) for c in channels.plugins() if store.get(c.plugin, base)]


app = FastAPI()


@app.get("/health")
async def health():
    down = {ln.name: ln.down for ln in ALL if ln.down}
    return {"ok": not down, "channels": sorted(ln.name for ln in ALL), "down": down}


@app.post("/in")
async def inbound(request: Request):
    lane = LANES.get(str((request.scope.get("server") or ("",))[0]))   # only a plugin's own socket names a lane
    if lane is None or not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {lane.token}"):
        raise HTTPException(403, "not this socket's plugin")
    raw = await request.body()
    if len(raw) > INBOUND_MAX:
        raise HTTPException(413, "an event is at most 32 MB")
    try:
        ev, why = C.parse(json.loads(raw))
    except ValueError:
        ev, why = None, "a JSON event"
    if ev is None:
        raise HTTPException(400, why)
    return await lane.inbound(ev)


ALL: list[Lane] = []


async def main() -> None:
    global pool
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
    socks = [socket.create_server(("127.0.0.1", PORT))]
    for ln in lanes():
        ALL.append(ln)
        await ln.book.refresh(pool)
        asyncio.create_task(ln.book.follow(pool))
        asyncio.create_task(listen(DSN, ln.claim, ln.deliver, ln.progress.on_step if ln.progress else _no_step))
    socks += inbound_sockets(ALL)
    await uvicorn.Server(uvicorn.Config(app, log_level="warning")).serve(sockets=socks)


def inbound_sockets(lanes_: list[Lane]) -> list[socket.socket]:
    """Each lane's inbound socket, bound in its own try: one lane's broken path is that lane down, loudly, and never
    the host down for every channel (abstractor-1 Y2)."""
    out = []
    for ln in lanes_:
        if ln.inbound_sock is None:
            continue
        try:
            out.append(bind(ln.inbound_sock))
            LANES[str(ln.inbound_sock)] = ln
        except OSError as e:
            ln.down = f"its inbound socket didn't bind ({type(e).__name__}: {e})"
            print(f"channels: ALARM {ln.name}: {ln.down}; its replies still go out", flush=True)
    return out


def bind(path: Path) -> socket.socket:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_socket() or path.is_symlink():
        path.unlink()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    return s


async def _no_step(ev) -> None:
    pass


if __name__ == "__main__":
    asyncio.run(main())
