"""astryx · plugins · login: the org's credential at a plugin's publisher (docs/design/plugins.md §15).

Two kinds, one record in the plugin's 0600 secrets file: a KEY the owner pasted, or a SIGN-IN (OAuth 2.1) at a hosted
plugin's publisher, whose tokens core holds because core carries the bearer.

    start(pid, url, redirect)   owner: register a client, keep one pending sign-in, return the publisher's page to open
    finish(pid, url, landed)    owner: the ONLY place a code is exchanged
    bearer(pid, url)            a call: what to send, refreshed when it is about to run out; never a sign-in
    sign_out(pid)               forget it, and tell the publisher

What holds it up:
- A plugin's manifest is a stranger's words, so nothing in it says where the owner signs in or a token goes. Every
  address (sign-in page, registration, token, revocation) must be https on the plugin url's OWN registrable domain
  (`own`): a plugin naming another company's sign-in would otherwise be sent the owner's token for that company.
  This holds where everything under that domain is the publisher's. It doesn't where a company lets strangers publish
  by path on the domain it signs people in at, nor for a shared domain newer than the suffix list (`SUFFIXES_OF`).
- A credential goes only to the url it was obtained for: an update that moves the plugin has to be signed in again.
- A code is useless without the verifier, which never leaves the pending row. State and PKCE are what stop a planted
  code, not the session cookie: a page on another loopback port is same-site and gets that cookie too.
- A new client at every sign-in, with one return address, so no stored client can have a stale one.
None of it is a wall against a process running as our own user, which can read the file."""
from __future__ import annotations

import asyncio
import base64
import fcntl
import hashlib
import hmac
import ipaddress
import secrets
import socket
import time
from contextlib import asynccontextmanager
from importlib.metadata import version
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from publicsuffixlist import PublicSuffixList

from . import decide as D, store

SUFFIXES = PublicSuffixList()                      # bundled, its private section (github.io, workers.dev) included
SUFFIXES_OF = version("publicsuffixlist").rsplit(".", 1)[-1]                   # the list's date, YYYYMMDD
PENDING_S, EARLY_S, TIMEOUT, WAIT_S = 600, 60, 10.0, 20.0
WELL_KNOWN = "/.well-known/oauth-"


class Refused(Exception):
    """No sign-in, or no credential to send: why, in a line."""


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


async def _ask(plugin_url: str, method: str, url: str, **body) -> tuple[int, dict]:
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


def _words(host: str, status: int, got: dict) -> str:
    """The publisher's own words for a refusal, bounded, marked as its."""
    said = D._clean(str(got.get("error_description") or got.get("error") or f"status {status}"))[:200]
    return f"{host} said: {said}"


# ------------------------------------------------------------------------------------------------------- signing in
def _same(a, b: str) -> bool:
    """The same address, one trailing slash aside."""
    return isinstance(a, str) and (a == b or a + "/" == b or a == b + "/")


async def _discover(url: str) -> dict:
    """The publisher's sign-in server, as it describes itself (RFC 9728, RFC 8414), every address checked."""
    async def first(base: str, name: str, path: str) -> dict:
        for p in dict.fromkeys((path.rstrip("/"), "")):
            status, got = await _ask(url, "GET", f"{base}{WELL_KNOWN}{name}{p}")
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


async def start(pid: str, url: str, redirect: str, scopes: list[str] | None = None) -> str:
    """Begin the owner's sign-in; returns the publisher's page to open. `redirect` names the org and the plugin, and is
    the client's only return address. A sign-in already begun is replaced."""
    meta = await _discover(url)
    methods = meta.get("token_endpoint_auth_methods_supported") or []
    status, client = await _ask(url, "POST", meta["registration_endpoint"], json={
        "client_name": "astryx", "redirect_uris": [redirect], "response_types": ["code"],
        "grant_types": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_method": "none" if "none" in methods else "client_secret_post"})
    host = urlsplit(meta["registration_endpoint"]).hostname
    if status not in (200, 201) or not client.get("client_id"):
        raise Refused(_words(host, status, client))
    if client.get("redirect_uris", [redirect]) != [redirect]:
        raise Refused(f"{host} registered another return address")
    row = {"state": secrets.token_urlsafe(32), "verifier": secrets.token_urlsafe(64), "until": time.time() + PENDING_S,
           "redirect": redirect, "url": url, "issuer": meta["issuer"], "names_issuer":
           bool(meta.get("authorization_response_iss_parameter_supported")), "token_endpoint": meta["token_endpoint"],
           "revocation_endpoint": meta.get("revocation_endpoint"),
           "client": {k: client[k] for k in ("client_id", "client_secret") if client.get(k)}}
    store.seal(pid, lambda s: s.__setitem__("signing_in", row))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(row["verifier"].encode()).digest()).rstrip(b"=").decode()
    page = meta["authorization_endpoint"]
    return page + ("&" if urlsplit(page).query else "?") + urlencode({
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect, "state": row["state"],
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": url,
        **({"scope": " ".join(scopes)} if scopes else {})})


async def finish(pid: str, url: str, landed: str) -> None:
    """Exchange the code the owner's browser came back with. `landed` is the address it landed on, whole: it has to be
    the pending sign-in's own return address, plus what the publisher added."""
    got = {k: v[0] for k, v in parse_qs(urlsplit(landed).query, keep_blank_values=True).items()}

    def take(s: dict) -> dict:                     # single use, whatever comes of it; another's state takes nothing
        row = s.get("signing_in") or {}
        return s.pop("signing_in") if row and hmac.compare_digest(got.get("state", "").encode(), row["state"].encode()) else {}
    row = store.seal(pid, take)
    if not row or row["until"] < time.time() or row["url"] != url or not landed.startswith(row["redirect"] + "&"):
        raise Refused("this isn't a sign-in waiting here (it lasts ten minutes, once): press Sign in again")
    if (row["names_issuer"] or "iss" in got) and got.get("iss") != row["issuer"]:
        raise Refused("the answer came from another sign-in server")
    host = urlsplit(row["issuer"]).hostname
    if not got.get("code"):
        raise Refused(_words(host, 0, got) if got.get("error") else f"{host} sent no code")
    status, t = await _token(row, grant_type="authorization_code", code=got["code"], redirect_uri=row["redirect"],
                             code_verifier=row["verifier"])
    if status != 200 or not t.get("access_token"):
        raise Refused(_words(host, status, t))
    rec = {k: row[k] for k in ("url", "issuer", "token_endpoint", "revocation_endpoint", "client")}
    store.seal(pid, lambda s: s.__setitem__("login", {**rec, **_tokens(t)}))


async def _token(rec: dict, **grant) -> tuple[int, dict]:
    return await _ask(rec["url"], "POST", rec["token_endpoint"], data={**grant, **rec["client"], "resource": rec["url"]})


def _tokens(t: dict) -> dict:
    """What a token answer gives; `until` is absolute, None when the publisher names no end."""
    lasts = t.get("expires_in")
    return {"access": t["access_token"], **({"refresh": t["refresh_token"]} if t.get("refresh_token") else {}),
            "until": time.time() + float(lasts) if isinstance(lasts, (int, float)) else None}


# ------------------------------------------------------------------------------------------------------- using it
def _record(pid: str) -> dict:
    """The credential as kept, {} when there is none. A bare key, kept before a credential named its url, is none: where
    it may go can't be known, so it is pasted again."""
    rec = store.secrets(pid).get("login")
    return rec if isinstance(rec, dict) else {}


def signed_in(pid: str, url: str) -> bool:
    return _record(pid).get("url") == url


def signing_in(pid: str) -> str | None:
    """Where its owner is signing in now: the host, or None."""
    row = store.secrets(pid).get("signing_in") or {}
    return urlsplit(row["issuer"]).hostname if row and row["until"] > time.time() else None


async def bearer(pid: str, url: str) -> str:
    """What a call to the plugin at `url` carries ("" = the org has no credential there). Refused when it has one that
    can't be used; the owner signs in again, never a call."""
    rec = _record(pid)
    if not rec:
        return ""
    if rec["url"] != url:
        raise Refused(f"{pid} moved to another address since you signed in: sign in again")
    if "key" in rec:
        return rec["key"]
    if _fresh(rec):
        return rec["access"]
    async with _alone(pid):                        # a publisher may end the whole sign-in when a refresh token is used twice
        rec = _record(pid)
        if rec.get("url") != url:
            raise Refused(f"{pid} was signed out")
        return rec["access"] if _fresh(rec) else await _refresh(pid, rec)


def stale(pid: str, sent: str) -> None:
    """The publisher turned down `sent`: the next call renews it, and learns there whether the sign-in is over."""
    def mark(s: dict) -> None:
        if sent and _record(pid).get("access") == sent:
            s["login"]["until"] = 0
    store.seal(pid, mark)


def secrets_of(pid: str) -> list[str]:
    """Every secret of its credential, to cut from what the plugin answers (too short to tell from a word: left)."""
    rec = _record(pid)
    got = (rec.get("key"), rec.get("access"), rec.get("refresh"), (rec.get("client") or {}).get("client_secret"))
    return [x for x in got if x and len(x) >= 8]


def _fresh(rec: dict) -> bool:
    return rec["until"] is None or rec["until"] > time.time() + EARLY_S


async def _refresh(pid: str, rec: dict) -> str:
    """A new access token, at the address the sign-in came from. No answer keeps the old one: whether the publisher
    already replaced it can't be known. A publisher that says it is over ends it here too."""
    if not rec.get("refresh"):
        raise Refused(f"{pid}'s sign-in ran out: sign in again")
    status, t = await _token(rec, grant_type="refresh_token", refresh_token=rec["refresh"])
    new = {**rec, **_tokens(t)} if status == 200 and t.get("access_token") else None
    over = t.get("error") in ("invalid_grant", "invalid_client")

    def write(s: dict) -> None:
        if _record(pid).get("refresh") != rec["refresh"]:      # signed out, or in again, meanwhile. Not the whole record:
            return                                 # a 401 elsewhere marks it stale, and these tokens must still be kept
        if new:
            s["login"] = new
        elif over:
            s.pop("login")
    store.seal(pid, write)
    if new:
        return new["access"]
    raise Refused(f"{pid}'s sign-in {'ended: sign in again' if over else 'could not be renewed: try later'}")


@asynccontextmanager
async def _alone(pid: str):
    """One refresh at a time across every process of the org. Not the secrets file's own lock: this one is held while
    the publisher answers. Asked for again and again, never waited on in a thread: a caller that gives up leaves nothing."""
    with open(store.root() / pid / "refresh.lock", "a") as f:
        end = time.monotonic() + WAIT_S
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > end:
                    raise Refused(f"{pid}'s sign-in is being renewed: try later") from None
                await asyncio.sleep(0.05)
        yield


def paste(pid: str, url: str, key: str) -> None:
    """Keep a key the owner pasted, for the plugin at `url`."""
    store.seal(pid, lambda s: s.__setitem__("login", {"url": url, "key": key}))


async def sign_out(pid: str) -> None:
    """Forget the credential, then tell the publisher (it may not hear)."""
    def drop(s: dict) -> dict:
        s.pop("signing_in", None)
        rec = _record(pid)
        s.pop("login", None)
        return rec
    rec = store.seal(pid, drop)
    if rec.get("revocation_endpoint"):
        try:
            await _ask(rec["url"], "POST", rec["revocation_endpoint"],
                       data={"token": rec.get("refresh") or rec["access"], **rec["client"]})
        except Refused:
            pass
