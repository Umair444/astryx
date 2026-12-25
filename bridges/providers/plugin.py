"""The provider of every channel a plugin carries (astryx.core.channels.plugins): one class, the channel's name its only
difference. Reads are core's own questions to the plugin (astryx.plugins.reads); a send is the channel's fixed call through
the gateway, on the ledger. The plugin's entry is read per call, so a new version the owner hasn't accepted is refused at once."""
from __future__ import annotations

import re

import asyncpg

from ..common import env
from .base import ChannelProvider, Chat, Contact, NotSupported, Poll, SendResult
from astryx.core import channels  # noqa: E402  after ..common, which puts src/ on the path
from astryx.plugins import gateway, reads, runtime, store  # noqa: E402


class PluginProvider(ChannelProvider):
    def __init__(self, name: str) -> None:
        self.NAME = name

    def _source(self) -> reads.Source:
        if "contacts" not in channels.BY_NAME[self.NAME].caps:
            raise NotSupported(f"{self.NAME} shares no contacts")
        src = next((s for s in reads.sources() if s.channel == self.NAME), None)
        if src is None:
            raise gateway.Unanswered(f"{self.NAME} is off or waits for the owner's review")
        return src

    def _contact(self, c: dict) -> Contact:
        """A number the platform says has no account is shown with no handle: there is nothing to write to."""
        return Contact(self.NAME, f"{self.NAME}:{c['id']}" if c.get("registered") is not False else "", c["name"], c["number"], c)

    async def search_contacts(self, query: str) -> list[Contact]:
        return [self._contact(c) for c in await reads.contacts(self._source(), query)]

    async def search_typed(self, query: str) -> list[Contact]:
        return [self._contact(c) for c in await reads.contacts(self._source(), query, lookup=True)]

    async def resolve(self, handle: str) -> Contact | None:
        """Whose handle this is: the contact with that id, else the one whose number it is (a platform may know a person
        under an id of its own and only name their number). Asked by the id's own part, which both hold."""
        chat = handle.partition(":")[2]
        local = re.split("[@:]", chat)[0]
        found = await reads.contacts(self._source(), local) if local else []
        c = next((c for c in found if c["id"] == chat), None) or next(
            (c for c in found if (c["number"] or "").lstrip("+") == local), None)
        return self._contact(c) if c else None

    async def list_chats(self) -> list[Chat]:
        return [Chat(self.NAME, f"{self.NAME}:{c['id']}", c["name"], "group" if c["kind"] == "group" else "dm")
                for c in await reads.chats(self._source()) if c["kind"] != "other"]

    async def send(self, dest: str, text: str | None = None, *, files: tuple[str, ...] = (),
                   poll: Poll | None = None) -> SendResult:
        handle, entry = f"{self.NAME}:{dest}", store.get(self.NAME)
        calls = ([("send", {"chat": dest, "text": text})] if text else []) + (
            [("poll", {"chat": dest, "question": poll.question, "options": poll.options, "multi": poll.multi})] if poll else [])
        try:
            if entry is None:
                raise gateway.CallFailed(f"{self.NAME} isn't installed")
            if files:
                raise gateway.CallFailed("files go through the channel's host, not here")
            if channels.chat_kind(self.NAME, dest) == "unknown":
                raise gateway.CallFailed(f"{dest!r} isn't one of {self.NAME}'s chat ids")
            conn = await asyncpg.connect(env("ASTRYX_DSN"))
            try:
                got = [await gateway.channel_call(conn, entry, gateway.transport(entry, runtime.sock_of(entry)), tool, args)
                       for tool, args in calls]
            finally:
                await conn.close()
        except Exception as e:  # noqa: BLE001 — a send never raises for a delivery problem: it reports one
            return SendResult(self.NAME, False, handle, error=str(e)[:200])
        return SendResult(self.NAME, True, handle, message_id=next((i for g in got for i in g.values() if i), None),
                          rendered=text or "")
