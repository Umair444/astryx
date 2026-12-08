"""astryx channels — the one host of the company's channel plugins (unit astryx-channels; PLUGINS-PLAN.md).

A plugin only talks to its platform. Everything that decides who and what stays here, written once for every plugin,
the same code the built-in bridges run (bridges/common.py):

  outbound  a pending row on a plugin channel's threads (its CLAIM) -> the door (door_open / door_org_ok) -> the
            sender's label -> the plugin's /v1/send; [[file:]] embeds read through embed_root.read_checked (the
            SENDER's roots) and handed over as bytes; [[poll:]] to /v1/poll, recorded in `polls`; the receipt on the row
  progress  one bubble per job (bridges/progress.py), edited through /v1/edit, for a plugin that can edit
  inbound   the plugin POSTs /v1/inbound with its install token; the route, the sender's identity (identity_of: a
            plugin can never say "owner"), a closed chat's owner-only rule, the link reply and the media all decided
            here, then wire_chat
  webhooks  /plugins/<id>/hook is proxied to the plugin's /v1/hook, for a plugin whose manifest asks for one
  admin     /v1/admin/<id>/setup and /configure for the observatory (the host token, plugins/host.token)

A plugin's lane exists for each installed, enabled channel plugin with an endpoint. The host restarts itself when
installed.json changes (systemd's Restart=always brings it back with the new table: the channel table and every
reader derived from it are import-time).

Run: uvicorn bridges.plugin_host:app --host 127.0.0.1 --port 8486   (repo root)
"""
from __future__ import annotations

import asyncio
import re
import base64
import binascii
import hmac
import json
import os
import signal
import time
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .common import (Book, Outcome, describe_media, door_open, door_org_ok, env, identity_of, link_reply, listen,
                     live_steps_ok, media_path, reacted_message, reaction_signal, record_poll, released, renew,
                     resolve_quoted_body, signed, split_files, split_polls, update_poll_votes, vote_body, wire_chat,
                     wire_insert)
from .embed_root import Refused, owner_only, read_checked
from .disk_guard import DiskGuard, read_dead_timers, read_disk_percent
from .owner_surfaces import DOORBELL_SQL
from .progress import Progress
from .pulse_witness import PulseWitness
from .providers import registry
from .providers.plugin import Client, PluginError, PluginProvider, file_part

from astryx.core import address, channels  # noqa: E402
from astryx.plugins import manifest as M, runtime, store  # noqa: E402

DSN = env("ASTRYX_DSN")
PORT = int(env("ASTRYX_CHANNELS_PORT", "8486") or 8486)
INBOUND_MAX = 32 * 1024 * 1024          # one inbound event, media included
TEXT_MAX = 16000

HOME_AGENT = "seed"                     # whose home route an un-routed doorbell rings
pool: asyncpg.Pool | None = None
LANES: dict[str, "Lane"] = {}


def claim_sql(c: channels.Channel) -> str:
    """The rows a plugin channel's lane delivers: the owner's on its threads, its people's, a linked person answered on
    its threads (address.reaches_sql), and a tier release stamped for it. Names and prefixes are the manifest's
    validated ones (lowercase letters, digits, dashes): safe to splice."""
    p, t, n = c.person, c.thread, c.name
    return (f"((to_agent='owner' OR to_agent LIKE '{p}-%') AND (thread LIKE '{t}:%' OR to_agent LIKE '{p}-%')) "
            f"OR {address.reaches_sql(n)} "
            f"OR (to_agent='owner' AND thread LIKE 'tier-%' AND delivery->'release'->>'channel' = '{n}')")


class Lane:
    """One installed channel plugin: its routes, its progress bubbles, its door and its inbound."""

    def __init__(self, entry: dict, ch: channels.Channel):
        self.entry, self.ch, self.name = entry, ch, ch.name
        self.token = store.token_of(ch.name)
        self.endpoint = runtime.endpoint_of(entry)
        self.kind = (entry["manifest"].get("runtime") or {}).get("type")
        self.client = Client(ch.name, self.endpoint, self.token)
        self.proc = None                           # a process plugin the host started
        self.caps = set(ch.caps)
        self.bold = M.MARKUPS.get(ch.markup, "")
        self.book = Book(ch.name)
        self.home = ch.name == channels.HOME     # the owner's home channel: his un-threaded doorbell rings here
        self.claim = claim_sql(ch) + (f" OR (to_agent='owner' AND {DOORBELL_SQL})" if self.home else "")
        self.skipped: set[int] = set()
        self.progress = (Progress(lambda: pool, post=self._post, edit=self._edit, finish=self._finish,
                                  typing=self._typing if "typing" in self.caps else None)
                         if "edit" in self.caps else None)
        self.state: dict = {"state": "starting"}

    # -------------------------------------------------------------- helpers
    def routes(self):
        return self.book.routes()

    def sign(self, agent: str, text: str, chat: str) -> str:
        return signed(agent, text, self.routes().chat(chat), self.bold)

    async def allow(self, chat: str, label: str) -> dict | None:
        """ALLOW ALL (routing.ANY): a DIRECT chat with no route of its own wrote, and the owner lets every chat in. Its
        own route is added (to the ALLOW ALL agent, open, replies only), so it is listed on the plugin page for the
        owner to brief, move or stop, and the agent only ever answers chats that wrote first. A chat the owner turned
        off has a row and is never re-added. Groups, and any id the channel can't call a direct chat, stay out."""
        rt = self.routes()
        if rt.any is None or channels.chat_kind(self.name, chat) != "dm":
            return None
        from astryx.core import routes as table
        from .routing import ANY, validate
        for _ in range(3):
            ver = await table.version(pool, self.name)
            rows = await table.standing(pool, self.name)
            if any(str(r.get("chat")) == str(chat) for r in rows):
                break                              # routed meanwhile, or turned off by the owner: theirs to decide
            agent = str(rt.any["agent"])
            mine = [r for r in rows if r.get("agent") == agent and r.get("enabled") and str(r.get("chat")) != ANY]
            if len(mine) == 1 and mine[0].get("home") is not True:
                mine[0]["home"] = True             # its one chat stays its doorbell now that it has two
            rows.append({"chat": chat, "agent": agent, "enabled": True, "open": True, "show": "replies",
                         "note": f"{label} -> {agent} (let in: all chats allowed)"})
            if problems := validate(rows):
                print(f"{self.name}: allow-all did not add a chat: {problems[0]}", flush=True)
                return None
            try:
                await table.put(pool, self.name, rows, ver, by="allow-all")
                break
            except table.Conflict:
                continue
        await self.book.refresh(pool)
        return self.routes().chat(chat)

    def thread_of(self, chat: str) -> str:
        return f"{self.ch.thread}:{chat}"

    def fallback(self, uid) -> str:
        """An unlinked sender's wire name: <person>-<their id>, never with an '@' (the wire reads agent@org, so
        wa-923…@s.whatsapp.net sent the agent's reply to an "org" s.whatsapp.net, which the gateway refused). A
        platform address is named by its local part, as the built-in bridge named it (wa-<digits>)."""
        local = str(uid).split("@", 1)[0]
        return f"{self.ch.person}-{re.sub(r'[^A-Za-z0-9._-]', '-', local)}"

    async def configure(self) -> None:
        """Hand the plugin every setting (secrets included) and where to post inbound: on start and after the owner
        configures it."""
        inbound = (f"http://127.0.0.1:{PORT}/v1/inbound" if self.endpoint.startswith("http")
                   else runtime.inbound_of(self.entry))
        await self.client.post("/v1/configure", settings=store.config_of(self.name), inbound=inbound)

    # ------------------------------------------------------------- progress
    async def _post(self, agent, chat, line):
        return (await self.client.post("/v1/send", chat=chat, text=self.sign(agent, line, chat), files=[])).get("message_id")

    async def _edit(self, agent, chat, ph, line):
        await self.client.post("/v1/edit", chat=chat, message_id=ph, text=self.sign(agent, line, chat))

    async def _finish(self, agent, chat, ph, steps):
        if "unsend" in self.caps:
            await self.client.post("/v1/unsend", chat=chat, message_id=ph)

    async def _typing(self, chat):
        await self.client.post("/v1/typing", chat=chat)

    async def on_step(self, ev: dict) -> None:
        if self.progress is not None:
            await self.progress.on_step(ev)

    # ------------------------------------------------------------- outbound
    async def deliver(self, row) -> None:
        thread, T, P = row["thread"] or "", self.ch.thread + ":", self.ch.person + "-"
        stamped = None
        if released(row) is not None:              # plan-9139 S1c: only where its stamp names; the body from the store
            stamped = await door_open(pool, row, self.name, self.routes())
            if stamped is None:
                return
            chat = str(stamped[0]["chat"])
        elif self.home and row["to_agent"] == "owner" and (not thread or thread.startswith("t-")):
            rt = self.routes()                     # UN-THREADED: the owner doorbell, by design (the home channel's)
            route = rt.doorbell(row["from_agent"]) or rt.doorbell(HOME_AGENT)
            chat = route and str(route["chat"])
            if not chat:
                if row["id"] not in self.skipped:   # left pending: the web chat shows it; refusing to guess a chat
                    self.skipped.add(row["id"])
                    print(f"{self.name}: doorbell msg {row['id']} has no route for {row['from_agent']!r} and no "
                          f"{HOME_AGENT!r} home route — left for the web chat", flush=True)
                return
            if not await door_org_ok(pool, row, self.name, rt, chat):
                return
        else:
            to = row["to_agent"] or ""
            if not (thread.startswith(T) or to.startswith(P)):
                return                             # not this surface's row
            chat = thread[len(T):] if thread.startswith(T) else to[len(P):]
            if not chat:
                return
            if not await door_org_ok(pool, row, self.name, self.routes(), chat):
                return                             # S1c: an unstamped row only to a declared org route
        agent = row["from_agent"]
        text, files = split_files(stamped[1] if stamped else row["body"])
        text, polls = split_polls(text, max_options=12)
        text = self.sign(agent, text, chat)
        out = Outcome()
        route = self.routes().chat(chat)
        try:
            ph = await self.progress.take(agent, chat, keep=live_steps_ok(route)) if self.progress else None
            sent = False
            if text and ph is not None:
                try:                               # the reply replaces the progress bubble
                    await self.client.post("/v1/edit", chat=chat, message_id=ph, text=text[:TEXT_MAX])
                    out.sent(ph)
                    sent = True
                except PluginError:
                    pass                           # falls through to a send of its own
            if text and not sent:
                try:
                    got = await self.client.post("/v1/send", chat=chat, text=text[:TEXT_MAX], files=[])
                    out.sent(got.get("message_id"))
                except PluginError as e:
                    out.failed("text", e)
            for f in files:
                name = Path(f).name
                if "media" not in self.caps:
                    out.failed("file", "this channel carries no files")
                    continue
                try:                               # the SENDER's roots, not the host's reach (embed_root.py)
                    name, data = read_checked(f, agent, owner_only(self.name, route))
                except Refused as e:
                    out.failed("file", f"refused: {e}")
                    await self._note(chat, f"(file {name} was NOT sent — {e})")
                    continue
                try:
                    got = await self.client.post("/v1/send", chat=chat, text="", files=[file_part(name, data)])
                    out.sent(got.get("message_id"))
                except PluginError as e:
                    out.failed("file", e)
                    await self._note(chat, f"(file {name} failed to send)")
            for q, opts, multi in polls:
                await self._poll(chat, agent, q, opts, multi, out)
        except Exception as e:  # noqa: BLE001 — the receipt says so
            out.failed("deliver", e)
        if stamped:                                # no chat id and no private text back on the wire
            await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), "
                               "delivery = coalesce(delivery, '{}'::jsonb) || $3::jsonb WHERE id=$1", row["id"],
                               out.status, out.receipt(f"{self.name}:release", row["body"], door="released",
                                                       classified=True))
        else:
            await pool.execute("UPDATE messages SET status=$2, delivered_at=now(), delivery=$3 WHERE id=$1",
                               row["id"], out.status, out.receipt(f"{self.name}:{chat}", text, door="org-unstamped"))

    async def _note(self, chat: str, line: str) -> None:
        try:
            await self.client.post("/v1/send", chat=chat, text=line, files=[])
        except PluginError:
            pass

    async def _poll(self, chat, agent, q, opts, multi, out: Outcome) -> None:
        if "poll" not in self.caps:                # no native polls: the options as text (server.mjs takes yes/no)
            try:
                lines = "\n".join(f"{i}. {o}" for i, o in enumerate(opts, 1))
                got = await self.client.post("/v1/send", chat=chat, text=self.sign(agent, f"{q}\n{lines}", chat),
                                             files=[])
                out.sent(got.get("message_id"))
            except PluginError as e:
                out.failed("poll", e)
            return
        try:
            got = await self.client.post("/v1/poll", chat=chat, question=q[:300], options=[o[:100] for o in opts],
                                         multi=multi)
            pid = str(got["poll_id"])
        except (PluginError, KeyError) as e:
            out.failed("poll", e)
            return
        try:
            await record_poll(pool, pid, self.thread_of(chat), agent, q, opts, multi)
        except Exception as e:  # noqa: BLE001 — an unrecorded poll is made LOUD, never silently uncounted
            out.failed("poll-record", e)
            retracted = False
            if "unsend" in self.caps and got.get("message_id") is not None:
                try:
                    await self.client.post("/v1/unsend", chat=chat, message_id=got["message_id"])
                    retracted = True
                except PluginError:
                    pass
            await self._note(chat, f"⚠️ that poll was not recorded — votes on it cannot reach {agent}."
                                   + (" It has been removed." if retracted else " DO NOT VOTE ON IT.")
                                   + f" Please reply in text instead. ({type(e).__name__})")

    # -------------------------------------------------------------- inbound
    async def inbound(self, ev: dict) -> dict:
        kind = ev.get("event")
        if kind == "message":
            return await self.on_message(ev)
        if kind == "reaction":
            return await self.on_reaction(ev)
        if kind == "poll_vote":
            return await self.on_poll_vote(ev)
        raise HTTPException(400, "event: message, reaction or poll_vote")

    @staticmethod
    def _sender(ev: dict) -> tuple[str, str, str]:
        s = ev.get("sender") if isinstance(ev.get("sender"), dict) else {}
        uid = str(s.get("id") or "").strip()
        if not uid or len(uid) > 200 or any(ch.isspace() for ch in uid):
            raise HTTPException(400, "sender.id: the platform's id of who sent it")
        return uid, str(s.get("name") or "")[:120], str(s.get("username") or "")[:120]

    def _chat(self, ev: dict) -> str:
        chat = str(ev.get("chat") or "").strip()
        if not chat or len(chat) > 300:
            raise HTTPException(400, "chat: the platform's chat id")
        return chat

    async def _media(self, ev: dict) -> list[str]:
        lines = []
        for m in (ev.get("media") or [])[:10]:
            if not isinstance(m, dict):
                continue
            name = Path(str(m.get("name") or "file.bin")).name[:120] or "file.bin"
            try:
                data = base64.b64decode(m.get("data") or "", validate=True)
            except (binascii.Error, ValueError):
                lines.append(f"<file {name} attached, not readable>")
                continue
            dst = media_path(self.name, name)
            dst.write_bytes(data)
            lines.append(await describe_media(dst, str(m.get("kind") or "")))
        return lines

    async def on_message(self, ev: dict) -> dict:
        chat = self._chat(ev)
        uid, display, username = self._sender(ev)
        route = self.routes().chat(chat)          # the owner's routes and the agents' connections: one table
        if route is None:
            local = str(uid).split("@", 1)[0]
            route = await self.allow(chat, display or (f"+{local}" if local.isdigit() else local))
        if route is None:
            print(f"{self.name}: no route for chat {chat} (from {uid}) — dropped", flush=True)
            return {"ok": True, "dropped": "no route"}
        await renew(pool, route)
        text = str(ev.get("text") or "").strip()[:TEXT_MAX]
        for got in await self._media(ev):
            text = f"{text}\n{got}" if text else got
        if not text:
            return {"ok": True, "dropped": "empty"}
        who = await identity_of(pool, self.name, uid, self.fallback(uid), route)   # the one minter
        if await link_reply(pool, self.name, route, uid, text):
            return {"ok": True, "linked": True}
        if who != "owner":
            if not route.get("open"):
                print(f"{self.name}: sender {uid} on closed chat {chat} — dropped (the owner only)", flush=True)
                return {"ok": True, "dropped": "closed chat"}
            text = f"{display or uid}: {text}"
        meta = {"sender_id": uid, "username": username, "display_name": display}
        rep = ev.get("reply_to") if isinstance(ev.get("reply_to"), dict) else {}
        if rep.get("id"):
            meta["reply_to_id"] = str(rep["id"])
            meta["reply_to_body"] = str(rep.get("text") or "").strip() or await resolve_quoted_body(pool, str(rep["id"]))
        agents = await wire_chat(pool, who, self.name, route["agent"], self.thread_of(chat), text, meta, route=route,
                                 said=text)
        if live_steps_ok(route):                  # S1c: never on a tiered route (its second egress)
            if self.progress is not None:
                for agent in agents:
                    self.progress.open(agent, chat, self.thread_of(chat))
            if "typing" in self.caps:
                try:
                    await self._typing(chat)
                except PluginError:
                    pass
        return {"ok": True, "agents": agents}

    async def on_reaction(self, ev: dict) -> dict:
        chat = self._chat(ev)
        uid, _d, _u = self._sender(ev)
        route = self.routes().chat(chat)
        if route is None:
            return {"ok": True, "dropped": "no route"}
        who = await identity_of(pool, self.name, uid, self.fallback(uid), route)
        if who != "owner" and not route.get("open"):
            return {"ok": True, "dropped": "closed chat"}
        emoji = str(ev.get("emoji") or "").strip()[:40]
        if not emoji:
            return {"ok": True, "dropped": "cleared"}
        agent, snippet = await reacted_message(pool, self.thread_of(chat), str(ev.get("message_id") or ""))
        await reaction_signal(pool, self.name, self.thread_of(chat), who, emoji, agent or route["agent"], snippet)
        return {"ok": True}

    async def on_poll_vote(self, ev: dict) -> dict:
        """The voter's CURRENT selections (option indices or option texts): we own the votes state."""
        uid, display, _u = self._sender(ev)
        pid = str(ev.get("poll_id") or "")
        rec = await pool.fetchrow("SELECT * FROM polls WHERE msg_id=$1", pid)
        if not rec or not str(rec["chat"]).startswith(self.ch.thread + ":"):
            return {"ok": True, "dropped": "no such poll"}
        opts = json.loads(rec["options"])
        picked = []
        for s in ev.get("selected") or []:
            if isinstance(s, int) and not isinstance(s, bool) and 0 <= s < len(opts):
                picked.append(opts[s])
            elif isinstance(s, str) and s in opts:
                picked.append(s)
        votes = json.loads(rec["votes"]) if rec["votes"] else {}
        voters = [v for v in votes.get("voters", []) if str(v.get("jid")) != uid]
        if picked:
            voters.append({"jid": uid, "name": display or "?", "selected": picked,
                           "voted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        agg = {o: sum(1 for v in voters if o in (v.get("selected") or [])) for o in opts}
        await update_poll_votes(pool, pid, agg, voters)
        chat = rec["chat"]
        route = self.routes().chat(chat.removeprefix(self.ch.thread + ":"))
        changes = [f'{display or uid} → {", ".join(picked) if picked else "(retracted)"}']
        # the SENDER-GATE: `owner` only when the voter's handle is the owner's own (identity_of), never the room
        await wire_insert(pool, await identity_of(pool, self.name, uid, self.fallback(uid), route), self.name,
                          rec["agent"] or (route and route["agent"]) or "seed", chat, "poll",
                          vote_body(rec["question"], changes, agg), route=route)
        return {"ok": True}


# ----------------------------------------------------------------------- app
def lanes_from_store() -> dict[str, Lane]:
    out = {}
    for e in store.read():
        c = channels.BY_NAME.get(e["id"])
        rt = (e["manifest"].get("runtime") or {}).get("type")
        if not (e.get("enabled") and (e.get("endpoint") or rt in M.RUNTIMES) and c is not None and c.plugin):
            continue
        out[c.name] = Lane(e, c)
    return out


def host_token() -> str:
    f = store.root() / "host.token"
    try:
        return f.read_text().strip()
    except OSError:
        import secrets
        f.parent.mkdir(parents=True, exist_ok=True)
        tok = secrets.token_urlsafe(32)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(tok)
        return tok


def _stamp() -> float:
    try:
        return (store.root() / "installed.json").stat().st_mtime
    except OSError:
        return 0.0


_updating = 0      # this host's own auto-update in flight: its root-tool call runs in this service's cgroup


async def watch_store(every: float = 2.0) -> None:
    """installed.json changed (an install, an enable, an endpoint): restart, so the channel table is read again. Not
    while this host's own auto-update runs: the update writes installed.json BEFORE it starts the new container, and a
    restart then killed that root-tool call mid-way (the container was created, never started). It restarts after."""
    seen = _stamp()
    while True:
        await asyncio.sleep(every)
        now = _stamp()
        if now != seen and not _updating:
            print("channels: installed plugins changed — restarting to read them", flush=True)
            os.kill(os.getpid(), signal.SIGTERM)
            return


async def supervise(lane: Lane) -> None:
    """A process plugin the host runs: started in its code folder, restarted with a backoff when it exits (a plugin
    that keeps crashing is retried every 60 s at most, and its lane says error)."""
    delay = 1.0
    logf = runtime.data_dir(lane.name) / "plugin.log"
    while True:
        started = time.time()
        try:
            with open(logf, "ab") as log:
                lane.proc = runtime.start_process(lane.entry, log=log)
            print(f"channels: {lane.name} started (pid {lane.proc.pid})", flush=True)
            while lane.proc.poll() is None:
                await asyncio.sleep(1)
            rc = lane.proc.returncode
            lane.state = {"state": "error", "detail": f"the plugin exited ({rc})"}
            print(f"channels: {lane.name} exited ({rc})", flush=True)
        except Exception as e:  # noqa: BLE001
            lane.state = {"state": "error", "detail": f"the plugin did not start ({type(e).__name__}: {str(e)[:160]})"}
            print(f"channels: {lane.name} did not start: {e}", flush=True)
        delay = 1.0 if time.time() - started > 60 else min(delay * 2, 60)
        await asyncio.sleep(delay)


def stop_process(lane: Lane) -> None:
    p = lane.proc
    if p is None or p.poll() is not None:
        return
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(5)
    except Exception:  # noqa: BLE001
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass


async def serve_core_socket(sock: Path | None = None) -> None:
    """The plugins' door to core on a unix socket (<plugins>/.core/core.sock): the same app, no network port. A
    SHARED plugin's door is in this company's tenant folder instead, which the root tool makes when the plugin is
    turned on (so it is waited for, never made here: its owner and group are the root tool's to set)."""
    import uvicorn
    if sock is None:
        sock = runtime.core_sock()
        sock.parent.mkdir(parents=True, exist_ok=True)
    while not sock.parent.is_dir():
        await asyncio.sleep(1)
    sock.unlink(missing_ok=True)
    server = uvicorn.Server(uvicorn.Config(app, uds=str(sock), lifespan="off", log_level="warning"))
    server.install_signal_handlers = lambda: None   # the main server owns the signals
    await server.serve()


async def auto_update(every: float = 6 * 3600) -> None:
    """A plugin whose manifest says auto_update (its platform changes under it, and an old plugin stops working)
    takes the catalog's newer version by itself: the same judged, signed path as the owner's Update button. The
    install rewrites installed.json, so this host restarts onto it (watch_store)."""
    global _updating
    import random
    from astryx.plugins import catalog as C, market
    await asyncio.sleep(random.uniform(120, 900))          # not every company at the same minute
    while True:
        try:
            if any(e["manifest"].get("auto_update") is True and e.get("source") == "catalog" for e in store.read()):
                plugins = await asyncio.to_thread(C.fetch, C.policy())
                for pid, ver in market.updates(plugins).items():
                    if (store.get(pid) or {}).get("manifest", {}).get("auto_update") is True:
                        _updating += 1
                        try:
                            await asyncio.to_thread(market.update, pid)
                        finally:
                            _updating -= 1
                        print(f"channels: {pid} updated itself to {ver}", flush=True)
        except Exception as e:  # noqa: BLE001 — the catalog away or a refused update: say so, try again next time
            print(f"channels: auto-update: {type(e).__name__}: {str(e)[:200]}", flush=True)
        await asyncio.sleep(every)


async def watchdogs(every: float = 30.0) -> None:
    """The org's out-of-band watchdogs, on the one service every org always runs (they rode the WhatsApp bridge):
    the pulse witness (a dead clock rings the owner un-threaded: his home channel, or the web chat) and the disk
    guard (DB-free: through the home plugin straight, else a row while the database still writes). Fail-open."""
    async def read_pulse_age():
        row = await pool.fetchrow("SELECT extract(epoch FROM now() - max(last_eval))::float AS age FROM triggers "
                                  "WHERE enabled")
        return row["age"] if row else None

    async def ring_owner(body: str):
        await wire_insert(pool, "pulse-witness", "local", "owner", None, "chat", body)

    async def disk_send(body: str):
        lane = LANES.get(channels.HOME)
        route = lane and (lane.routes().doorbell(HOME_AGENT))
        if lane is not None and route:
            await lane.client.post("/v1/send", chat=str(route["chat"]), text=body, files=[])
            return
        await wire_insert(pool, "disk-guard", "local", "owner", None, "chat", body)

    witness = PulseWitness(read_pulse_age, ring_owner)
    guard = DiskGuard(read_disk_percent, read_dead_timers, disk_send)
    while True:
        for beat in (witness.tick, guard.tick):
            try:
                await beat()
            except Exception:  # noqa: BLE001 — both are guests here: never break the host
                pass
        await asyncio.sleep(every)


async def keep_configured(lane: Lane) -> None:
    """Configure the plugin until it takes it (a container may still be starting), then poll its setup state."""
    delay = 1.0
    while True:
        try:
            await lane.configure()
            break
        except PluginError as e:
            lane.state = {"state": "error", "detail": str(e)}
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
    while True:
        try:
            lane.state = await lane.client.get("/v1/setup")
        except PluginError as e:
            lane.state = {"state": "error", "detail": str(e)}
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(_):
    global pool
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
    LANES.clear()
    LANES.update(lanes_from_store())
    host_token()
    tasks = [asyncio.create_task(watch_store()), asyncio.create_task(serve_core_socket()),
             asyncio.create_task(watchdogs()), asyncio.create_task(auto_update())]
    for lane in LANES.values():
        registry.providers()[lane.name] = PluginProvider(lane.name, lane.client, tuple(lane.caps))   # link replies
        await lane.book.refresh(pool)
        if lane.kind == "process" and not lane.entry.get("endpoint"):
            tasks.append(asyncio.create_task(supervise(lane)))
        if runtime.is_shared(lane.entry) and not lane.entry.get("endpoint"):
            tasks.append(asyncio.create_task(serve_core_socket(runtime.shared_core_sock(lane.entry))))
        tasks += [asyncio.create_task(lane.book.follow(pool)),
                  asyncio.create_task(listen(DSN, lane.claim, lane.deliver, lane.on_step)),
                  asyncio.create_task(keep_configured(lane))]
    print(f"channels: {len(LANES)} plugin lane(s): {', '.join(LANES) or 'none'}", flush=True)
    yield
    for t in tasks:
        t.cancel()
    for lane in LANES.values():
        stop_process(lane)
        await lane.client.aclose()
    await pool.close()


app = FastAPI(lifespan=lifespan)


def _bearer(req: Request) -> str:
    h = req.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else ""


def lane_of_token(tok: str) -> Lane | None:
    if not tok:
        return None
    hit = None
    for lane in LANES.values():                    # every lane compared: no early exit on the first match
        if lane.token and hmac.compare_digest(lane.token, tok):
            hit = lane
    return hit


@app.post("/v1/inbound")
async def inbound(req: Request):
    lane = lane_of_token(_bearer(req))
    if lane is None:
        raise HTTPException(401, "not an installed plugin's token")
    if int(req.headers.get("content-length") or 0) > INBOUND_MAX:
        raise HTTPException(413, "too large")
    body = await req.body()
    if len(body) > INBOUND_MAX:
        raise HTTPException(413, "too large")
    try:
        ev = json.loads(body)
    except ValueError:
        raise HTTPException(400, "JSON")
    if not isinstance(ev, dict):
        raise HTTPException(400, "an event object")
    return await lane.inbound(ev)


HOOK_HEADERS = ("content-type", "user-agent", "x-hub-signature", "x-hub-signature-256", "x-signature-ed25519",
                "x-signature-timestamp", "x-telegram-bot-api-secret-token", "x-slack-signature",
                "x-slack-request-timestamp")


@app.api_route("/plugins/{pid}/hook", methods=["GET", "POST"])
async def hook(pid: str, req: Request):
    """A platform's webhook, for a plugin that declared one (permissions.webhook): passed to its /v1/hook as is."""
    lane = LANES.get(pid)
    if lane is None or not (lane.entry["manifest"].get("permissions") or {}).get("webhook"):
        raise HTTPException(404, "no such webhook")
    body = await req.body()
    if len(body) > INBOUND_MAX:
        raise HTTPException(413, "too large")
    headers = {k: v for k, v in req.headers.items() if k.lower() in HOOK_HEADERS}
    try:
        r = await lane.client.raw(req.method, "/v1/hook", content=body, headers=headers, params=dict(req.query_params))
    except Exception:  # noqa: BLE001
        raise HTTPException(502, "the plugin did not answer")
    return Response(r.content, status_code=r.status_code, media_type=r.headers.get("content-type"))


def _admin(req: Request) -> None:
    if not hmac.compare_digest(_bearer(req) or "-", host_token()):
        raise HTTPException(401, "the host token")


@app.get("/v1/admin/{pid}/setup")
async def admin_setup(pid: str, req: Request):
    _admin(req)
    lane = LANES.get(pid)
    if lane is None:
        return {"state": "stopped"}
    try:
        lane.state = await lane.client.get("/v1/setup")
    except PluginError as e:
        lane.state = {"state": "error", "detail": str(e)}
    return lane.state


@app.post("/v1/admin/{pid}/configure")
async def admin_configure(pid: str, req: Request):
    _admin(req)
    lane = LANES.get(pid)
    if lane is None:
        raise HTTPException(404, "not running")
    try:
        await lane.configure()
        lane.state = await lane.client.get("/v1/setup")
    except PluginError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=502)
    return {"ok": True, **lane.state}


@app.get("/health")
async def health():
    return {"ok": True, "lanes": {n: {"routes": len(l.routes()), "state": l.state.get("state"), "kind": l.kind,
                                      "pid": l.proc.pid if l.proc is not None and l.proc.poll() is None else None,
                                      "jobs": sorted({a for a, _c in l.progress.jobs}) if l.progress else []}
                                  for n, l in LANES.items()}}
