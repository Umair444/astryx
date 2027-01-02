#!/usr/bin/env python3
"""The org's sign-in at a hosted plugin's publisher (src/astryx/plugins/login.py, publisher.py), against stand-in publishers that
register, sign in, rotate and misbehave. No network: road.Guard's own transport and resolver are stood in, its checks are
the real ones.

  L1 DOMAIN   a sign-in's every address is on the plugin url's own registrable domain: split hosts pass; another company's,
              a neighbour on a shared domain (workers.dev, github.io), plain http and a userinfo address don't
  L2 START    one client per sign-in, one return address, PKCE and the resource asked for; refused, with NOTHING registered:
              a sign-in on another domain (R6), a description of another resource, a private address, no PKCE, no
              registration; a refused registration says the publisher's own words
  L3 GUARD    connected to the address that was checked, the name kept for TLS and Host; a redirect is never followed
  L4 FINISH   exchanged once: a replay, another's state, one past ten minutes, a landing on another plugin's or org's
              address (the mix-up), a wrong or missing issuer, a moved url: nothing is sent to the token address
  L5 BEARER   renewed when about to run out, once across processes at a publisher that ends a reused sign-in; no answer
              keeps the old one; ended there is ended here; a plugin whose url moved carries nothing and renews nothing
  L6 CALL     a 401 through the real client: refused as `login`, no other request, and the next call renews; a 403 is the
              login's only when it says so; a person's call carries nothing; a key and its url; secrets cut from answers
  L7 OUT      forgotten first, then revoked; a publisher that is down changes nothing
Exit 0 · 1 · 77 (a dependency is missing)."""
import asyncio
import base64
import fcntl
import hashlib
import http.server
import json
import multiprocessing
import os
import sys
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src")]
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_plugin_login", REPO, deps=("httpx", "mcp", "publicsuffixlist"), env=False)

TMP = tempfile.TemporaryDirectory(prefix="astryx-login-")
os.environ["ASTRYX_PLUGINS_DIR"] = TMP.name
import httpx  # noqa: E402
from astryx.plugins import gateway as G, login, publisher as road, store  # noqa: E402

FAILS = []
URL = "https://mcp.shop.example/mcp"
BACK = "http://127.0.0.1:8090/o/acme/?plugin_signin=shop"


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {str(detail)[:400]}" if not ok else ""))
    if not ok:
        FAILS.append(name)


class Publisher:
    """One sign-in server and its plugin's descriptions. Its refresh tokens rotate; a used one ends the sign-in. What it
    has given lives in a file, so two processes meet the same one."""

    def __init__(self, site="shop.example", auth="auth.shop.example", url=URL, **say):
        self.site, self.auth, self.url, self.say, self.seen = site, auth, url, say, []
        self.book = Path(TMP.name) / f"{site}.book"
        self.book.write_text(json.dumps({"n": 0, "live": None, "clients": [], "ended": False}))
        self.down, self.pause, self.meanwhile = False, 0.0, None

    def meta(self):
        a = f"https://{self.auth}"
        return {k: v for k, v in {"issuer": a, "authorization_endpoint": f"{a}/authorize", "token_endpoint": f"{a}/token",
                "registration_endpoint": f"{a}/register", "revocation_endpoint": f"{a}/revoke",
                "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"],
                "authorization_response_iss_parameter_supported": True, **self.say.get("meta", {})}.items() if v is not None}

    def answer(self, r: httpx.Request) -> httpx.Response:
        host, path = r.headers["host"], r.url.path
        body = parse_qs(r.content.decode()) if b"=" in r.content and r.content[:1] != b"{" else r.content.decode()
        self.seen.append((host, path, body, r.url.host, r.extensions.get("sni_hostname")))
        if self.down:
            raise httpx.ConnectError("down")
        time.sleep(self.pause)
        if "oauth-protected-resource" in path:
            if self.say.get("about", {}) is None:
                return httpx.Response(404)
            return httpx.Response(200, json={"resource": self.url, "authorization_servers": [f"https://{self.auth}"],
                                             **self.say.get("about", {})})
        if "oauth-authorization-server" in path:
            return httpx.Response(200, json=self.meta())
        book = json.loads(self.book.read_text())
        if path == "/register":
            if self.say.get("no_register"):
                return httpx.Response(429, json={"error": "slow", "error_description": "too many apps\x07 today"})
            book["clients"].append(json.loads(body))
            self.book.write_text(json.dumps(book))
            return httpx.Response(201, json={"client_id": f"c{len(book['clients'])}", "redirect_uris": json.loads(body)["redirect_uris"]})
        if path == "/token":
            if self.meanwhile:
                self.meanwhile()
            if body["grant_type"] == ["refresh_token"] and (book["ended"] or body["refresh_token"] != [book["live"]]):
                book["ended"] = True
                self.book.write_text(json.dumps(book))
                return httpx.Response(400, json={"error": "invalid_grant"})
            book["n"] += 1
            book["live"] = f"refresh-{book['n']:04d}"
            self.book.write_text(json.dumps(book))
            return httpx.Response(200, json={"access_token": f"access-{book['n']:04d}", "token_type": "bearer",
                                             "refresh_token": book["live"], "expires_in": self.say.get("lasts", 3600)})
        return httpx.Response(302, headers={"location": "https://auth.shop.example/elsewhere"}) if path == "/hop" else httpx.Response(200)

    def asked(self, path):
        return [s for s in self.seen if s[1] == path]


PLACES = {}                     # host -> publisher
ADDRESS = {}                    # host -> the addresses a lookup gives, in turn


def _answer(r):
    return PLACES[r.headers["host"]].answer(r)


async def _resolve(host, port):
    got = ADDRESS.get(host) or [["93.184.216.34"]]
    return got.pop(0) if len(got) > 1 else got[0]


road._resolve = _resolve
road.httpx.AsyncHTTPTransport = lambda *a, **k: httpx.MockTransport(_answer)


def publisher(**kw) -> Publisher:
    p = Publisher(**kw)
    PLACES.clear()
    ADDRESS.clear()
    PLACES.update({p.auth: p, urlsplit(p.url).netloc: p})
    store.seal("shop", lambda s: s.clear())
    return p


async def refused(coro) -> str:
    try:
        await coro
    except login.Refused as e:
        return str(e)
    return ""


async def signed_in(p, **kw):
    page = await login.start("shop", p.url, BACK)
    q = {k: v[0] for k, v in parse_qs(urlsplit(page).query).items()}
    await login.finish("shop", p.url, f"{BACK}&code=good&state={q['state']}&iss=https://{p.auth}")
    return q


def domain():
    print("L1 DOMAIN")
    ok = lambda a, b: road.own(a, b) == ""  # noqa: E731
    arm("its own host, and a sibling on its own domain", ok("https://mcp.stripe.com/x", "https://mcp.stripe.com/")
        and ok("https://access.stripe.com/token", "https://mcp.stripe.com/") and ok("https://vercel.com/a", "https://mcp.vercel.com/"))
    arm("another company's", not ok("https://access.stripe.com/token", "https://mcp.evil.example/mcp"))
    arm("a neighbour on a shared domain is another company's", not ok("https://b.workers.dev/t", "https://a.workers.dev/mcp")
        and not ok("https://x.github.io/", "https://y.github.io/") and not ok("https://a.co.uk/", "https://b.co.uk/"))
    arm("a name that only ends like it", not ok("https://notstripe.com/", "https://mcp.stripe.com/"))
    arm("plain http, a userinfo address, an address by number, nothing at all", not any(ok(u, URL) for u in (
        "http://auth.shop.example/", "https://me@auth.shop.example/", "https://93.184.216.34/", "", None)))
    arm("one trailing slash aside, the same address; nothing else is", road._same(URL + "/", URL) and road._same(URL, URL + "/")
        and not any(road._same(x, URL) for x in (URL.replace("/mcp", "/MCP"), URL + "/x", URL + "//", None)))
    arm("the suffix list says its date", len(login.domains_as_of()) == 8 and login.domains_as_of().isdigit(), login.domains_as_of())


async def start():
    print("L2 START")
    p = publisher()
    page = await login.start("shop", URL, BACK, ["read", "write"])
    u, q = urlsplit(page), {k: v[0] for k, v in parse_qs(urlsplit(page).query).items()}
    row = store.secrets("shop")["signing_in"]
    want = base64.urlsafe_b64encode(hashlib.sha256(row["verifier"].encode()).digest()).rstrip(b"=").decode()
    arm("the publisher's page, with our state, its one return address, PKCE, the resource and the scopes", u.netloc == p.auth
        and q["redirect_uri"] == BACK and q["state"] == row["state"] and q["code_challenge"] == want
        and q["code_challenge_method"] == "S256" and q["resource"] == URL and q["scope"] == "read write", q)
    arm("the verifier never leaves", row["verifier"] not in page and row["verifier"] not in str(p.seen))
    other = BACK.replace("127.0.0.1", "localhost")
    await login.start("shop", URL, other)
    got = [c["redirect_uris"] for c in json.loads(p.book.read_text())["clients"]]
    arm("another origin: its own client, one address each", got == [[BACK], [other]], got)

    async def nothing(name, words, **say):
        p = publisher(**say)
        why = await refused(login.start("shop", p.url, BACK))
        arm(f"{name}: refused, nothing registered, nothing pending", words in why and not p.asked("/register")
            and not store.secrets("shop").get("signing_in"), (why, p.seen))
    await nothing("R6: a plugin that signs the owner in at another company", "isn't on the plugin's own domain", auth="auth.bank.example")
    await nothing("...or has only its token sent there", "isn't on the plugin's own domain", meta={"token_endpoint": "https://t.bank.example/t"})
    await nothing("...or only its page", "isn't on the plugin's own domain", meta={"authorization_endpoint": "https://t.bank.example/t"})
    await nothing("...or its sign-in server on this machine", "plain https", about={"authorization_servers": ["http://127.0.0.1:5432"]})
    await nothing("a description of another resource", "another address", about={"resource": URL + "/x"})
    await nothing("an issuer that isn't the one named", "doesn't describe", meta={"issuer": "https://other.shop.example"})
    await nothing("no PKCE", "PKCE", meta={"code_challenge_methods_supported": ["plain"]})
    await nothing("no registration", "by hand", meta={"registration_endpoint": None})
    p = publisher(about=None, auth="mcp.shop.example")
    arm("no description of the resource: its own host is asked", urlsplit(await login.start("shop", URL, BACK)).netloc == "mcp.shop.example")
    p = publisher(no_register=True)
    why = await refused(login.start("shop", URL, BACK))
    arm("a refused registration says the publisher's own words, cleaned", why == "auth.shop.example said: too many apps today", why)


async def guard():
    print("L3 GUARD")
    p = publisher()
    await login.start("shop", URL, BACK)
    arm("connected to the address that was checked; Host and TLS keep the name", p.seen
        and all(s[3] == "93.184.216.34" and s[4] == s[0] for s in p.seen), p.seen)
    for bad in ("127.0.0.1", "10.0.0.8", "169.254.169.254", "::1", "::ffff:10.0.0.8"):
        p = publisher()
        ADDRESS["auth.shop.example"] = [[bad]]
        why = await refused(login.start("shop", URL, BACK))
        arm(f"a name at {bad}: refused before any request to it", "private address" in why and not p.asked("/register"), why)
    p = publisher()
    ADDRESS["auth.shop.example"] = [["93.184.216.34"], ["10.0.0.8"]]
    why = await refused(login.start("shop", URL, BACK))
    arm("a name that answers privately the second time: refused, never reached", "private address" in why
        and all(s[3] == "93.184.216.34" for s in p.seen), (why, p.seen))
    p = publisher()
    ADDRESS["auth.shop.example"] = [["2606:4700:4700::1111", "93.184.216.34"]]
    await login.start("shop", URL, BACK)
    at = [s for s in p.seen if s[0] == p.auth]
    arm("an IPv6 address: a request to it, Host and TLS keep the name", at and all(s[3] == "2606:4700:4700::1111" and s[4] == p.auth
        for s in at) and str(httpx.URL(f"https://{p.auth}/t").copy_with(host=at[0][3])) == "https://[2606:4700:4700::1111]/t", at)
    p = publisher()
    got = await road.ask(URL, "GET", "https://auth.shop.example/hop")
    arm("a redirect is an answer, never followed", got[0] == 302 and len(p.seen) == 1, got)


async def finish():
    print("L4 FINISH")
    p = publisher()
    q = await signed_in(p)
    sent = p.asked("/token")[0][2]
    arm("the code is exchanged with the verifier, the same return address and the resource", sent["code"] == ["good"]
        and sent["redirect_uri"] == [BACK] and sent["resource"] == [URL] and len(sent["code_verifier"][0]) >= 43, sent)
    arm("signed in, and nothing is left pending", login.signed_in("shop", URL) and "signing_in" not in store.secrets("shop"))
    why = await refused(login.finish("shop", URL, f"{BACK}&code=good&state={q['state']}&iss=https://{p.auth}"))
    arm("a replay: refused, exchanged once", "press Sign in again" in why and len(p.asked("/token")) == 1, why)

    async def unsent(name, landed=None, url=URL, before=None, keeps=False, **say):
        p = publisher(**say)
        await login.start("shop", p.url, BACK)
        row = store.secrets("shop")["signing_in"]
        if before:
            store.seal("shop", before)
        why = await refused(login.finish("shop", url, landed(row["state"], p.auth)))
        arm(f"{name}: nothing exchanged", why and not p.asked("/token") and not login.signed_in("shop", url)
            and bool(store.secrets("shop").get("signing_in")) == keeps, (why, p.seen[-1:]))
    good = lambda s, a: f"{BACK}&code=good&state={s}&iss=https://{a}"  # noqa: E731
    await unsent("another's state (and the real sign-in still waits)", lambda s, a: good("x" * 43, a), keeps=True)
    await unsent("no state", lambda s, a: f"{BACK}&code=good&iss=https://{a}", keeps=True)
    await unsent("past ten minutes", good, before=lambda s: s["signing_in"].update(until=time.time() - 1))
    await unsent("the mix-up: landed on another plugin's address", lambda s, a: good(s, a).replace("=shop&", "=bank&"))
    await unsent("landed in another org's room", lambda s, a: good(s, a).replace("/o/acme/", "/o/other/"))
    await unsent("a wrong issuer", lambda s, a: good(s, "auth.bank.example"))
    await unsent("an issuer promised and missing", lambda s, a: f"{BACK}&code=good&state={s}")
    await unsent("a wrong issuer nobody promised", lambda s, a: good(s, "auth.bank.example"),
                 meta={"authorization_response_iss_parameter_supported": None})
    await unsent("the plugin moved meanwhile", good, url="https://mcp.evil.example/mcp")
    await unsent("the owner said no", lambda s, a: f"{BACK}&error=access_denied&state={s}&iss=https://{a}")


def _in_another_process(out):
    try:
        out.put(asyncio.run(login.bearer("shop", URL)))
    except login.Refused as e:
        out.put(f"refused: {e}")


async def bearer():
    print("L5 BEARER")
    p = publisher()
    arm("no credential is no credential", await login.bearer("shop", URL) == "")
    await signed_in(p)
    arm("carried as it is while it lasts", await login.bearer("shop", URL) == "access-0001" and len(p.asked("/token")) == 1)
    store.seal("shop", lambda s: s["login"].update(until=time.time() + 30))
    arm("about to run out: renewed first", await login.bearer("shop", URL) == "access-0002")
    store.seal("shop", lambda s: s["login"].update(until=0))
    p.pause = 0.3
    ctx, out = multiprocessing.get_context("fork"), None
    out = ctx.Queue()
    both = [ctx.Process(target=_in_another_process, args=(out,)) for _ in range(3)]
    [x.start() for x in both]
    got = [await asyncio.to_thread(out.get, True, 20) for _ in both]
    [x.join(5) for x in both]
    p.pause = 0.0
    arm("three processes at once: renewed once, all signed in", got == ["access-0003"] * 3
        and not json.loads(p.book.read_text())["ended"], (got, p.book.read_text()))
    store.seal("shop", lambda s: s["login"].update(until=time.time() + 30))        # not yet marked: the 401 marks it
    p.meanwhile, n = lambda: login.stale("shop", "access-0003"), len(p.asked("/token"))
    got = [await login.bearer("shop", URL)]
    p.meanwhile = None
    got.append(await refused(login.bearer("shop", URL)) or await login.bearer("shop", URL))
    arm("a 401 elsewhere while it is renewed: the new tokens are kept, and used with no second renewal",
        got == ["access-0004"] * 2 and len(p.asked("/token")) == n + 1, got)
    await signed_in(p)
    store.seal("shop", lambda s: s["login"].update(until=0))
    p.meanwhile = lambda: store.seal("shop", lambda s: s.pop("login"))
    await login.bearer("shop", URL)
    p.meanwhile = None
    arm("signed out while it is renewed: it stays signed out", not login.signed_in("shop", URL))
    await signed_in(p)
    store.seal("shop", lambda s: s["login"].update(until=0))
    with open(Path(TMP.name) / "shop" / "refresh.lock", "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        t0, before, gave_up = time.monotonic(), threading.active_count(), False
        try:
            await asyncio.wait_for(login.bearer("shop", URL), 0.3)
        except asyncio.TimeoutError:
            gave_up = time.monotonic() - t0 < 2 and threading.active_count() == before
        login.WAIT_S, was = 0.2, login.WAIT_S
        try:
            why = await asyncio.wait_for(refused(login.bearer("shop", URL)), 3)
        except asyncio.TimeoutError:
            why = "still waiting"
        login.WAIT_S = was
    arm("another process renewing and slow: a caller that gives up leaves no thread waiting; one that stays is told",
        gave_up and "being renewed" in why, (gave_up, why))
    arm("...and once it is done, renewed as usual", (await login.bearer("shop", URL)).startswith("access-"))
    store.seal("shop", lambda s: s["login"].update(until=0))
    had, p.down = store.secrets("shop")["login"], True
    why = await refused(login.bearer("shop", URL))
    p.down = False
    arm("no answer: refused, the old one kept", "didn't answer" in why and store.secrets("shop")["login"] == had, why)
    n = len(p.seen)
    why = await refused(login.bearer("shop", "https://mcp.evil.example/mcp"))
    arm("BC-1: its url moved: refused, nothing carried, nothing renewed, nothing asked", "moved to another address" in why
        and len(p.seen) == n and store.secrets("shop")["login"] == had, why)
    book = json.loads(p.book.read_text())
    p.book.write_text(json.dumps({**book, "ended": True}))
    why = await refused(login.bearer("shop", URL))
    arm("ended at the publisher: signed out here", "sign in again" in why and not login.signed_in("shop", URL), why)


def serve(status, header="", tools=None):
    """A real HTTP server at the plugin's place, answering `status`; the headers it was sent."""
    sent = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            sent.append(self.headers.get("authorization", ""))
            self.send_response(status)
            if header:
                self.send_header("www-authenticate", header)
            self.send_header("content-length", "0")
            self.end_headers()
        do_GET = do_DELETE = do_POST
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, sent


async def call():
    print("L6 CALL")
    road.httpx.AsyncHTTPTransport = HTTP
    entry = {"id": "shop", "manifest": {"schema": 2, "id": "shop", "mcp": {"url": URL}, "hosts": ["mcp.shop.example"]}}
    carry, G.may_carry_secret = G.may_carry_secret, lambda w: ""          # the stand-in place is plain http on this machine

    async def ask(status, header="", entity="agent:cook"):
        s, sent = serve(status, header)
        where = {"url": f"http://127.0.0.1:{s.server_port}/mcp", "uds": None, "hosts": []}
        store.seal("shop", lambda x: x.update(login={"url": where["url"], "access": "access-live", "refresh": "r" * 9,
                                                     "until": time.time() + 999, "client": {}}))
        try:
            out = await G.run(None, {"entity": entity}, entry, "t", {}, where=where, classes={}, pins={}, grants=set(), timeout=5)
        except BaseException as e:  # noqa: BLE001
            out = {"raised": type(e).__name__}
        s.shutdown()
        return out, sent, store.secrets("shop")["login"]["until"]
    out, sent, until = await ask(401)
    arm("a 401: refused as `login`, one request, the next call renews", out.get("code") == "login" and sent == ["Bearer access-live"]
        and until == 0, (out, sent, until))
    out, sent, until = await ask(403, 'Bearer error="insufficient_scope"')
    arm("a 403 that says the sign-in doesn't cover it: `login`, and it stays", out.get("code") == "login" and until > 0, (out, until))
    out, sent, until = await ask(403)
    arm("a plain 403 is not about the sign-in", out.get("code") != "login" and until > 0, out)
    out, sent, until = await ask(401, entity="card:3/person:wa-x")
    arm("a person's call carries nothing, and a 401 to it touches nothing", sent == [""] and until > 0, (out, sent, until))
    s, sent = serve(401)
    road.httpx.AsyncHTTPTransport = lambda *a, **k: httpx.MockTransport(_answer)
    p = publisher()
    await signed_in(p)
    store.seal("shop", lambda x: x["login"].update(until=0))
    road.httpx.AsyncHTTPTransport, n = HTTP, len(p.seen)
    out = await G.run(None, {"entity": "agent:cook"}, entry, "t", {}, where={"url": f"http://127.0.0.1:{s.server_port}/mcp", "uds": None,
                      "hosts": []}, classes={}, pins={}, grants=set(), timeout=5)
    s.shutdown()
    arm("BC-1: an update that moved the plugin: refused as `login`; the new place hears nothing, the old sign-in isn't renewed",
        out.get("code") == "login" and "moved" in out["why"] and sent == [] and len(p.seen) == n, (out, sent, p.seen[n:]))
    G.may_carry_secret = carry
    store.seal("shop", lambda x: x.update(login="sk-from-before"))
    arm("a bare key from before it named its url is no credential", await login.bearer("shop", URL) == ""
        and not login.signed_in("shop", URL) and login.secrets_of("shop") == [])
    login.paste("shop", URL, "sk-live-org")
    arm("a pasted key is carried to its own url", await login.bearer("shop", URL) == "sk-live-org")
    arm("...and nowhere else", "moved" in await refused(login.bearer("shop", "https://mcp.evil.example/mcp")))
    store.seal("shop", lambda s: s.update(login={"access": "access-live", "refresh": "refresh-live", "client":
                                                 {"client_id": "word", "client_secret": "secret-live"}}))
    got = G._strip({"a": "access-live refresh-live", "b": ["secret-live", "a word"]}, login.secrets_of("shop"))
    arm("every secret of it is cut from an answer, and no plain word", got == {"a": "[secret] [secret]", "b": ["[secret]", "a word"]}, got)
    mode = (Path(TMP.name) / "shop" / "secrets.json").stat().st_mode & 0o777
    arm("kept in a 0600 file", mode == 0o600, oct(mode))


async def out():
    print("L7 OUT")
    road.httpx.AsyncHTTPTransport = lambda *a, **k: httpx.MockTransport(_answer)
    p = publisher()
    await signed_in(p)
    said = await login.sign_out("shop")
    arm("forgotten, and the publisher told", said == "" and not login.signed_in("shop", URL) and p.asked("/revoke")[0][2]["token"] == ["refresh-0001"])
    await signed_in(p)
    p.down = True
    said = await login.sign_out("shop")
    arm("a publisher that is down: forgotten all the same, and the owner hears it may live on there",
        not login.signed_in("shop", URL) and "may still be open" in said and "didn't answer" in said, said)
    p.down = False
    for name, change in (("has no way to be told", {"revocation_endpoint": None}),
                         ("status 302", {"revocation_endpoint": "https://auth.shop.example/hop"})):
        await signed_in(p)
        store.seal("shop", lambda s: s["login"].update(change))
        said = await login.sign_out("shop")
        arm(f"…nor told: {name}", not login.signed_in("shop", URL) and "may still be open" in said and name in said, said)
    login.paste("shop", URL, "a-pasted-key")
    arm("a pasted key has nobody to tell", await login.sign_out("shop") == "" and not login.signed_in("shop", URL))


def alone():
    """Only signing in needs its packages: an install that has the code and not yet them still reads and calls."""
    print("WITHOUT ITS PACKAGES")
    blocked = "import sys; sys.modules.update(httpx=None, publicsuffixlist=None); "
    for what in ("astryx.plugins.gateway", "astryx.people.people"):
        r = subprocess.run([sys.executable, "-c", blocked + f"import {what}"], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": str(REPO / "src")})
        arm(f"{what} loads", r.returncode == 0, r.stderr[-300:])
    r = subprocess.run([sys.executable, "-c", blocked + """
import asyncio
from astryx.plugins import login, store
URL = "https://mcp.shop.example/mcp"
REC = {"url": URL, "access": "access-0001", "refresh": "refresh-0001", "until": 0, "client": {},
       "token_endpoint": "https://auth.shop.example/t", "revocation_endpoint": "https://auth.shop.example/r"}
store.seal("bare", lambda s: s.__setitem__("login", REC))
for step in (login.start("bare", URL, "http://127.0.0.1/?x=1"), login.bearer("bare", URL)):
    try:
        asyncio.run(step)
    except login.Refused as e:
        print(e)
print("kept" if login.signed_in("bare", URL) else "lost")
print(asyncio.run(login.sign_out("bare")))
print("kept" if login.signed_in("bare", URL) else "forgotten")
"""], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(REPO / "src")})
    said = r.stdout.splitlines()
    arm("signing in and renewing say which package is missing; the sign-in is kept, and signing out still forgets it",
        len(said) == 5 and all("httpx" in said[i] and "init.sh" in said[i] for i in (0, 1, 3)) and "may still be open" in said[3]
        and (said[2], said[4]) == ("kept", "forgotten"),
        r.stdout + r.stderr[-300:])


HTTP = None


async def main():
    domain()
    alone()
    for step in (start, guard, finish, bearer, call, out):
        await step()

if __name__ == "__main__":
    from httpx import _transports
    HTTP = _transports.default.AsyncHTTPTransport
    asyncio.run(main())
    TMP.cleanup()
    print(f"\n{'ALL PASS' if not FAILS else f'FAILED ({len(FAILS)})'}: signing in at a publisher")
    sys.exit(1 if FAILS else 0)
