"""A channel plugin as a ChannelProvider: the one client of the plugin HTTP contract (PLUGINS-PLAN.md).

The plugin serves the contract at its install's endpoint, "http://host:port" (a container) or "unix:/path.sock" (a
process). Every call carries the install's token (Authorization: Bearer). The provider is registered per installed,
enabled channel plugin (registry.providers()), so the MCP channel tools and a link reply reach a plugin the same way
they reach a built-in bridge's platform. It never decides who may receive what: callers do (the door, in the host).

    POST /v1/send     {chat, text, files: [{name, mime, data: base64}], reply_to?} -> {message_id}
    POST /v1/edit     {chat, message_id, text}                                     (capability edit)
    POST /v1/unsend   {chat, message_id}                                           (capability unsend)
    POST /v1/typing   {chat}                                                       (capability typing)
    POST /v1/react    {chat, message_id, emoji}                                    (capability react)
    POST /v1/poll     {chat, question, options, multi} -> {poll_id, message_id}    (capability poll)
    POST /v1/contacts {query} -> {matches: [{chat, label, number?, registered}]}   (capability contacts)
    POST /v1/configure {settings, inbound}                                         every setting, secrets included
    GET  /v1/health   -> {ok}
    GET  /v1/setup    -> {state: needs_config|pairing|ready|error, qr?, code?, url?, detail?}
"""
from __future__ import annotations

import base64
import mimetypes

import httpx

from .base import ChannelProvider, Contact, NotSupported, Poll, SendResult


class PluginError(RuntimeError):
    pass


class Client:
    """One install's contract client (async). `endpoint` "http://…" or "unix:/…"."""

    def __init__(self, pid: str, endpoint: str, token: str, timeout: float = 30):
        self.pid, self.endpoint, self.token = pid, endpoint, token
        if endpoint.startswith("unix:"):
            self.http = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=endpoint[5:]),
                                          base_url="http://plugin", timeout=timeout)
        else:
            self.http = httpx.AsyncClient(base_url=endpoint.rstrip("/"), timeout=timeout)

    async def call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            r = await self.http.request(method, path, json=body, headers={"Authorization": f"Bearer {self.token}"})
        except httpx.HTTPError as e:
            raise PluginError(f"{self.pid} {path}: unreachable ({type(e).__name__})") from e
        try:
            d = r.json()
        except ValueError:
            d = {}
        if r.status_code >= 300 or not isinstance(d, dict) or d.get("ok") is False:
            why = (d.get("error") if isinstance(d, dict) else "") or r.text
            raise PluginError(f"{self.pid} {path}: {r.status_code} {str(why)[:200]}")
        return d

    async def post(self, path: str, **body) -> dict:
        return await self.call("POST", path, body)

    async def get(self, path: str) -> dict:
        return await self.call("GET", path)

    async def raw(self, method: str, path: str, *, content: bytes, headers: dict, params) -> httpx.Response:
        return await self.http.request(method, path, content=content, params=params,
                                       headers={**headers, "Authorization": f"Bearer {self.token}"})

    async def aclose(self) -> None:
        await self.http.aclose()


def file_part(name: str, data: bytes) -> dict:
    return {"name": name, "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
            "data": base64.b64encode(data).decode()}


class PluginProvider(ChannelProvider):
    """A channel plugin as a provider (NAME is set per instance: one class, every plugin)."""

    def __init__(self, name: str, client: Client, caps: tuple[str, ...] = ()):
        self.NAME, self.client, self.caps = name, client, caps

    async def search_contacts(self, query):
        """The chats the owner can route, found by the plugin (capability contacts): a typed number it has asked its
        platform about (`registered` false: no account there, shown and not offered), or a name it knows."""
        if "contacts" not in self.caps:
            raise NotSupported(self.NAME)
        got = await self.client.post("/v1/contacts", query=str(query))
        out = []
        for m in got.get("matches") or []:
            if not isinstance(m, dict) or not isinstance(m.get("label"), str):
                continue
            chat = str(m.get("chat") or "")
            out.append(Contact(self.NAME, f"{self.NAME}:{chat}" if chat else "", m["label"][:120],
                               str(m["number"]) if m.get("number") else None,
                               {"registered": m.get("registered") is not False}))
        return out

    async def resolve(self, handle):
        raise NotSupported(self.NAME)

    async def list_chats(self):
        raise NotSupported(self.NAME)

    async def send(self, dest: str, text: str | None = None, *, files: tuple[str, ...] = (),
                   poll: Poll | None = None) -> SendResult:
        handle = f"{self.NAME}:{dest}"
        try:
            mid = None
            if text:
                mid = (await self.client.post("/v1/send", chat=dest, text=text, files=[])).get("message_id")
            if poll is not None:
                if "poll" not in self.caps:
                    return SendResult(self.NAME, bool(mid), handle, mid, text or "", error="this channel has no polls")
                got = await self.client.post("/v1/poll", chat=dest, question=poll.question, options=poll.options,
                                             multi=poll.multi)
                mid = mid or got.get("message_id")
            note = "files are sent by the bridge (the door reads them), not this tool" if files else None
            return SendResult(self.NAME, True, handle, None if mid is None else str(mid), text or "", note=note)
        except PluginError as e:
            return SendResult(self.NAME, False, handle, error=str(e))


def installed() -> dict[str, PluginProvider]:
    """A provider per installed, enabled channel plugin with an endpoint and a channel row (the registry's)."""
    out: dict[str, PluginProvider] = {}
    try:
        from astryx.core import channels
        from astryx.plugins import store
        from astryx.plugins import runtime
        for e in store.read():
            c = channels.BY_NAME.get(e["id"])
            if e.get("enabled") and c is not None and c.plugin:
                out[c.name] = PluginProvider(c.name, Client(c.name, runtime.endpoint_of(e), store.token_of(e["id"])),
                                             c.caps)
    except Exception as ex:  # noqa: BLE001 — a broken plugin store never breaks the built-in channels
        print(f"providers: plugins not read ({type(ex).__name__}: {str(ex)[:120]})", flush=True)
    return out
