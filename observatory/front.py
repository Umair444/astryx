"""astryx · the cog's observatory FRONT (plan-11324 S3c 3/n, seed #60433 design B).

In a cog of several orgs the observatory is two things: each org runs today's observatory unchanged as its own
backend (astryx-observatory-org@<org>, on 127.0.0.1 at its registry port), and this front is the cog's one place on
:8090. It holds NO org's database, key or OBS_KEY: it reads the registry (names, homes, ports) and each HOME's
ASTRYX_ORG (a federation name, public by nature), and relays bytes.

  GET  /api/cog              the cog: {"cog": true, "home": null, "orgs": [{org, name, base}]}, sorted by org
  GET  /api/cog/stream       one SSE stream: every backend's /api/events, each event wrapped
                             {"org", "name", "event"}; a backend down is {"type": "cog_backend", "up": false}
  ANY  /o/<org>/<path>       a byte pipe to that org's backend at /<path>: method, query, body and the caller's
                             allowed headers (src/astryx/security/relay.py; x-obs-key passes, and each backend checks
                             its OWN key), plus the signed identity of a signed-in viewer. A name the registry doesn't
                             hold is a 404, and the path is never re-resolved across orgs
  POST /auth/login           {email, password} → 200 + the session cookie | 401 (one body) | 429 | 403 foreign Origin
  POST /auth/logout          the session revoked (a server row), the cookie cleared
  GET  /auth/me              {user, orgs: [{org, name, role}]}, each role as its org answers | 401 (plan-11859 U1+U2)
  /auth/admin/*, /auth/link, /auth/accept   the admin panel's account half: users, one-time invite and reset links,
                             sign out everywhere (the block "the admin panel's ACCOUNT half" below)
  GET  /auth/signup, POST /auth/signup   PUBLIC SIGN-UP (cog-rebuild Phase 3): an account plus a PENDING org request,
                             never an org. A 404 unless the cog .env's ASTRYX_COG_SIGNUP is on (default off: the GATE)
  /auth/cog/requests[/<id>/approve|reject]   the cog admin decides those requests (the block "PUBLIC SIGN-UP" below)
  ANY  /api/<path>           the root API, for the org the VIEWER chose: the `x-astryx-org` header, else the
                             `astryx_org` cookie (the app sets it when the owner picks a room; the front never
                             does). None named: the DEFAULT org (cog front parity, owner 11-13): the cog's only org,
                             else the registry's `door`; with neither, 409 pointing at /api/cog (ruling 3(b): a
                             cog of several has no primary unless its registry names a door). One named that is not
                             in this cog: 409
  ANY  /canvas[/<path>]      308 to /o/<default>/canvas/<path>: canvas's session lives at that path (its cookie's
                             Path), so a bare-path relay would set a cookie the browser never sends back
  ANY  /ear/<path>, /brain/<path>   relayed to the default org, as every root path today's one-org :8090 served
  WS   /o/<org>/<path>, /api/<path>  a websocket pipe to that org's backend (hands' noVNC), the same default rule
  /                          the web app (observatory/web/dist), as the one-org observatory serves it

The front adds ONE fact: who the viewer is (plan-11859 U1+U2). It is the authority for that, so it signs it, per
request and per org, and never says what the viewer may do: each backend decides that from its own members table.
Its one cookie is the session's (httpOnly, SameSite=Strict, Secure on an https origin); no backend can set it or
read it (relay.py, both directions). It has no PUBLIC_PATHS of its own to widen (every /o/ request is judged by the
backend's).

STATED LIMITS: a websocket carries no signed identity (the backend's VNC gate is the owner key in its query, as before).
Run: uvicorn front:app --host 0.0.0.0 --port 8090   (from observatory/), registry: ASTRYX_COG_REGISTRY or the default.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import http.cookiejar
import json
import os
import re
import secrets
import sys
import time
from collections import defaultdict, deque
from http import HTTPMethod
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent                 # observatory/
REPO = ROOT.parent
DIST = ROOT / "web" / "dist"
sys.path.insert(0, str(REPO / "src"))
from astryx import cog_life, cog_provision, cogauth, cogsettings, config, mail, orgs  # noqa: E402
from astryx.security import identity, relay  # noqa: E402   the ONE relay header policy (plan-11859 D3)

BACKEND = "astryx-observatory-org"     # the per-org backend's stem (data/org_units.json): its port is the registry's
CLIENT = "x-astryx-front-client"
RETRY = 5.0
# Behind the front every backend's peer is 127.0.0.1, so a per-visitor cap (VEGA's) would be ONE bucket for the cog
# (a2 #60582 A-1). The front names the client it saw in this header, OVERWRITING any the caller sent; a backend reads
# it only in a cog and only from 127.0.0.1 (main.py _client)


def rooms(env=None) -> list[dict]:
    """Every org of the cog: registry name, federation name, base, and its backend's loopback port (never served)."""
    out = []
    for org, e in sorted((orgs.load(env) or {}).items()):
        name = config.read_env(e["home"] / ".env").get("ASTRYX_ORG") or org
        out.append({"org": org, "name": name, "base": f"/o/{org}/", "port": e["ports"].get(BACKEND)})
    return out


def _cog() -> dict[str, dict]:
    return {r["org"]: r for r in rooms()}


app = FastAPI(title="astryx cog observatory")


# A PAGE, NOT JSON, for an address nobody serves: a person who mistypes a link gets a way home. API callers (/api, /auth,
# /o/…, anything not asking for HTML) still get FastAPI's JSON 404.
from starlette.exceptions import HTTPException as _HTTPError  # noqa: E402

_NOT_FOUND = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Not found · astryx</title><style>
:root{color-scheme:light dark;--bg:#eff1f5;--ink:#4c4f69;--dim:#6c6f85;--acc:#8839ef}
@media (prefers-color-scheme:dark){:root{--bg:#1e1e2e;--ink:#cdd6f4;--dim:#a6adc8;--acc:#cba6f7}}
body{margin:0;min-height:100dvh;display:grid;place-items:center;background:var(--bg);color:var(--ink);
font:15px/1.6 Inter,system-ui,sans-serif;text-align:center;padding:16px}
h1{font:400 44px/1.1 Georgia,serif;margin:0 0 12px}p{color:var(--dim);margin:0 0 28px}
a{display:inline-block;background:var(--acc);color:#fff;text-decoration:none;padding:12px 28px;border-radius:12px;font-weight:600}
</style></head><body><main><h1>Nothing here</h1><p>That address doesn't lead anywhere. It may have moved.</p>
<a href="/">Go to astryx</a></main></body></html>"""


@app.exception_handler(_HTTPError)
async def _not_found_page(request: Request, exc: _HTTPError):
    from fastapi.exception_handlers import http_exception_handler
    path = request.url.path
    if (exc.status_code == 404 and request.method == "GET" and "text/html" in request.headers.get("accept", "")
            and not path.startswith(("/api/", "/auth/", "/o/", "/canvas/", "/ear/", "/brain/"))):
        return Response(_NOT_FOUND, status_code=404, media_type="text/html")
    return await http_exception_handler(request, exc)


@app.middleware("http")
async def _fresh_settings(request: Request, call_next):
    """The cog's settings, current (at most TTL seconds old) before any route reads them: sign-in, the cog listing, and
    the default org every root request is routed by (none in playground mode)."""
    a = auth()
    if a is not None:
        await a.conf()
    return await call_next(request)
_http: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        # a jar that STORES NOTHING: one client serves every viewer, so it must never replay one's cookie to another
        _http = httpx.AsyncClient(timeout=httpx.Timeout(30, read=None),
                                  cookies=http.cookiejar.CookieJar(
                                      policy=http.cookiejar.DefaultCookiePolicy(allowed_domains=[])))
    return _http


# ---------------------------------------------------------------- sign-in (plan-11859 U1+U2, D1 D2 D7)
# The front is the authority for WHO you are: it checks the password, keeps the session (a server row in the COG's
# store, src/astryx/cogauth.py), and on every relayed request mints a 60 s Ed25519 token naming the account and the
# org it routed to (src/astryx/security/identity.py). It never decides what you may do: each org's backend reads
# its own `members` row for that (a2 I1). With no `cog` block in the registry there is no sign-in: /auth/* is a
# 404, which the app reads as "unavailable" (observatory/web/src/auth.ts), and the owner key works as before.
SESSION = "astryx_session"
FAILED = b'{"error":"sign-in failed"}'        # ONE body for every failed sign-in, whatever failed (F8, I9)
WINDOW, PER_CLIENT, PER_ACCOUNT = 300.0, 20, 5    # failed sign-ins in WINDOW s before a 429, by client AND account
_fails: dict[str, deque] = defaultdict(deque)
# THE COST OF A SIGN-IN, bounded (plan-11859 U1U2-F, seed #62578, a2's global form). One argon2id check is ~0.5 s of a
# core and 64 MiB. So at most CHECKS run at once, on an executor of their own (never asyncio's default pool, which
# every other to_thread shares), and at most INFLIGHT sign-ins wait for one: past that, a 503 at once, before any hash
CHECKS, INFLIGHT = 2, 8
_checks = concurrent.futures.ThreadPoolExecutor(max_workers=CHECKS, thread_name_prefix="astryx-pwcheck")
_inflight = 0


async def _check(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_checks, fn, *args)


class _Auth:
    """The cog's sign-in state, read once: its id, signing key, configured public origins and store connection."""
    def __init__(self, c: dict):
        env = config.read_env(c["home"] / ".env")
        self.cog_id, self.home = c["id"], c["home"]
        self.key = identity.load_signer(c["home"])
        # the ORIGINS the cog is signed in on, CONFIGURED (a4 X1): never read from a forwarded header
        self.origins = {o.strip().rstrip("/") for o in env.get("ASTRYX_COG_ORIGINS", "").split(",") if o.strip()}
        # THE COG'S SETTINGS (src/astryx/cogsettings.py): the super admin's, from the app, over this .env. PUBLIC
        # SIGN-UP (cog-rebuild Phase 3) stays OFF unless one of them turns it on; its caps, the mailbox, the sign-in
        # methods and the allowlist are read through them too, at most TTL seconds stale (no restart)
        self.settings = cogsettings.Settings(env, cogsettings.seal_key(self.key))
        try:     # the cog store's DSN, through the ONE resolver (file only; it refuses an org's database)
            self.dsn = config.dsn(c["home"] / ".env", env_first=False)
        except (LookupError, config.ForeignDSN) as e:
            self.dsn = ""          # no store: every sign-in is a 503, and the owner key still works
            # ...and the journal says why, at the first sign-in (a2 #62616: at turn-on a store named like its role
            # read as a bare 503, its reason nowhere)
            print(f"front: the cog's sign-in store is unusable: {e}", file=sys.stderr)
        self.conn = None
        self.lock = asyncio.Lock()
        cogauth.dummy()          # made NOW, so the first unknown email doesn't pay for making it (its latency, F8)

    # the settings, read through (the old attribute names: every caller below keeps them)
    @property
    def signup(self) -> bool:
        return self.settings.get("ASTRYX_COG_SIGNUP")

    @property
    def signup_per_client(self) -> int:
        return self.settings.get("ASTRYX_COG_SIGNUP_PER_IP")

    @property
    def signup_daily(self) -> int:
        return self.settings.get("ASTRYX_COG_SIGNUP_DAILY")

    @property
    def mail(self) -> dict | None:
        """The cog's MAILBOX (src/astryx/mail.py): with one, a NEW account first proves its email by a mailed code."""
        return self.settings.mail()

    @property
    def life(self) -> "cog_life.Life":
        """Playground mode's companies (src/astryx/cog_life.py), on this store and arun's database."""
        if getattr(self, "_life", None) is None:
            self._life = cog_life.Life(self.db, self.settings, self.settings.env.get("ASTRYX_ARUN_DSN", ""))
        return self._life

    def playground(self) -> bool:
        return bool(self.dsn) and self.settings.get("ASTRYX_PLAYGROUND")

    async def conf(self) -> "cogsettings.Settings":
        """The settings, reloaded from the store when stale. A store without the tables (not yet migrated) or
        unreachable keeps the last copy, else the .env alone."""
        if self.dsn:
            try:
                await self.db(self.settings.refresh)
            except Exception as e:  # noqa: BLE001 — the reason to the journal; the .env still answers
                self.settings.loaded = time.monotonic()
                print(f"front: the cog's settings could not be read: {type(e).__name__}", file=sys.stderr)
        return self.settings

    async def db(self, fn, *args):
        """fn(conn, *args) on the store's one connection, reconnecting once if it dropped."""
        import psycopg
        async with self.lock:
            for attempt in (0, 1):
                try:
                    if self.conn is None or self.conn.closed:
                        self.conn = await psycopg.AsyncConnection.connect(self.dsn, autocommit=True)
                    return await fn(self.conn, *args)
                except psycopg.OperationalError:
                    self.conn = None
                    if attempt:
                        raise


SIGNUP_WINDOW = 3600.0     # the caps themselves are settings (src/astryx/cogsettings.py)


_auth_state: list = []


def auth() -> _Auth | None:
    """The sign-in state, read once. A cog block whose key can't be read means NO sign-in (named on stderr), never a
    front that fails every request: the owner key and every public face keep working."""
    if not _auth_state:
        c = orgs.cog()
        try:
            _auth_state.append(_Auth(c) if c else None)
        except (OSError, ValueError) as e:
            print(f"front: the cog's sign-in is OFF: its key in {c['home']} is unreadable ({type(e).__name__})",
                  file=sys.stderr)
            _auth_state.append(None)
    return _auth_state[0]


def _origin(request: Request, a: _Auth) -> str | None:
    """The request's Origin when it is one the cog is configured on, else None (absent counts as foreign)."""
    o = (request.headers.get("origin") or "").rstrip("/")
    return o if o and o in a.origins else None


def _limited(*keys: str) -> bool:
    now = time.monotonic()
    for k in list(_fails):                       # every key, so the table holds only the last WINDOW's failures
        q = _fails[k]
        while q and now - q[0] > WINDOW:
            q.popleft()
        if not q:
            del _fails[k]
    return len(_fails.get(keys[0], ())) >= PER_CLIENT or len(_fails.get(keys[1], ())) >= PER_ACCOUNT


def _nope(status: int = 401, body: bytes = FAILED) -> Response:
    return Response(body, status_code=status, media_type="application/json", headers={"cache-control": "no-store"})


CODE_SENT = {"code": "sent", "minutes": cogauth.CODE_MINUTES}
# codes MAILED, capped per client and per invite link in an hour's window (medic 12207: one live invite and a new email
# each time was an unmetered mail cannon; the 60 s resend is per address). A refused send is a 429 and mails nothing
CODE_SENDS = {"c:": 5, "l:": 3}
_sends: dict[str, deque] = defaultdict(deque)


def _send_capped(keys: tuple[str, ...]) -> bool:
    now = time.monotonic()
    for k in list(_sends):                       # every key, so a client or link seen once doesn't stay forever
        q = _sends[k]
        while q and now - q[0] > SIGNUP_WINDOW:
            q.popleft()
        if not q:
            del _sends[k]
    return any(len(_sends.get(k, ())) >= CODE_SENDS[k[:2]] for k in keys)


async def _prove_email(a: _Auth, email: str, code, ck: str, link: str = "") -> Response | None:
    """A NEW account's email, proven (owner 11-15: "so people don't sign themselves up with wrong emails"). None: go on
    (the cog has no mailbox, or the code is right). Else the reply: 202 when a code was just mailed (or one mailed
    under a minute ago still stands), 400 {field: code} for a wrong or spent one (it counts as a failed sign-in), 429
    past the mail caps (CODE_SENDS: per client, and per invite `link`), 503 when the mail didn't go."""
    if a.mail is None:
        return None
    if isinstance(code, str) and code.strip():
        if await a.db(cogauth.code_check, email, code):
            return None
        now = time.monotonic()
        _fails[ck].append(now)
        _fails["a:" + email].append(now)
        return _json({"error": "that code is wrong or has expired", "field": "code"}, 400)
    keys = (ck, "l:" + link) if link else (ck,)
    if _send_capped(keys):
        return _nope(429, b'{"error":"too many codes sent from here; try again later"}')
    fresh = await a.db(cogauth.code_issue, email)
    if fresh:
        for k in keys:
            _sends[k].append(time.monotonic())
        try:
            await asyncio.to_thread(lambda: mail.send(
                a.mail, email, f"{fresh} is your astryx code",
                f"Your astryx code is {fresh}. It expires in {cogauth.CODE_MINUTES} minutes.\n\n"
                "If you didn't ask for it, ignore this mail: nothing happens without the code.\n", one=True))
        except Exception as e:  # noqa: BLE001 — the reason goes to the journal, never to the caller
            await a.db(cogauth.code_drop, email)
            print(f"front: an email code could not be sent: {type(e).__name__}: {e}", file=sys.stderr)
            return _nope(503, b'{"error":"the code could not be sent; try again in a moment"}')
    return _json(CODE_SENT, 202)


async def viewer(request: Request, a: _Auth | None) -> str | None:
    """viewer_id's sub alone (uid@cog id), or None."""
    v = await viewer_id(request, a)
    return v[0] if v else None


def _mint(a: "_Auth", v: tuple[str, str, str], org: str) -> str:
    """The signed identity for `org`: the account's sub, its own label (cog-who: the email's local part, so the org
    can say WHICH human asked) and its proven email, which the org links as that person's email channel (owner 11-18:
    "users are signing in to org with their emails - so it should be linked")."""
    return identity.mint(a.key, v[0], org, name=v[1], email=v[2] if a.mail else None)   # a cog with no mailbox
    # proves no address (sign-up took what was typed), so it vouches for none: its people link email by a code (13734)


async def viewer_id(request: Request, a: _Auth | None) -> tuple[str, str, str] | None:
    """(sub, label, email) of the signed-in account behind this request, or None. sub is identity's (uid@cog id), the
    label its email's local part. The browser must say the
    request started on this origin (Sec-Fetch-Site), and a state-changing method must also come FROM a configured
    origin (D7's Origin check, on top of SameSite=Strict)."""
    tok = request.cookies.get(SESSION)
    if a is None or not tok:
        return None
    # SameSite=Strict is a SITE rule: a page on a sibling host of the same registrable domain (the tunnel serves
    # VEGA's observer beside the front) still sends the cookie, and some owner GETs WRITE (/api/memory/late claims
    # replies). So the browser's own word on who started the request decides: only this origin, or the viewer
    # typing/bookmarking it ("none"). Same-site, cross-site or no header at all mints nothing (a2 #62390 R-1)
    if request.headers.get("sec-fetch-site") not in ("same-origin", "none"):
        return None
    if request.method not in ("GET", "HEAD", "OPTIONS") and _origin(request, a) is None:
        return None
    try:
        s = await a.db(cogauth.session_of, tok)
    except Exception:  # noqa: BLE001 — a store that can't answer signs nobody in (fail closed), the key still works
        return None
    return (cogauth.sub(s[0], a.cog_id), str(s[1]).partition("@")[0], str(s[1])) if s else None


@app.post("/auth/login")
async def login(request: Request):
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    if not a.settings.get("ASTRYX_SIGNIN_PASSWORD"):
        return _nope(404, b'{"error":"password sign-in is off"}')
    o = _origin(request, a)
    if o is None:
        return _nope(403, b'{"error":"sign in from this cog\'s own page"}')
    try:
        j = await request.json()
        email, pw = j["email"], j["password"]
        assert isinstance(email, str) and isinstance(pw, str)
    except Exception:  # noqa: BLE001 — any malformed body is the same refusal
        return _nope(400, b'{"error":"send {email, password}"}')
    global _inflight
    ck, ak = "c:" + (request.client.host if request.client else "?"), "a:" + cogauth.norm_email(email)
    if _limited(ck, ak):
        return _nope(429, b'{"error":"too many tries"}')
    if _inflight >= INFLIGHT:            # the host is busy checking passwords: say so now, never queue a hash
        return _nope(503, b'{"error":"sign-in is busy, try again in a moment"}')
    # the attempt counts from its START: a concurrent burst on one client or account stops at its limit, never
    # after every request of it has passed the check above; a success takes its own count back
    now = time.monotonic()
    _fails[ck].append(now)
    _fails[ak].append(now)
    _inflight += 1
    try:
        got = await cogauth.sign_in(a.db, email, pw, check=_check)
    except Exception:  # noqa: BLE001 — the store is down: no session, and no word on the account
        return _nope(503, b'{"error":"sign-in is unavailable"}')
    finally:
        _inflight -= 1
    if got is None:
        return _nope()
    for k in (ck, ak):
        try:
            _fails[k].remove(now)
        except (KeyError, ValueError):
            pass
    return _signed_in(got[1], o)


def _signed_in(token: str, origin: str, body: bytes = b'{"ok":true}') -> Response:
    """The reply that carries a new session: its one cookie (httpOnly, SameSite=Strict, Secure on an https origin)."""
    r = Response(body, media_type="application/json", headers={"cache-control": "no-store"})
    r.set_cookie(SESSION, token, max_age=cogauth.SESSION_DAYS * 86400, path="/", httponly=True,
                 samesite="strict", secure=origin.startswith("https://"))
    return r


@app.post("/auth/logout")
async def logout(request: Request):
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    if _origin(request, a) is None:
        return _nope(403, b'{"error":"sign out from this cog\'s own page"}')
    tok = request.cookies.get(SESSION)
    if tok:
        try:
            await a.db(cogauth.sign_out, tok)
        except Exception:  # noqa: BLE001
            return _nope(503, b'{"error":"sign-out is unavailable"}')
    r = Response(b'{"ok":true}', media_type="application/json", headers={"cache-control": "no-store"})
    r.delete_cookie(SESSION, path="/", httponly=True, samesite="strict")
    return r


# ---------------------------------------------------------------- more ways in: Google and an email code
# The super admin turns each method on in the cog's settings (cogsettings: ASTRYX_SIGNIN_PASSWORD | _CODE | _GOOGLE).
# Either one signs in an account that exists; it makes a NEW account only while sign-up is on (ASTRYX_COG_SIGNUP) and
# the address may join (the allowlist), and the new account's password is a random one nobody knows (users.pw is a
# PHC string, never NULL): it signs in by Google or a code, or sets one through a reset link.
OAUTH = "astryx_oauth"
GOOGLE_BACK = "/auth/google"       # Google's way back: the start's own path (google_start)
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
# the token and userinfo endpoints; ASTRYX_GOOGLE_API names a stand-in for both (tests/test_signin_ways.py), else Google's
_GAPI = os.environ.get("ASTRYX_GOOGLE_API", "").rstrip("/")
GOOGLE_TOKEN = f"{_GAPI}/token" if _GAPI else "https://oauth2.googleapis.com/token"
GOOGLE_USER = f"{_GAPI}/userinfo" if _GAPI else "https://openidconnect.googleapis.com/v1/userinfo"
CODE_REPEAT = 60.0               # a right code sent twice (a double submit) still signs in, this long after its first
_spent: dict[str, tuple[bytes, float]] = {}


def methods(a: _Auth | None) -> dict:
    """Which ways in the sign-in screen shows."""
    if a is None or not a.dsn:
        return {"password": False, "code": False, "google": False}
    st = a.settings
    return {"password": st.get("ASTRYX_SIGNIN_PASSWORD"),
            "code": bool(st.get("ASTRYX_SIGNIN_CODE") and st.mail()),
            "google": bool(st.get("ASTRYX_SIGNIN_GOOGLE") and st.get("GOOGLE_CLIENT_ID") and st.get("GOOGLE_CLIENT_SECRET"))}


def _public_origin(request: Request, a: _Auth) -> str | None:
    """The configured origin this request arrived on (its Host), never one built from a forwarded header."""
    host = (request.headers.get("host") or "").lower()
    for o in sorted(a.origins):
        if o.partition("://")[2].lower() == host:
            return o
    return None


async def _accounts_today(conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM users WHERE created > now() - interval '1 day'")
    return (await cur.fetchone())[0]


async def _make_account(conn, email: str, phc: str) -> int | None:
    cur = await conn.execute("INSERT INTO users (email, pw) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING RETURNING id",
                             (email, phc))
    row = await cur.fetchone()
    return row[0] if row else None


async def _account_any(conn, email: str):
    """(id, disabled) of the account, disabled or not, or None."""
    cur = await conn.execute("SELECT id, disabled IS NOT NULL FROM users WHERE email = %s", (email,))
    return await cur.fetchone()


async def joined(a: _Auth, uid: int, email: str, name: str | None = None) -> None:
    """A NEW account was just made: what the cog does for it. Playground mode: its own company, at once."""
    if a.playground():
        await a.life.create(uid, email, name)


async def _enter(a: _Auth, email: str, name: str | None = None) -> tuple[int, str] | str:
    """(uid, a new session token) for this PROVEN email, making the account when it may; else the refusal's word:
    'disabled', 'closed' (no sign-ups), 'not_allowed' (the allowlist), 'full' (today's cap)."""
    acct = await a.db(_account_any, email)
    new = False
    if acct and acct[1]:
        return "disabled"
    if acct is None:
        if not a.signup:
            return "closed"
        if not a.settings.may_join(email):
            return "not_allowed"
        if await a.db(_accounts_today) >= a.signup_daily:
            return "full"
        uid = await a.db(_make_account, email, await _check(cogauth.hash_password, secrets.token_urlsafe(24)))
        if uid is None:                  # made by a racing request a moment ago
            acct = await a.db(_account_any, email)
            if not acct or acct[1]:
                return "disabled"
            uid = acct[0]
        else:
            new = True
    else:
        uid = acct[0]
    tok = secrets.token_urlsafe(32)
    await a.db(cogauth._open_session, uid, cogauth.digest(tok))
    if new:
        try:
            await joined(a, uid, email, name)
        except Exception as e:  # noqa: BLE001 — the account stands; the journal says what didn't
            print(f"front: after a new account: {type(e).__name__}: {e}", file=sys.stderr)
    return uid, tok


def _landing(path: str, token: str | None = None, origin: str = "", clear_state: bool = False) -> Response:
    """A page that moves the browser on by itself (so the next load is a same-origin navigation, which sends the
    SameSite=Strict session cookie), carrying the new session when there is one."""
    body = (f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={path}">'
            f'<script>location.replace({json.dumps(path)})</script>').encode()
    r = Response(body, media_type="text/html", headers={"cache-control": "no-store", "referrer-policy": "no-referrer"})
    if token:
        r.set_cookie(SESSION, token, max_age=cogauth.SESSION_DAYS * 86400, path="/", httponly=True,
                     samesite="strict", secure=origin.startswith("https://"))
    if clear_state:
        r.delete_cookie(OAUTH, path="/auth/google")
    return r


@app.get("/auth/methods")
async def signin_methods():
    """The ways in, whether new accounts are open, and (playground mode) the free allowance the homepage states."""
    a = auth()
    play = bool(a and a.playground())
    return {**methods(a), "signup": bool(a and a.signup and a.dsn), "playground": play,
            **({"token_cap": a.settings.get("ASTRYX_PLAYGROUND_TOKEN_CAP")} if play else {})}


@app.get("/auth/google")
async def google_start(request: Request, code: str = "", state: str = "", error: str = ""):
    """The start, and Google's way back (code/state, or error): one path, so the redirect URI is {origin}/auth/google."""
    if code or state or error:
        return await google_back(request, code, state)
    a = auth()
    if not methods(a)["google"]:
        return _nope(404, b'{"error":"Google sign-in is off"}')
    o = _public_origin(request, a)
    if o is None:
        return _nope(403, b'{"error":"sign in from this cog\'s own page"}')
    state = secrets.token_urlsafe(24)
    from urllib.parse import urlencode
    q = urlencode({"client_id": a.settings.get("GOOGLE_CLIENT_ID"), "redirect_uri": f"{o}{GOOGLE_BACK}",
                   "response_type": "code", "scope": "openid email profile", "state": state, "prompt": "select_account"})
    r = Response(status_code=302, headers={"location": f"{GOOGLE_AUTH}?{q}", "cache-control": "no-store"})
    # Lax, not Strict: Google's redirect back is a cross-site navigation, and the state must ride on it
    r.set_cookie(OAUTH, state, max_age=600, path="/auth/google", httponly=True, samesite="lax",
                 secure=o.startswith("https://"))
    return r


async def google_back(request: Request, code: str = "", state: str = ""):
    a = auth()
    if not methods(a)["google"]:
        return _landing("/?signin=google_off")
    o = _public_origin(request, a)
    want = request.cookies.get(OAUTH) or ""
    if o is None or not (code and state and want and secrets.compare_digest(want, state)):
        return _landing("/?signin=google_failed", clear_state=True)
    ck = "c:" + (request.client.host if request.client else "?")
    if _limited(ck, "g:" + ck):
        return _landing("/?signin=too_many", clear_state=True)
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            t = await c.post(GOOGLE_TOKEN, data={
                "code": code, "client_id": a.settings.get("GOOGLE_CLIENT_ID"),
                "client_secret": a.settings.get("GOOGLE_CLIENT_SECRET"),
                "redirect_uri": f"{o}{GOOGLE_BACK}", "grant_type": "authorization_code"})
            t.raise_for_status()
            u = await c.get(GOOGLE_USER, headers={"authorization": f"Bearer {t.json()['access_token']}"})
            u.raise_for_status()
            info = u.json()
    except Exception as e:  # noqa: BLE001 — the reason to the journal, never to the page
        _fails[ck].append(time.monotonic())
        print(f"front: Google sign-in failed: {type(e).__name__}", file=sys.stderr)
        return _landing("/?signin=google_failed", clear_state=True)
    email = info.get("email")
    if not (info.get("email_verified") is True and cogauth.one_address(email)):
        return _landing("/?signin=unverified", clear_state=True)
    try:
        got = await _enter(a, cogauth.norm_email(email), info.get("name"))
    except Exception:  # noqa: BLE001
        return _landing("/?signin=unavailable", clear_state=True)
    if isinstance(got, str):
        return _landing(f"/?signin={got}", clear_state=True)
    return _landing("/", got[1], o, clear_state=True)


@app.post("/auth/code/send")
async def code_send(request: Request):
    """{email} → 202 {code: sent} whether or not that address may sign in here (the reply says nothing about the
    account); a code is mailed only when it may."""
    a = auth()
    if not methods(a)["code"]:
        return _nope(404, b'{"error":"email codes are off"}')
    if _origin(request, a) is None:
        return _nope(403, b'{"error":"sign in from this cog\'s own page"}')
    j = await _body(request) or {}
    email = j.get("email")
    if not cogauth.one_address(email):
        return _json({"error": "enter your email", "field": "email"}, 400)
    email = cogauth.norm_email(email)
    ck = "c:" + (request.client.host if request.client else "?")
    if _limited(ck, "a:" + email):
        return _nope(429, b'{"error":"too many tries"}')
    try:
        acct = await a.db(_account_any, email)
        may = (acct is not None and not acct[1]) or (acct is None and a.signup and a.settings.may_join(email))
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"sign-in is unavailable"}')
    if not may:
        return _json(CODE_SENT, 202)
    return await _prove_email(a, email, None, ck) or _json(CODE_SENT, 202)


@app.post("/auth/code")
async def code_signin(request: Request):
    """{email, code} → 200 + the session cookie | 400 {field: code} | 403 {error: <reason>} | 429."""
    a = auth()
    if not methods(a)["code"]:
        return _nope(404, b'{"error":"email codes are off"}')
    o = _origin(request, a)
    if o is None:
        return _nope(403, b'{"error":"sign in from this cog\'s own page"}')
    j = await _body(request) or {}
    email, code = j.get("email"), j.get("code")
    if not (cogauth.one_address(email) and isinstance(code, str) and code.strip()):
        return _json({"error": "enter the code from your email", "field": "code"}, 400)
    email, code = cogauth.norm_email(email), "".join(code.split())
    ck = "c:" + (request.client.host if request.client else "?")
    if _limited(ck, "a:" + email):
        return _nope(429, b'{"error":"too many tries"}')
    dig, now = cogauth._code_digest(email, code), time.monotonic()
    for k in [k for k, (_, t) in _spent.items() if now - t > CODE_REPEAT]:
        del _spent[k]
    try:
        ok = await a.db(cogauth.code_check, email, code)
        if not ok:            # the same right code again (a double submit): it was spent a moment ago
            prev = _spent.get(email)
            ok = bool(prev and secrets.compare_digest(prev[0], dig))
        if not ok:
            _fails[ck].append(now)
            _fails["a:" + email].append(now)
            return _json({"error": "that code is wrong or has expired", "field": "code"}, 400)
        _spent[email] = (dig, now)
        got = await _enter(a, email)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"sign-in is unavailable"}')
    if isinstance(got, str):
        return _json({"error": got}, 403)
    return _signed_in(got[1], o)


@app.get("/auth/me")
async def me(request: Request):
    """{user, orgs: [{org, name, role}]}: the account, and each org of the cog where it holds a role, as THAT org's
    backend answers (its own members row, asked with a token for it): the front holds no role (a2 I1)."""
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    tok = request.cookies.get(SESSION)
    try:
        s = await a.db(cogauth.session_of, tok) if tok else None
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"sign-in is unavailable"}')
    if not s:
        return _nope(401, b'{"error":"signed out"}')
    who = cogauth.sub(s[0], a.cog_id)

    async def role(r: dict):
        got = await _role_in(a, who, r)
        return {"org": r["org"], "name": r["name"], "role": got} if got else None
    mine = [x for x in await asyncio.gather(*(role(r) for r in rooms())) if x]
    # the account's own org requests (sign-up: "your org is waiting for approval") and whether it is a cog admin. A
    # store without Phase 3's tables (cog_schema.sql not re-applied yet) answers none and no: never a 503 for sign-in
    try:
        reqs = await a.db(_requests_of, s[0])
        admin = await a.db(cogauth.is_cog_admin, s[0])
    except Exception:  # noqa: BLE001
        reqs, admin = [], False
    return JSONResponse({"user": s[1], "orgs": mine, "requests": reqs, "cog_admin": admin},
                        headers={"cache-control": "no-store"})


async def _key_owns(key: str, r: dict) -> bool:
    """Whether org r's backend calls the holder of this owner key its owner (its own OBS_KEY, checked there)."""
    if r["port"] is None:
        return False
    try:
        resp = await client().get(f"http://127.0.0.1:{r['port']}/api/whoami", timeout=3, headers={"x-obs-key": key})
        return resp.status_code == 200 and resp.json().get("owner") is True
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


async def _role_in(a: "_Auth", who: str, r: dict) -> str | None:
    """The role `who` holds in org r, as THAT org's backend answers (its members table, asked with a token for it)."""
    if r["port"] is None:
        return None
    try:
        resp = await client().get(f"http://127.0.0.1:{r['port']}/api/auth/role", timeout=3,
                                  headers={identity.HEADER: identity.mint(a.key, who, r["org"])})
        got = resp.json().get("role") if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return got if got in cogauth.ROLES else None



# ---------------------------------------------------------------- the admin panel's ACCOUNT half (cog-rebuild, owner 11-13)
# "an option to create new user … whoever is the owner of org can decide the roles of other users … managed by an
# admin". Accounts are the cog's (this store); roles are each org's (its backend, observatory/api/admin.py). There is
# no mail sent for these, so a new user and a forgotten password are both a ONE-TIME LINK the owner or an admin copies
# to the person: a random token, only its sha256 stored (cog_schema.sql `links`), one use, an expiry.
#
#   GET  /auth/admin/users?org=          the accounts with a role in org: uid, email, created, last sign-in, live
#                                        sessions, their rows [{node, role}]; and the org's open invites
#   POST /auth/admin/invite              {org, role, node?} → {link, expires}: shown once
#   POST /auth/admin/invite/cancel       {org, id}
#   POST /auth/admin/reset               {org, uid} → {link, expires}: a reset LINK, never a password
#   POST /auth/admin/revoke-sessions     {org, uid} → {revoked}: sign out everywhere
#   GET  /auth/link?t=                   what a link is (kind, org, role, node; a reset's email) | 410
#   POST /auth/accept                    {token, email?, password, code?}: an invite creates the account when the email
#                                        is new (an existing one proves its password; a new one, on a cog with a
#                                        mailbox, first gets 202 {code: sent} and proves the mailed code), then the
#                                        role is granted; a reset
#                                        sets the password and revokes every session. Either way, signed in after
#
# WHO MAY: the owner or an admin OF THAT ORG, as its backend answers (/api/auth/role, as /auth/me asks), through a
# session viewer() accepts (this origin; a state change from a configured Origin). An admin never makes an owner.
# THE GRANT AT ACCEPT is made AS THE INVITER: the front mints the inviter's identity for that org and PUTs the row to
# the org's /api/admin/members, so the backend judges it with the guards it applies to everyone, and an inviter who
# has since lost the role can no longer bring anyone in. Sessions are cog-wide, so a reset or a sign-out-everywhere
# is refused unless the caller manages EVERY org where the target holds a role (an owner target: owners only).
INVITE_HOURS, RESET_HOURS = 72, 24
_NODE = re.compile(r"^[a-z0-9][a-z0-9_.-]*(/[a-z0-9][a-z0-9_.-]*)*$")   # schema.sql members_node_check
MANAGERS = ("owner", "admin")
GONE = b'{"error":"this link is no longer valid"}'


def _json(obj, status: int = 200) -> JSONResponse:
    return JSONResponse(obj, status_code=status, headers={"cache-control": "no-store"})


def _account_n(a: _Auth, who) -> int | None:
    """The account id in a uid of THIS cog (<n>@<cog id>), else None."""
    if not isinstance(who, str):
        return None
    n, _, cid = who.partition("@")
    return int(n) if n.isdigit() and len(n) <= 18 and cid == a.cog_id else None


async def _manager(request: Request, org) -> tuple | Response:
    """(auth, the caller's uid, its role in org, org's room), or the refusal."""
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    r = _cog().get(org) if isinstance(org, str) else None
    if r is None:
        return _nope(404, b'{"error":"no such org in this cog"}')
    who = await viewer(request, a)
    if who is None:
        return _nope(401, b'{"error":"signed out"}')
    role = await _role_in(a, who, r)
    if role not in MANAGERS:
        return _nope(403, b'{"error":"owners and admins only"}')
    return a, who, role, r


async def _backend(a: _Auth, who: str, r: dict, method: str, path: str, body=None) -> tuple[int, dict]:
    """A call to org r's backend AS `who` (a token minted for that org): (status, its JSON or {})."""
    if r["port"] is None:
        return 502, {}
    try:
        resp = await client().request(method, f"http://127.0.0.1:{r['port']}{path}", json=body, timeout=10,
                                      headers={identity.HEADER: identity.mint(a.key, who, r["org"])})
    except httpx.HTTPError:
        return 502, {}
    try:
        j = resp.json()
    except ValueError:
        j = {}
    return resp.status_code, j if isinstance(j, dict) else {}


async def _body(request: Request) -> dict | None:
    try:
        j = await request.json()
    except Exception:  # noqa: BLE001 — any malformed body is the same refusal
        return None
    return j if isinstance(j, dict) else None


async def _accounts(conn, ids: list[int]):
    cur = await conn.execute(
        "SELECT u.id, u.email, u.created, max(s.created), "
        "count(s.digest) FILTER (WHERE s.revoked IS NULL AND s.expires > now()) "
        "FROM users u LEFT JOIN sessions s ON s.uid = u.id WHERE u.id = ANY(%s) GROUP BY u.id", (ids,))
    return await cur.fetchall()


async def _open_invites(conn, org: str):
    cur = await conn.execute(
        "SELECT l.id, l.role, l.node, l.created, l.expires, u.email FROM links l LEFT JOIN users u ON u.id = l.by_uid "
        "WHERE l.kind = 'invite' AND l.org = %s AND l.used IS NULL AND l.expires > now() ORDER BY l.created", (org,))
    return await cur.fetchall()


def _iso(t):
    return t.isoformat() if t else None


@app.get("/auth/admin/users")
async def admin_users(request: Request, org: str = ""):
    got = await _manager(request, org)
    if isinstance(got, Response):
        return got
    a, who, you, r = got
    st, j = await _backend(a, who, r, "GET", "/api/admin/members")
    if st != 200 or not isinstance(j.get("members"), list):
        return _nope(502, b'{"error":"the org could not list its members"}')
    rows: dict[str, list] = {}
    for m in j["members"]:
        rows.setdefault(m.get("uid"), []).append({"node": m.get("node") or "", "role": m.get("role")})
    ids = [n for n in (_account_n(a, u) for u in rows) if n is not None]
    try:
        acc = {x[0]: x for x in await a.db(_accounts, ids)}
        inv = await a.db(_open_invites, r["org"])
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    users = []
    for uid, held in rows.items():
        x = acc.get(_account_n(a, uid))
        root = next((h["role"] for h in held if h["node"] == ""), None)
        users.append({"uid": uid, "email": x[1] if x else None, "created": _iso(x[2]) if x else None,
                      "last_session": _iso(x[3]) if x else None, "live_sessions": x[4] if x else 0,
                      "role": root, "roles": sorted(held, key=lambda h: h["node"]), "you": uid == who})
    users.sort(key=lambda u: (-{"owner": 3, "admin": 2, "member": 1, "viewer": 0}.get(u["role"] or "", -1),
                              u["email"] or "~"))
    return _json({"org": r["org"], "name": r["name"], "you": you, "uid": who, "roles": j.get("roles") or [],
                  "tree": bool(j.get("tree")), "users": users,
                  "invites": [{"id": i[0], "role": i[1], "node": i[2], "created": _iso(i[3]), "expires": _iso(i[4]),
                               "by": i[5]} for i in inv]})


@app.get("/auth/people")
async def people(request: Request, org: str = ""):
    """Who a project can be shared with (owner 11-17), for ANY member of org: the org's members table (its
    /api/chat/people, asked as the caller), each named as the org already knows them (_mint: the email's local part,
    never the whole email). One list: the members table."""
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    r = _cog().get(org) if isinstance(org, str) else None
    if r is None:
        return _nope(404, b'{"error":"no such org in this cog"}')
    who = await viewer(request, a)
    if who is None:
        return _nope(401, b'{"error":"signed out"}')
    if await _role_in(a, who, r) is None:
        return _nope(403, b'{"error":"not a member of this org"}')
    st, j = await _backend(a, who, r, "GET", "/api/chat/people")
    uids = j.get("people") if st == 200 else None
    if not isinstance(uids, list):
        return _nope(502, b'{"error":"the org could not list its members"}')
    try:
        acc = {x[0]: x[1] for x in await a.db(_accounts, [n for n in (_account_n(a, u) for u in uids) if n is not None])}
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    return _json({"people": [{"uid": u, "name": str(acc[_account_n(a, u)]).partition("@")[0]}
                             for u in uids if _account_n(a, u) in acc]})


async def _new_link(conn, dig: bytes, kind: str, org: str, role, node: str, uid, by: int, hours: int):
    cur = await conn.execute(
        "INSERT INTO links (digest, kind, org, role, node, uid, by_uid, expires) VALUES (%s, %s, %s, %s, %s, %s, %s, "
        "now() + make_interval(hours => %s)) RETURNING expires", (dig, kind, org, role, node, uid, by, hours))
    return (await cur.fetchone())[0]


def _link_url(request: Request, a: _Auth, token: str) -> str:
    return f"{_origin(request, a)}/#/accept?t={token}"     # a POST here passed viewer(): its Origin is configured


@app.post("/auth/admin/invite")
async def admin_invite(request: Request):
    j = await _body(request) or {}
    got = await _manager(request, j.get("org"))
    if isinstance(got, Response):
        return got
    a, who, you, r = got
    role, node = j.get("role"), j.get("node") or ""
    st, mj = await _backend(a, who, r, "GET", "/api/admin/members")
    if st != 200:
        return _nope(502, b'{"error":"the org could not be asked"}')
    if role not in (mj.get("roles") or []):
        return _json({"error": f"role is one of {', '.join(mj.get('roles') or [])}"}, 400)
    if you != "owner" and role == "owner":
        return _nope(403, b'{"error":"only an owner can invite an owner"}')
    if not isinstance(node, str) or (node and not (mj.get("tree") and _NODE.fullmatch(node))):
        return _nope(400, b'{"error":"node is a path in the agents/ tree"}')
    token = secrets.token_urlsafe(32)
    try:
        exp = await a.db(_new_link, cogauth.digest(token), "invite", r["org"], role, node, None, _account_n(a, who),
                         INVITE_HOURS)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    return _json({"link": _link_url(request, a, token), "expires": _iso(exp), "role": role, "node": node})


async def _cancel_invite(conn, org: str, iid: int, owner_too: bool) -> int:
    cur = await conn.execute("UPDATE links SET used = now() WHERE id = %s AND org = %s AND kind = 'invite' AND "
                             "used IS NULL AND (%s OR role <> 'owner')", (iid, org, owner_too))
    return cur.rowcount


@app.post("/auth/admin/invite/cancel")
async def admin_invite_cancel(request: Request):
    j = await _body(request) or {}
    got = await _manager(request, j.get("org"))
    if isinstance(got, Response):
        return got
    a, _, you, r = got
    if not isinstance(j.get("id"), int):
        return _nope(400, b'{"error":"send {org, id}"}')
    n = await a.db(_cancel_invite, r["org"], j["id"], you == "owner")
    return _json({"ok": n > 0})


async def _may_manage(a: _Auth, who: str, you: str, r: dict, target: str) -> Response | None:
    """None when the caller may act on the target's ACCOUNT (cog-wide), else the refusal."""
    if _account_n(a, target) is None:
        return _nope(400, b'{"error":"uid is an account of this cog"}')
    every = rooms()
    theirs = await asyncio.gather(*(_role_in(a, target, x) for x in every))
    if theirs[[x["org"] for x in every].index(r["org"])] is None:
        return _nope(404, b'{"error":"no such member of this org"}')
    if target == who:
        return None
    mine = await asyncio.gather(*(_role_in(a, who, x) if x["org"] != r["org"] else _same(you) for x in every))
    for t, m in zip(theirs, mine):
        if t is None:
            continue
        if m not in MANAGERS:
            return _nope(403, b'{"error":"that account is also in an org you do not manage"}')
        if t == "owner" and m != "owner":
            return _nope(403, b'{"error":"only an owner can do that to an owner"}')
    return None


async def _same(v):
    return v


@app.post("/auth/admin/reset")
async def admin_reset(request: Request):
    j = await _body(request) or {}
    got = await _manager(request, j.get("org"))
    if isinstance(got, Response):
        return got
    a, who, you, r = got
    bad = await _may_manage(a, who, you, r, j.get("uid"))
    if bad:
        return bad
    token = secrets.token_urlsafe(32)
    try:
        exp = await a.db(_new_link, cogauth.digest(token), "reset", r["org"], None, "", _account_n(a, j["uid"]),
                         _account_n(a, who), RESET_HOURS)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    return _json({"link": _link_url(request, a, token), "expires": _iso(exp)})


async def _revoke_all(conn, uid: int) -> int:
    cur = await conn.execute("UPDATE sessions SET revoked = now() WHERE uid = %s AND revoked IS NULL", (uid,))
    return cur.rowcount


@app.post("/auth/admin/revoke-sessions")
async def admin_revoke_sessions(request: Request):
    j = await _body(request) or {}
    got = await _manager(request, j.get("org"))
    if isinstance(got, Response):
        return got
    a, who, you, r = got
    bad = await _may_manage(a, who, you, r, j.get("uid"))
    if bad:
        return bad
    n = await a.db(_revoke_all, _account_n(a, j["uid"]))
    return _json({"revoked": n})


async def _peek(conn, dig: bytes):
    cur = await conn.execute(
        "SELECT l.kind, l.org, l.role, l.node, l.uid, l.by_uid, l.expires, u.email FROM links l "
        "LEFT JOIN users u ON u.id = l.uid WHERE l.digest = %s AND l.used IS NULL AND l.expires > now()", (dig,))
    return await cur.fetchone()


async def _claim(conn, dig: bytes) -> bool:
    cur = await conn.execute("UPDATE links SET used = now() WHERE digest = %s AND used IS NULL AND expires > now()",
                             (dig,))
    return cur.rowcount == 1


async def _unclaim(conn, dig: bytes) -> None:
    await conn.execute("UPDATE links SET used = NULL WHERE digest = %s", (dig,))


async def _create(conn, email: str, phc: str) -> int | None:
    cur = await conn.execute("INSERT INTO users (email, pw) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING RETURNING id",
                             (email, phc))
    row = await cur.fetchone()
    return row[0] if row else None


async def _drop_account(conn, uid: int) -> None:
    await conn.execute("DELETE FROM users WHERE id = %s", (uid,))


async def _set_password(conn, uid: int, phc: str) -> None:
    await conn.execute("UPDATE users SET pw = %s WHERE id = %s", (phc, uid))
    await conn.execute("UPDATE sessions SET revoked = now() WHERE uid = %s AND revoked IS NULL", (uid,))


@app.get("/auth/link")
async def link_info(t: str = ""):
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    try:
        row = await a.db(_peek, cogauth.digest(t)) if t else None
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    r = _cog().get(row[1]) if row else None
    if row is None or r is None:
        return _nope(410, GONE)
    return _json({"kind": row[0], "org": row[1], "name": r["name"], "role": row[2], "node": row[3],
                  "expires": _iso(row[6]), "email": row[7] if row[0] == "reset" else None})


@app.post("/auth/accept")
async def accept(request: Request):
    global _inflight
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    o = _origin(request, a)
    if o is None:
        return _nope(403, b'{"error":"open the link on this cog\'s own page"}')
    j = await _body(request) or {}
    token, pw, email = j.get("token"), j.get("password"), j.get("email")
    if not (isinstance(token, str) and token and isinstance(pw, str)):
        return _nope(400, b'{"error":"send {token, password}"}')
    ck = "c:" + (request.client.host if request.client else "?")
    if _limited(ck, "l:" + cogauth.digest(token).hex()):
        return _nope(429, b'{"error":"too many tries"}')
    dig = cogauth.digest(token)
    link = await a.db(_peek, dig)
    room = _cog().get(link[1]) if link else None
    if link is None or room is None:
        _fails[ck].append(time.monotonic())
        return _nope(410, GONE)
    kind, org, role, node, target, by = link[:6]
    if len(pw) < 12:
        return _nope(400, b'{"error":"a password has at least 12 characters"}')
    if _inflight >= INFLIGHT:
        return _nope(503, b'{"error":"sign-in is busy, try again in a moment"}')
    acct = None
    if kind == "invite":
        if not cogauth.one_address(email):
            return _nope(400, b'{"error":"enter your email"}')
        email = cogauth.norm_email(email)
        if _limited(ck, "a:" + email):     # login's per-account limit holds here too: a link is no side door
            return _nope(429, b'{"error":"too many tries"}')
        acct = await a.db(cogauth._account, email)
        if not acct and (held := await _prove_email(a, email, j.get("code"), ck, dig.hex())):
            return held
    _inflight += 1
    try:
        if acct:      # an existing account joins: it proves its own password (a link is no way into someone's account)
            ok = await _check(cogauth.check_password, pw, acct[1])
            if not ok:
                now = time.monotonic()
                _fails[ck].append(now)
                _fails["a:" + email].append(now)
                return _nope()
        phc = None if acct else await _check(cogauth.hash_password, pw)
    finally:
        _inflight -= 1
    if not await a.db(_claim, dig):         # one use: the claim is the conditional UPDATE, whoever raced us
        return _nope(410, GONE)
    if kind == "reset":
        await a.db(_set_password, target, phc)
        uid = target
    else:
        uid = acct[0] if acct else await a.db(_create, email, phc)
        if uid is None:                      # the email was taken between the read and the write
            await a.db(_unclaim, dig)
            return _nope(409, b'{"error":"that email was just registered: open the link again"}')
        st, bj = await _backend(a, cogauth.sub(by, a.cog_id), room, "PUT", "/api/admin/members",
                                {"uid": cogauth.sub(uid, a.cog_id), "role": role, "node": node})
        if st != 200:                        # the inviter may no longer grant this: nothing is left half-made
            await a.db(_unclaim, dig)
            if not acct:
                await a.db(_drop_account, uid)
            return _json({"error": "the invite could not be honoured: " + str(bj.get("error") or f"status {st}")},
                         409 if st in (401, 403, 409) else 502)     # 409: the link's promise no longer holds
    tok = secrets.token_urlsafe(32)
    await a.db(cogauth._open_session, uid, cogauth.digest(tok))
    return _signed_in(tok, o, json.dumps({"ok": True, "org": org, "kind": kind}).encode())


# ---------------------------------------------------------------- PUBLIC SIGN-UP (cog-rebuild Phase 3, owner 11-13)
# "everyone can sign up to a cog, and sign-up creates that user's OWN org". A sign-up makes an ACCOUNT and a PENDING
# org request (cog_schema.sql org_requests), never an org: no database, role, HOME, registry entry or agent exists
# until a COG ADMIN (cog_grants, `cogauth cog-admin EMAIL`) approves it with a token budget, because a self-serve
# org's agents would otherwise run on the host owner's login and spend his treasury (DESIGN.md Phase 3).
#
#   GET  /auth/signup                        {open: true, min_password} | 404 while the flag is off
#   POST /auth/signup                        {email, password, org_name, org_key, code?} → 200 + the session cookie,
#                                            (a NEW email on a cog with a mailbox: 202 {code: sent} first, then the
#                                            same body with the mailed code; a wrong one is 400 {field: code})
#                                            {request: {id, key, name, state: pending}} | 400 | 401 | 403 | 404 | 409
#                                            (the key is taken, or the account already has a request waiting) | 429
#   GET  /auth/cog/requests?state=           the cog admin's queue: [{id, key, name, state, email, created, allowance_tokens,
#                                            decided_by, decided_at, note, provision, provision_note}]
#   POST /auth/cog/requests/{id}/approve     {allowance_tokens} → approved, then src/astryx/cog_provision.py
#                                            provision_org(key, owner uid, budget): an orgs row + one
#                                            login role + its .env; what became of it is in the row
#   POST /auth/cog/requests/{id}/reject      {note?} → rejected (the key is free again)
#
# THE GATE (DESIGN.md, CORRECTIONS 11-13): public sign-up does not open before the per-org sandbox exists. So the flag
# is the cog .env's ASTRYX_COG_SIGNUP, default OFF; off, both /auth/signup routes are a 404 and /api/cog says
# signup false, so the app never shows the path. The cog admin's routes stay up either way: requests already filed are
# still decided after intake closes. Every sign-up is rate-limited per client (an hour's window) and cog-wide (a
# day's count, read from the table, so a restart forgets nothing), and an existing account must prove its own password
# (a sign-up is no way into someone's account; the reply is login's one 401).
NO_SIGNUP = b'{"error":"this cog does not take sign-ups"}'
_signups: dict[str, deque] = defaultdict(deque)


def _signup_limited(a: _Auth, key: str) -> bool:
    now = time.monotonic()
    for k in list(_signups):
        q = _signups[k]
        while q and now - q[0] > SIGNUP_WINDOW:
            q.popleft()
        if not q:
            del _signups[k]
    return len(_signups.get(key, ())) >= a.signup_per_client


def _org_name(v) -> str | None:
    if not isinstance(v, str):
        return None
    v = " ".join(v.split())
    return v if 1 <= len(v) <= 80 and v.isprintable() else None


@app.get("/auth/signup")
async def signup_info():
    a = auth()
    if a is None or not a.signup or not a.dsn:
        return _nope(404, NO_SIGNUP)
    return _json({"open": True, "min_password": 12})


async def _signups_today(conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM org_requests WHERE created > now() - interval '1 day'")
    return (await cur.fetchone())[0]


class _Taken(Exception):
    pass


async def _file_request(conn, uid, email: str, phc, key: str, name: str):
    """The account (when new) and its pending request, in ONE transaction: both land or neither."""
    async with conn.transaction():
        if uid is None:
            cur = await conn.execute("INSERT INTO users (email, pw) VALUES (%s, %s) ON CONFLICT (email) DO NOTHING "
                                     "RETURNING id", (email, phc))
            row = await cur.fetchone()
            if row is None:
                raise _Taken("email")
            uid = row[0]
        cur = await conn.execute("INSERT INTO org_requests (uid, key, name) VALUES (%s, %s, %s) RETURNING id",
                                 (uid, key, name))
        return uid, (await cur.fetchone())[0]


@app.post("/auth/signup")
async def signup(request: Request):
    global _inflight
    a = auth()
    if a is None or not a.signup or not a.dsn:
        return _nope(404, NO_SIGNUP)
    o = _origin(request, a)
    if o is None:
        return _nope(403, b'{"error":"sign up on this cog\'s own page"}')
    j = await _body(request) or {}
    email, pw, key, name = j.get("email"), j.get("password"), j.get("org_key"), _org_name(j.get("org_name"))
    if not cogauth.one_address(email):
        return _json({"error": "enter your email", "field": "email"}, 400)
    if not (isinstance(pw, str) and 12 <= len(pw) <= 1024):
        return _json({"error": "a password has at least 12 characters", "field": "password"}, 400)
    if name is None:
        return _json({"error": "name your org (1 to 80 characters)", "field": "org_name"}, 400)
    if not (isinstance(key, str) and orgs.NAME.fullmatch(key)):
        return _json({"error": "the org's key is lowercase letters, digits and dashes", "field": "org_key"}, 400)
    if key in _cog():
        return _json({"error": "that org key is taken", "field": "org_key"}, 409)
    email = cogauth.norm_email(email)
    ck = "c:" + (request.client.host if request.client else "?")
    if _signup_limited(a, ck) or _limited(ck, "a:" + email):
        return _nope(429, b'{"error":"too many tries"}')
    if _inflight >= INFLIGHT:
        return _nope(503, b'{"error":"sign-up is busy, try again in a moment"}')
    try:
        if await a.db(_signups_today) >= a.signup_daily:
            return _nope(429, b'{"error":"this cog takes no more sign-ups today"}')
        acct = await a.db(cogauth._account, email)
        if not acct and not a.settings.may_join(email):      # the allowlist (cogsettings): before any code is mailed
            _signups[ck].append(time.monotonic())
            return _json({"error": "this email can't sign up here", "field": "email"}, 403)
        # every validated attempt counts, so probing keys is capped too; only a NEW email's code step on a cog that
        # mails codes does not (its guesses count as failed sign-ins). A code sent anywhere else changes nothing
        if acct or not (a.mail and j.get("code")):
            _signups[ck].append(time.monotonic())
        held = None if acct else await _prove_email(a, email, j.get("code"), ck)
    except Exception:  # noqa: BLE001 — no store (or no Phase 3 tables): no sign-up, and no word on the account
        return _nope(503, b'{"error":"sign-up is unavailable"}')
    if held:
        return held
    _inflight += 1
    try:
        if acct:        # an existing account asks for an org of its own: it proves its own password, as login does
            if not await _check(cogauth.check_password, pw, acct[1]):
                now = time.monotonic()
                _fails[ck].append(now)
                _fails["a:" + email].append(now)
                return _nope()
        phc = None if acct else await _check(cogauth.hash_password, pw)
    finally:
        _inflight -= 1
    if a.playground():               # playground mode: the account and its own company now, no request to approve
        try:
            uid = acct[0] if acct else await a.db(_make_account, email, phc)
            if uid is None:
                return _nope(409, b'{"error":"that email was just registered: sign in, then try again"}')
            row = await a.life.create(uid, email, name)
        except Exception:  # noqa: BLE001
            return _nope(503, b'{"error":"sign-up is unavailable"}')
        tok = secrets.token_urlsafe(32)
        await a.db(cogauth._open_session, uid, cogauth.digest(tok))
        return _signed_in(tok, o, json.dumps({"ok": True, "company": {"key": row["key"], "state": row["state"]}}).encode())
    import psycopg
    try:
        uid, rid = await a.db(_file_request, acct[0] if acct else None, email, phc, key, name)
    except _Taken:
        return _nope(409, b'{"error":"that email was just registered: sign in, then try again"}')
    except psycopg.errors.UniqueViolation as e:
        if e.diag.constraint_name == "org_requests_one_pending":
            return _json({"error": "your account already has an org waiting for approval", "field": "email"}, 409)
        return _json({"error": "that org key is taken", "field": "org_key"}, 409)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"sign-up is unavailable"}')
    tok = secrets.token_urlsafe(32)
    await a.db(cogauth._open_session, uid, cogauth.digest(tok))
    return _signed_in(tok, o, json.dumps({"ok": True, "request": {"id": rid, "key": key, "name": name,
                                                                   "state": "pending"}}).encode())


async def _requests_of(conn, uid: int) -> list[dict]:
    cur = await conn.execute("SELECT id, key, name, state, created, decided_at, note FROM org_requests WHERE uid = %s "
                             "ORDER BY created DESC LIMIT 20", (uid,))
    return [{"id": r[0], "key": r[1], "name": r[2], "state": r[3], "created": _iso(r[4]), "decided_at": _iso(r[5]),
             "note": r[6]} for r in await cur.fetchall()]


async def _cog_admin(request: Request) -> tuple | Response:
    """(auth, the caller's uid, its account id), or the refusal: a cog_grants row, never an org role."""
    a = auth()
    if a is None:
        return _nope(404, b'{"error":"this cog has no sign-in"}')
    who = await viewer(request, a)
    if who is None:
        return _nope(401, b'{"error":"signed out"}')
    n = _account_n(a, who)
    try:
        ok = n is not None and await a.db(cogauth.is_cog_admin, n)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    if not ok:
        return _nope(403, b'{"error":"cog admins only"}')
    return a, who, n


REQUEST_STATES = ("pending", "approved", "rejected")


async def _request_list(conn, state):
    cur = await conn.execute(
        "SELECT r.id, r.key, r.name, r.state, u.email, r.created, r.allowance_tokens, d.email, r.decided_at, r.note, "
        "r.provision, r.provision_note FROM org_requests r JOIN users u ON u.id = r.uid "
        "LEFT JOIN users d ON d.id = r.decided_by WHERE (%s::text IS NULL OR r.state = %s::text) "
        "ORDER BY (r.state = 'pending') DESC, r.created DESC LIMIT 200", (state, state))
    return await cur.fetchall()


@app.get("/auth/cog/requests")
async def cog_requests(request: Request, state: str = ""):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a = got[0]
    if state and state not in REQUEST_STATES:
        return _nope(400, b'{"error":"state is pending, approved or rejected"}')
    try:
        rows = await a.db(_request_list, state or None)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    keys = ("id", "key", "name", "state", "email", "created", "allowance_tokens", "decided_by", "decided_at", "note",
            "provision", "provision_note")
    return _json({"signup": a.signup, "requests": [
        {k: (_iso(v) if k in ("created", "decided_at") else v) for k, v in zip(keys, r)} for r in rows]})


async def _decide(conn, rid: int, state: str, by: int, budget, note):
    """The one conditional UPDATE that decides a pending request: (key, uid), or None when it is not pending."""
    cur = await conn.execute(
        "UPDATE org_requests SET state = %s, allowance_tokens = %s, note = %s, decided_by = %s, decided_at = now() "
        "WHERE id = %s AND state = 'pending' RETURNING key, uid", (state, budget, note, by, rid))
    return await cur.fetchone()


async def _request_exists(conn, rid: int) -> bool:
    cur = await conn.execute("SELECT 1 FROM org_requests WHERE id = %s", (rid,))
    return await cur.fetchone() is not None


async def _provisioned(conn, rid: int, prov: str, note) -> None:
    await conn.execute("UPDATE org_requests SET provision = %s, provision_note = %s WHERE id = %s", (prov, note, rid))


MAX_BUDGET = 10 ** 12


@app.post("/auth/cog/requests/{rid}/approve")
async def cog_approve(rid: int, request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, _, by = got
    j = await _body(request) or {}
    b = j.get("allowance_tokens")
    if type(b) is not int or not 0 < b <= MAX_BUDGET:
        return _nope(400, b'{"error":"allowance_tokens is a positive whole number of tokens"}')
    try:
        row = await a.db(_peek_request, rid)
        if row is not None and row[0] in _cog():       # an org of that name exists now: approving would collide
            return _nope(409, b'{"error":"an org with that key already exists in this cog"}')
        got = await a.db(_decide, rid, "approved", by, b, None)
        if got is None:
            return _nope(409 if await a.db(_request_exists, rid) else 404,
                         b'{"error":"that request is no longer pending"}')
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    key, owner = got[0], cogauth.sub(got[1], a.cog_id)
    # THE ONE SEAM (src/astryx/cog_provision.py): off the event loop. Its outcome is written to the row, so a deferral
    # (no provisioner yet: feat/cog-rls2) or a failure is a queue a provisioner works from, never lost
    call = f"provision_org({key}, {owner}, {b})"
    try:
        await asyncio.to_thread(cog_provision.provision_org, key, owner, b)
        prov, note = "done", call
    except cog_provision.ProvisionUnavailable as e:
        prov, note = "deferred", f"{call}: {e}"
    except Exception as e:  # noqa: BLE001 — named by type only: a provisioner's message may carry a DSN
        prov, note = "failed", f"{call}: {type(e).__name__}"
    try:
        await a.db(_provisioned, rid, prov, note)
    except Exception:  # noqa: BLE001
        pass
    return _json({"ok": True, "id": rid, "key": key, "state": "approved", "allowance_tokens": b, "provision": prov,
                  "provision_note": note})


async def _peek_request(conn, rid: int):
    cur = await conn.execute("SELECT key, state FROM org_requests WHERE id = %s", (rid,))
    return await cur.fetchone()


@app.post("/auth/cog/requests/{rid}/reject")
async def cog_reject(rid: int, request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, _, by = got
    j = await _body(request) or {}
    note = j.get("note")
    if note is not None and not (isinstance(note, str) and len(note) <= 500):
        return _nope(400, b'{"error":"a note is at most 500 characters"}')
    try:
        got = await a.db(_decide, rid, "rejected", by, None, (note or "").strip() or None)
        if got is None:
            return _nope(409 if await a.db(_request_exists, rid) else 404,
                         b'{"error":"that request is no longer pending"}')
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    return _json({"ok": True, "id": rid, "key": got[0], "state": "rejected"})



# ---------------------------------------------------------------- the super admin's settings (cog admins only)
#   GET  /auth/cog/settings           {settings: {KEY: {value | set, hint, source}}, allowed: [...], redirect_uris: [...]}
#   PUT  /auth/cog/settings           {KEY: value | null, ...} → the new view | 400 {errors: {KEY: why}}
#   POST /auth/cog/allowed            {pattern, note?} → {pattern} | 400;  POST /auth/cog/allowed/remove {pattern}
#   POST /auth/cog/mail/test          → a mail to the admin's own address | 400 (no mailbox) | 502 (it didn't go)
#   GET  /auth/cog/users              every account: {id, email, created, disabled, cog_admin, sessions}
#   POST /auth/cog/users/{id}/disable|enable|signout
SIGNIN_KEYS = ("ASTRYX_SIGNIN_PASSWORD", "ASTRYX_SIGNIN_CODE", "ASTRYX_SIGNIN_GOOGLE")


def _settings_view(a: _Auth) -> dict:
    return {**a.settings.view(), "redirect_uris": [f"{o}{GOOGLE_BACK}" for o in sorted(a.origins)],
            "methods": methods(a)}


@app.get("/auth/cog/settings")
async def cog_settings(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    return _json(_settings_view(got[0]))


@app.put("/auth/cog/settings")
async def cog_settings_put(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, _, n = got
    j = await _body(request)
    if not j:
        return _json({"error": "send {KEY: value}"}, 400)
    st = a.settings
    # never every way in off at once (the super admin would lock everyone out, themself too)
    after = [st.would_be(k, j[k]) if k in j else st.get(k) for k in SIGNIN_KEYS]
    if not any(after):
        return _json({"errors": {"ASTRYX_SIGNIN_PASSWORD": "keep at least one way to sign in on"}}, 400)
    model_was, sleep_was = st.get("ASTRYX_DEFAULT_MODEL"), st.get("ASTRYX_AGENT_SLEEP_MIN")
    try:
        errors = await a.db(st.put, j, n)
    except Exception:  # noqa: BLE001
        return _nope(503, b'{"error":"the account store is unavailable"}')
    if errors:
        return _json({"errors": errors}, 400)
    if "ASTRYX_DEFAULT_MODEL" in j:
        model = cogsettings.SPEC["ASTRYX_DEFAULT_MODEL"][0](j["ASTRYX_DEFAULT_MODEL"])
        if model != model_was:            # every company's agents move onto it, one company at a time
            _MODEL_MOVES.add(t := asyncio.create_task(a.life.set_model(model)))
            t.add_done_callback(_MODEL_MOVES.discard)
    if "ASTRYX_AGENT_SLEEP_MIN" in j:
        mins = cogsettings.SPEC["ASTRYX_AGENT_SLEEP_MIN"][0](j["ASTRYX_AGENT_SLEEP_MIN"])
        if mins != sleep_was:             # every company's agents take the new rest, one company at a time
            _MODEL_MOVES.add(t := asyncio.create_task(a.life.set_keep(mins)))
            t.add_done_callback(_MODEL_MOVES.discard)
    return _json(_settings_view(a))


_MODEL_MOVES: set = set()    # the default-model and agent-rest moves in flight (held, so a task is never collected mid-way)


@app.post("/auth/cog/allowed")
async def cog_allow(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, _, n = got
    j = await _body(request) or {}
    pat, note = j.get("pattern"), j.get("note") or ""
    if not isinstance(pat, str) or not isinstance(note, str):
        return _json({"error": "send {pattern}"}, 400)
    p = await a.db(a.settings.allow, pat, n, note)
    if p is None:
        return _json({"error": "an email, *@domain, or *", "field": "pattern"}, 400)
    return _json({"pattern": p, "allowed": a.settings.allowed})


@app.post("/auth/cog/allowed/remove")
async def cog_disallow(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a = got[0]
    j = await _body(request) or {}
    if not isinstance(j.get("pattern"), str):
        return _json({"error": "send {pattern}"}, 400)
    gone = await a.db(a.settings.disallow, j["pattern"])
    return _json({"removed": gone, "allowed": a.settings.allowed}, 200 if gone else 404)


@app.post("/auth/cog/mail/test")
async def cog_mail_test(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, who, n = got
    box = a.settings.mail()
    if box is None:
        return _json({"error": "set the mailbox first (from and SMTP server)"}, 400)
    cur_email = await a.db(_email_of, n)
    try:
        await asyncio.to_thread(lambda: mail.send(box, cur_email, "astryx: your mailbox works",
                                                  "This is a test from your astryx settings. Sign-in codes will be "
                                                  "sent from this address.\n", one=True))
    except Exception as e:  # noqa: BLE001 — the kind of failure, never a credential
        return _json({"error": f"the mail did not go: {type(e).__name__}: {str(e)[:160]}"}, 502)
    return _json({"sent": cur_email})


async def _email_of(conn, uid: int) -> str:
    cur = await conn.execute("SELECT email FROM users WHERE id = %s", (uid,))
    return (await cur.fetchone())[0]


async def _users(conn) -> list[dict]:
    cur = await conn.execute(
        "SELECT u.id, u.email, u.created, u.disabled, EXISTS (SELECT 1 FROM cog_grants g WHERE g.uid = u.id), "
        "(SELECT count(*) FROM sessions s WHERE s.uid = u.id AND s.revoked IS NULL AND s.expires > now()), "
        "(SELECT max(created) FROM sessions s WHERE s.uid = u.id) FROM users u ORDER BY u.id")
    return [{"id": r[0], "email": r[1], "created": _iso(r[2]), "disabled": _iso(r[3]), "cog_admin": r[4],
             "sessions": r[5], "last_sign_in": _iso(r[6])} for r in await cur.fetchall()]


@app.get("/auth/cog/users")
async def cog_users(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    return _json({"users": await got[0].db(_users)})


async def _user_act(conn, uid: int, act: str) -> bool:
    if act == "disable":
        cur = await conn.execute("UPDATE users SET disabled = now() WHERE id = %s AND disabled IS NULL", (uid,))
    elif act == "enable":
        cur = await conn.execute("UPDATE users SET disabled = NULL WHERE id = %s AND disabled IS NOT NULL", (uid,))
    else:
        cur = await conn.execute("UPDATE sessions SET revoked = now() WHERE uid = %s AND revoked IS NULL", (uid,))
        return True
    return cur.rowcount > 0


@app.post("/auth/cog/users/{uid}/{act}")
async def cog_user_act(uid: int, act: str, request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a, _, n = got
    if act not in ("disable", "enable", "signout"):
        return _nope(404, b'{"error":"disable, enable or signout"}')
    if uid == n and act != "signout":
        return _json({"error": "that is your own account"}, 409)
    ok = await a.db(_user_act, uid, act)
    if act != "enable" and ok:
        await on_user_off(a, uid, act)
    return _json({"ok": ok})


async def on_user_off(a: _Auth, uid: int, act: str) -> None:
    """An account was disabled or signed out everywhere: its company pauses (playground mode)."""
    row = await a.db(cog_life.of_user, uid)
    if row and row["state"] == "running":
        try:
            await a.life.pause(row["key"], "admin" if act == "disable" else "signed_out")
        except cog_life.LifeError as e:
            print(f"front: pausing {row['key']}: {e}", file=sys.stderr)


# ---------------------------------------------------------------- your company (playground mode)
#   GET  /auth/org/state      {state: none|creating|running|paused|stopped|failed, key, agents, live, staff, pages,
#                              tokens, cap, tokens_out, idle_min, ...} | 404 (not playground mode)
#   POST /auth/org/create     {mission?}: your company, when you have none (or its making failed)
#   POST /auth/org/wake | seen | pause      POST /auth/org/delete {confirm: its name}
#   POST /auth/org/claude-login {token}    POST /auth/org/claude-login/remove     your own Claude login (outside the cap)
#   POST /auth/org/voice {key}             POST /auth/org/voice/remove            your own OpenAI key: voice and the ear
async def _mine(request: Request) -> tuple | Response:
    """(auth, account id, email, its company row or None), or the refusal."""
    a = auth()
    if a is None or not a.playground():
        return _nope(404, b'{"error":"this site has no playground companies"}')
    v = await viewer_id(request, a)
    n = _account_n(a, v[0]) if v else None
    if n is None:
        return _nope(401, b'{"error":"signed out"}')
    return a, n, v[2], await a.db(cog_life.of_user, n)


@app.get("/auth/org/state")
async def org_state(request: Request):
    got = await _mine(request)
    if isinstance(got, Response):
        return got
    a, _, _, row = got
    if row is None:
        return _json({"state": "none"})
    return _json(await a.life.state(row))


@app.post("/auth/org/create")
async def org_create(request: Request):
    got = await _mine(request)
    if isinstance(got, Response):
        return got
    a, n, email, row = got
    if row and row["state"] != "failed":
        return _json(await a.life.state(row))
    j = await _body(request) or {}
    mission = j.get("mission") if isinstance(j.get("mission"), str) else ""
    row = await a.life.create(n, email, None, mission[:2000])
    return _json(await a.life.state(row))


@app.post("/auth/org/{act}")
async def org_act(act: str, request: Request):
    if act not in ("wake", "seen", "pause", "delete", "claude-login", "voice"):
        return _nope(404, b'{"error":"no such act"}')
    got = await _mine(request)
    if isinstance(got, Response):
        return got
    a, n, _, row = got
    if row is None:
        return _nope(404, b'{"error":"you have no company"}')
    key, life = row["key"], a.life
    try:
        if act == "seen":
            await a.db(cog_life.seen, key)
            return _json({"ok": True})
        if act == "wake":
            out = await life.wake(row)
            st = await life.state(await a.db(cog_life.of_key, key))
            return _json({**st, **({"refused": out} if out != "ok" else {})}, 200 if out == "ok" else 409)
        if act == "pause":
            if row["state"] == "running":
                await life.pause(key, "owner")
            return _json(await life.state(await a.db(cog_life.of_key, key)))
        j = await _body(request) or {}
        if act == "delete":
            if j.get("confirm") not in (row["name"], key):
                return _json({"error": "type your company's name to delete it", "field": "confirm"}, 400)
            await life.remove(key)
            return _json({"ok": True})
        if act == "voice":
            k = "".join(str(j.get("key") or "").split())
            if not cog_life.OPENAI_SHAPE.fullmatch(k):
                return _json({"error": "that doesn't look like an OpenAI API key (sk-…)", "field": "key"}, 400)
            await cog_life.tool("voice", key, stdin=k, timeout=180)
            return _json(await life.state(await a.db(cog_life.of_key, key)))
        token = "".join(str(j.get("token") or "").split())
        if not cog_life.LOGIN_SHAPE.fullmatch(token):
            return _json({"error": "that doesn't look like a Claude login token (sk-ant-oat01-…)", "field": "token"}, 400)
        await a.db(cog_life.save_login, key, token, a.settings)
        if row["state"] in ("running", "paused"):
            await cog_life.tool("login", key, stdin=token)
        return _json(await life.state(await a.db(cog_life.of_key, key)))
    except cog_life.LifeError as e:
        print(f"front: {act} {key}: {e}", file=sys.stderr)
        return _json({"error": "that didn't work; try again in a moment"}, 502)


@app.post("/auth/org/voice/remove")
async def org_voice_remove(request: Request):
    got = await _mine(request)
    if isinstance(got, Response):
        return got
    a, _, _, row = got
    if row is None:
        return _nope(404, b'{"error":"you have no company"}')
    try:
        await cog_life.tool("voice-off", row["key"], timeout=120)
    except cog_life.LifeError as e:
        print(f"front: voice-off {row['key']}: {e}", file=sys.stderr)
        return _json({"error": "that didn't work; try again in a moment"}, 502)
    return _json(await a.life.state(await a.db(cog_life.of_key, row["key"])))


@app.post("/auth/org/claude-login/remove")
async def org_login_remove(request: Request):
    got = await _mine(request)
    if isinstance(got, Response):
        return got
    a, _, _, row = got
    if row is None:
        return _nope(404, b'{"error":"you have no company"}')
    await a.db(cog_life.save_login, row["key"], None, a.settings)
    shared = a.settings.get("CLAUDE_CODE_OAUTH_TOKEN")
    if shared and row["state"] in ("running", "paused"):
        try:
            await cog_life.tool("login", row["key"], stdin=shared)
        except cog_life.LifeError as e:
            print(f"front: login {row['key']}: {e}", file=sys.stderr)
    return _json(await a.life.state(await a.db(cog_life.of_key, row["key"])))


# the super admin's view of every company
@app.get("/auth/cog/orgs")
async def cog_orgs(request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a = got[0]
    rows = await a.db(cog_life.every)
    for r in rows:
        r["created"], r["last_seen"], r["boot_at"] = _iso(r["created"]), _iso(r["last_seen"]), _iso(r["boot_at"])
        r["cap"] = a.life.cap(r)
        r["tokens_out"] = a.life.tokens_out(r)
    return _json({"orgs": rows, "playground": a.playground(),
                  "max_awake": a.settings.get("ASTRYX_PLAYGROUND_MAX_AWAKE"), "capacity": await a.life.capacity()})


@app.post("/auth/cog/orgs/{key}/{act}")
async def cog_org_act(key: str, act: str, request: Request):
    got = await _cog_admin(request)
    if isinstance(got, Response):
        return got
    a = got[0]
    if act not in ("pause", "wake", "stop", "delete", "tokens"):
        return _nope(404, b'{"error":"pause, wake, stop, delete or tokens"}')
    row = await a.db(cog_life.of_key, key)
    if row is None:
        return _nope(404, b'{"error":"no such company"}')
    try:
        if act == "pause":
            await a.life.pause(key, "admin")
        elif act == "stop":
            await a.life.shutdown(key, "admin")
        elif act == "wake":
            out = await a.life.wake(row)
            if out != "ok":
                return _json({"refused": out}, 409)
        elif act == "delete":
            await a.life.remove(key)
        else:
            await a.db(_more_tokens, key, a.settings.get("ASTRYX_PLAYGROUND_TOKEN_CAP"))
    except cog_life.LifeError as e:
        print(f"front: admin {act} {key}: {e}", file=sys.stderr)
        return _json({"error": str(e)[-200:]}, 502)
    return _json({"ok": True})


async def _more_tokens(conn, key: str, step: int) -> None:
    await conn.execute("UPDATE org_life SET token_cap = coalesce(token_cap, %s) + %s WHERE key = %s", (step, step, key))


@app.get("/api/cog")
async def cog(request: Request):
    # `door`: the org a viewer with no choice lands in (default()), so the app can preselect it (sign-in's dropdown).
    # `signup`: whether this cog takes public sign-ups (the app shows "Create your org" only then)
    # The playground: only the orgs the signed-in viewer holds a role in (each org's backend answers), so nobody
    # reads the list of everyone's companies; signed out, none.
    a = auth()
    who = await viewer(request, a)
    rs = rooms()
    roles = await asyncio.gather(*(_role_in(a, who, r) for r in rs)) if who and a else [None] * len(rs)
    mine = [r for r, role in zip(rs, roles) if role]
    # the owner key is a door of its own (the front holds none): each org's backend judges the key it was handed, and
    # the orgs that call its holder their owner are theirs too, signed in or not
    if (k := request.headers.get("x-obs-key", "")):
        owned = await asyncio.gather(*(_key_owns(k, r) for r in rs))
        mine = [r for r, role, own in zip(rs, roles, owned) if role or own]
    door = default()
    return {"cog": True, "home": None, "door": door if any(r["org"] == door for r in mine) else None,
            "signup": bool(a and a.signup and a.dsn), "signin": methods(a), "orgs": [{k: r[k] for k in ("org", "name", "base")} for r in mine]}


def default() -> str | None:
    """The org a request that names none goes to (cog front parity, owner 11-13): the cog's ONLY org, else the
    registry's `door` (the primary's: the bare root was its own before the cog, orgs.load), else None (409). A
    property of the registry, never of the request: nothing a caller sends picks it. In PLAYGROUND MODE there is none:
    every company is someone's own, so a request that names none (a signed-out visitor) reaches no one's."""
    a = auth()
    if a is not None and a.playground():
        return None
    c = _cog()
    if len(c) == 1:
        return next(iter(c))
    d = orgs.door()
    return d if d in c else None


def _pick(request) -> tuple[str | None, bool]:
    """(the org this root request is for, whether the viewer named it): the header, else the cookie, else default()."""
    named = request.headers.get("x-astryx-org") or request.cookies.get("astryx_org") or ""
    return (named, True) if named else (default(), False)


NO_ORG = {"error": "this cog runs several orgs: choose one", "cog": "/api/cog"}


@app.get("/api/cog/stream")
async def cog_stream(request: Request):
    key = request.query_params.get("key")
    a = auth()
    q: asyncio.Queue = asyncio.Queue()

    async def follow(r: dict):
        params = {"key": key} if key else {}
        tag = {"org": r["org"], "name": r["name"]}
        up = None
        while True:
            try:
                if r["port"] is None:
                    raise httpx.ConnectError("no registry port")
                who = await viewer_id(request, a)    # asked again at EVERY connect: a signed-out session stops here
                signed = {identity.HEADER: _mint(a, who, r["org"])} if who else {}
                async with client().stream("GET", f"http://127.0.0.1:{r['port']}/api/events", params=params,
                                           headers=signed) as s:
                    if s.status_code != 200:
                        raise httpx.HTTPStatusError("not 200", request=s.request, response=s)
                    if up is not True:
                        up = True
                        await q.put({**tag, "event": {"type": "cog_backend", "up": True}})
                    async for line in s.aiter_lines():
                        if line.startswith("data: "):
                            try:
                                ev = json.loads(line[6:])
                            except ValueError:
                                continue
                            await q.put({**tag, "event": ev})
            except (httpx.HTTPError, OSError):
                pass
            if up is not False:
                up = False
                await q.put({**tag, "event": {"type": "cog_backend", "up": False}})
            await asyncio.sleep(RETRY)

    async def stream():
        tasks = [asyncio.create_task(follow(r)) for r in rooms()]
        try:
            yield ": hello\n\n"
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=25)
                    yield f"data: {json.dumps(item)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                if await request.is_disconnected():
                    return
        finally:
            for t in tasks:
                t.cancel()
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"cache-control": "no-store", "x-accel-buffering": "no"})


# the stdlib's names, never verb literals (sqlguard reads a bare "DELETE" as a possible query's only trace)
METHODS = [m.value for m in (HTTPMethod.GET, HTTPMethod.POST, HTTPMethod.PUT, HTTPMethod.PATCH, HTTPMethod.DELETE,
                             HTTPMethod.HEAD, HTTPMethod.OPTIONS)]


@app.api_route("/o/{org}/{path:path}", methods=METHODS)
async def pipe(org: str, path: str, request: Request):
    return await _relay(org, path, request)


@app.api_route("/api/{path:path}", methods=METHODS)
async def chosen(path: str, request: Request):
    org, _ = _pick(request)
    if org not in _cog():
        return JSONResponse(NO_ORG, status_code=409)
    return await _relay(org, f"api/{path}", request)


# THE BARE ROOT PATHS today's one-org :8090 serves beside /api (main.py's /canvas, /ear, /brain; the SPA is ours), for
# the default org (cog front parity, owner 11-13: links, bookmarks, the growbot's brain URL keep working). Canvas is a
# redirect, not a relay: its session cookie is Path=/o/<org>/canvas (canvas.py PUBLIC), so a page served at /canvas/
# would set a cookie its own next request never carries (a login loop). The location is computed from the registry
# and the request's own path, never from a header.
@app.api_route("/canvas", methods=METHODS)
@app.api_route("/canvas/{path:path}", methods=METHODS)
async def bare_canvas(request: Request, path: str = ""):
    org = default()
    if org is None:
        return JSONResponse(NO_ORG, status_code=409)
    q = request.url.query
    return Response(status_code=308, headers={"location": f"/o/{org}/canvas/{path}" + (f"?{q}" if q else "")})


@app.api_route("/ear/{path:path}", methods=METHODS)
@app.api_route("/brain/{path:path}", methods=METHODS)
async def bare(path: str, request: Request):
    org = default()
    if org is None:
        return JSONResponse(NO_ORG, status_code=409)
    return await _relay(org, request.url.path.lstrip("/"), request)


# WEBSOCKETS (hands' noVNC, ui/hands.tsx dials the ROOT /api/hands/<agent>/vnc): a byte pipe to the org's backend,
# with the same routing as HTTP (/o/<org>/…, or the root's choice/default). Upstream is dialled FIRST, so the viewer
# is accepted only with the subprotocol the backend chose, and a backend's refusal (its key check) is a refusal here.
# The connect carries only the relay allowlist's headers (src/astryx/security/relay.py) and the query (the key rides
# there: a browser websocket can't send headers); no identity is minted (STATED LIMITS).
from fastapi import WebSocket  # noqa: E402


@app.websocket("/o/{org}/{path:path}")
async def pipe_ws(ws: WebSocket, org: str, path: str):
    await _relay_ws(org, path, ws)


@app.websocket("/api/{path:path}")
async def chosen_ws(ws: WebSocket, path: str):
    org, _ = _pick(ws)
    await _relay_ws(org or "", f"api/{path}", ws)


async def _relay_ws(org: str, path: str, ws: WebSocket):
    import websockets
    from urllib.parse import quote
    r = _cog().get(org)
    if r is None or r["port"] is None:
        await ws.close(code=4404)
        return
    q = ws.scope.get("query_string", b"").decode("latin-1")    # raw: ws.url re-parses the decoded path, so a ? in it leaks in
    headers = [(k, v) for k, v in relay.headers(
        ws.headers.items(), host=ws.headers.get("host", ""), proto="https" if ws.url.scheme == "wss" else "http",
        cookies={relay.canvas_cookie(org)},
        extra=[(CLIENT, ws.client.host if ws.client else ""), ("x-forwarded-prefix", f"/o/{org}")])
        if k.lower() not in ("origin", "content-length")]     # websockets sends its own Origin-less handshake
    protos = [p.strip() for p in ws.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
    try:
        up = await websockets.connect(f"ws://127.0.0.1:{r['port']}/{quote(path, safe='/')}" + (f"?{q}" if q else ""),
                                      additional_headers=headers, subprotocols=protos or None,
                                      max_size=None, open_timeout=10)
    except websockets.InvalidStatus as e:          # the backend refused the handshake (a 403 is its key check)
        await ws.close(code=4403 if e.response.status_code == 403 else 4502)
        return
    except (OSError, websockets.WebSocketException, asyncio.TimeoutError):
        await ws.close(code=4502)
        return
    await ws.accept(subprotocol=up.subprotocol)

    async def to_up():
        try:
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    return
                if m.get("bytes") is not None:
                    await up.send(m["bytes"])
                elif m.get("text") is not None:
                    await up.send(m["text"])
        except (websockets.ConnectionClosed, RuntimeError):
            return

    async def to_viewer():
        try:
            async for m in up:
                if isinstance(m, bytes):
                    await ws.send_bytes(m)
                else:
                    await ws.send_text(m)
        except (websockets.ConnectionClosed, RuntimeError):
            return

    tasks = [asyncio.create_task(to_up()), asyncio.create_task(to_viewer())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await up.close()
        try:
            await ws.close()
        except RuntimeError:
            pass


async def _relay(org: str, path: str, request: Request):
    r = _cog().get(org)
    if r is None or r["port"] is None:
        return JSONResponse({"error": f"no org {org!r} in this cog"}, status_code=404)
    a = auth()
    who = await viewer_id(request, a)
    # the signed identity for THIS org (D1), minted from the session the front verified; a caller's own copy was
    # never on the allowlist. No session: no identity, and the backend answers as it does to anyone (D2)
    signed = [(identity.HEADER, _mint(a, who, org))] if who else []
    # ONE allowlist (src/astryx/security/relay.py): the caller's allowed headers, only this org's own canvas cookie,
    # and the view the front OBSERVED: the Host it was reached at, the scheme its uvicorn resolved from its pinned
    # trusted peer, the client it saw. Never the caller's x-forwarded-* or X-Forwarded-For (plan-11859 X1/X2).
    headers = relay.headers(request.headers.items(), host=request.headers.get("host", ""), proto=request.url.scheme,
                            cookies={relay.canvas_cookie(org)},
                            extra=[(CLIENT, request.client.host if request.client else ""),
                                   ("x-forwarded-prefix", f"/o/{org}"), *signed])
    up = client().build_request(request.method, f"http://127.0.0.1:{r['port']}/{path}",
                                params=request.query_params, headers=headers, content=await request.body())
    try:
        resp = await client().send(up, stream=True)
    except httpx.HTTPError:
        return JSONResponse({"error": f"org {org}'s observatory is down"}, status_code=502)
    done = BackgroundTasks()
    done.add_task(resp.aclose)
    out = StreamingResponse(resp.aiter_raw(), status_code=resp.status_code, background=done)
    out.raw_headers = relay.response_headers(resp.headers.raw, org)    # its own canvas cookie, or no Set-Cookie (N1)
    return out


# ?key= must never reach journald in clear (a3 #42085 F2), here as in the backends
from astryx.security import logredact as _logredact  # noqa: E402
_logredact.install()

if DIST.is_dir():
    @app.get("/")
    async def index():
        return FileResponse(DIST / "index.html", headers={"cache-control": "no-store"})
    app.mount("/", StaticFiles(directory=DIST, html=True), name="web")
