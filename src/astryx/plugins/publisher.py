"""astryx · plugins · publisher: the road to a hosted plugin's publisher, for signing in there (docs/design/plugins.md §15).

    own(url, plugin_url)            why an address is not the publisher's
    ask(plugin_url, method, url)    one request, through Guard
    discover(url)                   its sign-in server, as it describes itself, every address checked

A plugin's manifest is a stranger's words, so nothing in it says where the owner signs in or a token goes. Every address
(sign-in page, registration, token, revocation) must be https on the plugin url's OWN registrable domain (`own`): a
plugin naming another company's sign-in would otherwise be sent the owner's token for that company. This holds where
everything under that domain is the publisher's. It doesn't where a company lets strangers publish by path on the domain
it signs people in at, nor for a shared domain newer than the suffix list (`SUFFIXES_OF`).

Its own module because only signing in needs these packages: login imports it where it asks, so reading a credential, a
plugin call and everything built on them run without."""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from importlib.metadata import version
from urllib.parse import urlsplit

import httpx
from publicsuffixlist import PublicSuffixList

from .login import Refused

SUFFIXES = PublicSuffixList()                      # bundled, its private section (github.io, workers.dev) included
SUFFIXES_OF = version("publicsuffixlist").rsplit(".", 1)[-1]                   # the list's date, YYYYMMDD
TIMEOUT = 10.0
WELL_KNOWN = "/.well-known/oauth-"


class NoAnswer(Refused):
    """The publisher didn't answer, so what it did is unknown."""


# ------------------------------------------------------------------------------------------------- where it may go
def own(url: str, plugin_url: str) -> str:
    """Why `url` is NOT the plugin's publisher ("" = it is): https, and the plugin url's own registrable domain. Pure."""
    u, p = urlsplit(url or ""), urlsplit(plugin_url)
    if u.scheme != "https" or u.username is not None:
        return f"{u.hostname or 'an address'} isn't a plain https address"
    domain = lambda h: SUFFIXES.privatesuffix((h or "").lower())  # noqa: E731
    if not domain(u.hostname) or domain(u.hostname) != domain(p.hostname):
        return f"{u.hostname} isn't on the plugin's own domain ({p.hostname})"
    return ""


async def _resolve(host: str, port: int) -> list[str]:
    try:
        got = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return [a[4][0] for a in got]


class Guard(httpx.AsyncBaseTransport):
    """Every request of a sign-in goes through here: to the publisher's own domain, at a public address, connected to the
    very address that was checked (a name that answers differently the second time gets nowhere)."""

    def __init__(self, plugin_url: str):
        self.plugin_url, self.inner = plugin_url, httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if why := own(str(request.url), self.plugin_url):
            raise Refused(why)
        host = request.url.host
        found = await _resolve(host, request.url.port or 443)
        if not found:
            raise NoAnswer(f"{host} has no address")
        if not all(ipaddress.ip_address(a).is_global for a in found):
            raise Refused(f"{host} is a private address")
        return await self.inner.handle_async_request(httpx.Request(
            request.method, request.url.copy_with(host=found[0]), headers=request.headers, stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host}))

    async def aclose(self) -> None:
        await self.inner.aclose()


async def ask(plugin_url: str, method: str, url: str, **body) -> tuple[int, dict]:
    """(status, its JSON object or {}). A redirect is an answer, never followed."""
    try:
        async with httpx.AsyncClient(transport=Guard(plugin_url), timeout=TIMEOUT, trust_env=False) as c:
            r = await c.request(method, url, headers={"accept": "application/json"}, **body)
    except httpx.HTTPError as e:
        raise NoAnswer(f"{urlsplit(url).hostname} didn't answer ({type(e).__name__})") from None
    try:
        got = r.json()
    except ValueError:
        got = {}
    return r.status_code, got if isinstance(got, dict) else {}


# ------------------------------------------------------------------------------------------------- what it says
def _same(a, b: str) -> bool:
    """The same address, one trailing slash aside."""
    return isinstance(a, str) and (a == b or a + "/" == b or a == b + "/")


async def discover(url: str) -> dict:
    """The publisher's sign-in server, as it describes itself (RFC 9728, RFC 8414), every address checked."""
    async def first(base: str, name: str, path: str) -> dict:
        for p in dict.fromkeys((path.rstrip("/"), "")):
            status, got = await ask(url, "GET", f"{base}{WELL_KNOWN}{name}{p}")
            if status == 200 and got:
                return got
        return {}
    u = urlsplit(url)
    issuer = f"https://{u.netloc}"
    about = await first(issuer, "protected-resource", u.path)
    if about:
        if not _same(about.get("resource"), url):
            raise Refused("its sign-in is for another address than the plugin's")
        issuer = str((about.get("authorization_servers") or [issuer])[0])
        if why := own(issuer, url):
            raise Refused(why)
    i = urlsplit(issuer)
    meta = await first(f"https://{i.netloc}", "authorization-server", i.path)
    if not _same(meta.get("issuer"), issuer):
        raise Refused(f"{i.hostname} doesn't describe a sign-in astryx can use")
    if not meta.get("registration_endpoint"):
        raise Refused(f"{i.hostname} only takes apps registered by hand")
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise Refused(f"{i.hostname} doesn't protect a sign-in's code (PKCE)")
    for k in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
        if (meta.get(k) or k != "revocation_endpoint") and (why := own(meta.get(k), url)):
            raise Refused(why)
    return meta
