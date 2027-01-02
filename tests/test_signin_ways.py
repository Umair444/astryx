#!/usr/bin/env python3
"""The cog's ways in besides a password (observatory/front.py: /auth/methods, /auth/google, /auth/code), on a REAL
front (uvicorn front:app) with its own fixture store, a loopback SMTP sink for the codes and a stand-in for Google's
token and userinfo endpoints (ASTRYX_GOOGLE_API). Settings are written as the super admin would (cogsettings).

  W1 METHODS: all off but the password by default; each turns on by its setting (a code needs a mailbox, Google its
     client id and secret); off, its routes are 404; password off makes /auth/login 404
  W2 CODE, EXISTING: a code is mailed to an account that exists; the right one signs in (one session cookie); sent
     twice at once (a double submit) the second still signs in; a wrong one is 400 {field: code}
  W3 CODE, NEW: sign-up off → 202 and NO mail (the reply says nothing); on, allowlist on and the address not on it → 202,
     no mail; on the list → mailed, and the code makes the account (a random password) and signs it in
  W4 GOOGLE: the start sets a Lax state cookie and redirects to Google with this origin's callback; a callback without
     the state is refused; a verified email of an account signs it in (Strict session cookie); an unverified one is
     refused; a new address off the list is not_allowed and makes no account; on the list it is made
  W5 DISABLED: an account with users.disabled set is refused by every way in, and its live session stops answering
  W6 SUPER ADMIN: /auth/cog/settings is 401 signed out and 403 for an account without the cog grant; the admin reads
     every setting with secrets as set + hint only (never the value) and the Google redirect URI; a bad value is 400
     and writes nothing; every way in off at once is refused; the allowlist adds and removes; the user list shows the
     accounts; disable / enable / sign out work on another account and refuse on one's own
  W7 PLAYGROUND: with playground mode on, a NEW account made by a code gets its company at once (the root tool's
     create, here a stand-in, on the shared login); /auth/org/state answers it to its owner; another account's
     state is its own (none); the super admin's /auth/cog/orgs lists it; signed out, 401
  W8 OFF AGAIN: the company that exists is still its owner's; nobody gets a new one
Exit 0 · 1 · 77 (no database, uvicorn or httpx).
"""
import asyncio
import atexit
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate('test_signin_ways', REPO, deps=('psycopg', 'fastapi', 'httpx', 'uvicorn', 'nacl'), env=False)
from astryx.security.sqlguard import propagate  # noqa: E402
from astryx.security.sqlguard.fixture import gate_db  # noqa: E402
from tests._smtp_sink import SmtpSink  # noqa: E402

PY = sys.executable
ORIGIN = "http://fx-ways.invalid"
HOST = "fx-ways.invalid"
SO = {"sec-fetch-site": "same-origin", "origin": ORIGIN}
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {str(detail)[:300]}"))
    if not ok:
        fails.append(name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPEN = urllib.request.build_opener(NoRedirect)


def call(port, path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"content-type": "application/json", "host": HOST} if body is not None else {"host": HOST}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, data=data, headers={**h, **(headers or {})})
    try:
        with OPEN.open(req, timeout=30) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def cookies(hs, name):
    return [v for v in hs.get_all("set-cookie") or [] if v.startswith(name + "=")]


class FakeGoogle(http.server.BaseHTTPRequestHandler):
    """POST /token: the code IS the token. GET /userinfo: the token names `verified|unverified:<email>`."""
    def log_message(self, *a):
        pass

    def _send(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        q = urllib.parse.parse_qs(self.rfile.read(int(self.headers["content-length"])).decode())
        ok = q.get("client_secret") == ["fx-dummy-google-secret"] and q.get("redirect_uri") == [f"{ORIGIN}/auth/google"]
        self._send({"access_token": q["code"][0]} if ok else {"error": "bad"}, 200 if ok else 400)

    def do_GET(self):
        kind, _, email = self.headers.get("authorization", "")[7:].partition(":")
        self._send({"email": email, "email_verified": kind == "verified", "name": "Fx"})


def main():
    t = Path(tempfile.mkdtemp(prefix="astryx-ways-")).resolve()
    atexit.register(shutil.rmtree, t, True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    procs = []
    atexit.register(lambda: [p.kill() for p in procs if p.poll() is None])
    cog_sql = (REPO / "src" / "astryx" / "sql" / "cog_schema.sql").read_text()
    with gate_db("test_signin_ways", fails, extra=(cog_sql,)) as ds:
        run(t, ds, procs)
    print(f"\n{'ALL PASS' if not fails else f'FAILED ({len(fails)})'}: the ways in")
    return 1 if fails else 0


def run(t, ds, procs):
    import psycopg
    pid = os.getpid()
    sink = SmtpSink()
    g = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGoogle)
    threading.Thread(target=g.serve_forever, daemon=True).start()
    home = t / "cog"
    home.mkdir()
    dotenv = (f"ASTRYX_DSN={ds['url']}\nASTRYX_COG_ORIGINS={ORIGIN}\n"
              f"MAIL_FROM=codes@fx-ways.invalid\nMAIL_SMTP=127.0.0.1:{sink.port}\n")
    (home / ".env").write_text(dotenv)
    regf = t / "cog.json"
    regf.write_text(json.dumps({"orgs": {}}))
    base = {k: os.environ[k] for k in ("PATH", "HOME", "ASTRYX_FIXTURE_ADMIN_DSN") if k in os.environ}
    env = propagate.env_for_child({**base, "ASTRYX_SQLGUARD_ROOT": str(REPO), "ASTRYX_COG_REGISTRY": str(regf)})
    r = subprocess.run([PY, str(REPO / "src" / "astryx" / "cogauth.py"), "init", "--home", str(home), "--id",
                        f"fxways-{pid:08d}"], capture_output=True, text=True, env=env, timeout=120)
    check("cogauth init", r.returncode == 0, r.stderr[-300:])
    regf.write_text(json.dumps({"orgs": {}, "cog": {"id": f"fxways-{pid:08d}", "home": str(home)}}))
    r = subprocess.run([PY, str(REPO / "src" / "astryx" / "cogauth.py"), "user", "add", "old@fx-ways.invalid"],
                       input="fx-dummy-pass-old-0001\n", capture_output=True, text=True, env=env, timeout=120)
    check("an existing account", r.returncode == 0, r.stderr[-300:])

    (t / "tool.py").write_text("import json, sys\nargs = sys.argv[1:]\n"
                               "stdin = sys.stdin.read() if args[0] in ('create', 'login') else ''\n"
                               f"open({str(t / 'tool.log')!r}, 'a').write(json.dumps([args, stdin]) + '\\n')\n")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(64)
    port = s.getsockname()[1]

    def front(playground: bool) -> bool:
        """(Re)start it, the .env saying this of playground mode: it answers."""
        for p in procs:
            p.kill()
            p.wait()
        (home / ".env").write_text(dotenv + f"ASTRYX_PLAYGROUND={int(playground)}\n")
        procs[:] = [subprocess.Popen([PY, "-m", "uvicorn", "front:app", "--fd", str(s.fileno())], pass_fds=(s.fileno(),),
                                     cwd=REPO / "observatory", stdout=subprocess.DEVNULL, stderr=(t / "front.err").open("w"),
                                     env={**env, "ASTRYX_GOOGLE_API": f"http://127.0.0.1:{g.server_address[1]}",
                                          "ASTRYX_ORG_TOOL": f"{PY} {t / 'tool.py'}"})]
        end = time.time() + 60
        while time.time() < end:
            try:
                if call(port, "/auth/methods")[0] == 200:
                    return True
            except OSError:
                time.sleep(0.3)
        check("the front starts", False, (t / "front.err").read_text()[-400:])
        return False
    if not front(playground=False):
        return

    from nacl.signing import SigningKey  # noqa: F401
    from astryx import cogsettings
    from astryx.security import identity

    def put(**kv):
        async def go():
            c = await psycopg.AsyncConnection.connect(ds["dsn"], autocommit=True)
            st = cogsettings.Settings({}, cogsettings.seal_key(identity.load_signer(home)))
            await st.refresh(c, force=True)
            for k, v in kv.items():
                if k == "allow":
                    await st.allow(c, v, None)
                else:
                    assert not await st.put(c, {k: v}, None), k
            await c.close()
        asyncio.run(go())
        time.sleep(cogsettings.TTL + 0.3)

    def q(sql, *args):
        with psycopg.connect(ds["dsn"], autocommit=True) as c:
            cur = c.execute(sql, args)
            return cur.fetchall() if cur.description else []

    code_of = lambda email: ([re.findall(r"\b(\d{6})\b", m[1])[0] for m in sink.mails if m[0] == [email]] or [""])[-1]
    mails_to = lambda email: len([m for m in sink.mails if m[0] == [email]])

    print("W1 METHODS")
    st, _, b = call(port, "/auth/methods")
    check("default: password only", json.loads(b) == {"password": True, "code": False, "google": False, "signup": False,
                                                    "playground": False}, b)
    check("code off: 404", call(port, "/auth/code/send", "POST", {"email": "old@fx-ways.invalid"}, SO)[0] == 404)
    check("google off: 404", call(port, "/auth/google")[0] == 404)
    put(ASTRYX_SIGNIN_CODE=True, ASTRYX_SIGNIN_GOOGLE=True)
    check("google on but no client: still off", json.loads(call(port, "/auth/methods")[2])["google"] is False)
    put(GOOGLE_CLIENT_ID="fx-client.apps", GOOGLE_CLIENT_SECRET="fx-dummy-google-secret")
    m = json.loads(call(port, "/auth/methods")[2])
    check("code and google on", m["code"] and m["google"], m)

    print("W2 CODE, EXISTING ACCOUNT")
    st, _, b = call(port, "/auth/code/send", "POST", {"email": "Old@fx-ways.invalid"}, SO)
    c1 = code_of("old@fx-ways.invalid")
    check("mailed: 202 and six digits", st == 202 and len(c1) == 6, f"{st} {b}")
    st, _, b = call(port, "/auth/code", "POST", {"email": "old@fx-ways.invalid", "code": "000000" if c1 != "000000" else "111111"}, SO)
    check("a wrong code: 400 {field: code}", st == 400 and json.loads(b).get("field") == "code", f"{st} {b}")
    st, hs, _ = call(port, "/auth/code", "POST", {"email": "old@fx-ways.invalid", "code": c1}, SO)
    check("the right one: 200 + one session cookie", st == 200 and len(cookies(hs, "astryx_session")) == 1, st)
    st2, hs2, _ = call(port, "/auth/code", "POST", {"email": "old@fx-ways.invalid", "code": c1}, SO)
    check("the same code again at once (a double submit): signed in too", st2 == 200 and cookies(hs2, "astryx_session"), st2)
    st, _, _ = call(port, "/auth/code", "POST", {"email": "old@fx-ways.invalid", "code": c1}, {"sec-fetch-site": "same-origin"})
    check("no configured Origin: 403", st == 403, st)

    print("W3 CODE, NEW ACCOUNT")
    n = mails_to("new@fx-ways.invalid")
    st, _, b = call(port, "/auth/code/send", "POST", {"email": "new@fx-ways.invalid"}, SO)
    check("sign-up off: 202, nothing mailed", st == 202 and mails_to("new@fx-ways.invalid") == n, f"{st} {b}")
    put(ASTRYX_COG_SIGNUP=True, ASTRYX_COG_ALLOWLIST=True)
    st, _, b = call(port, "/auth/code/send", "POST", {"email": "new@fx-ways.invalid"}, SO)
    check("on, but not on the list: 202, nothing mailed", st == 202 and mails_to("new@fx-ways.invalid") == n, f"{st} {b}")
    put(allow="*@fx-ways.invalid")
    st, _, _ = call(port, "/auth/code/send", "POST", {"email": "new@fx-ways.invalid"}, SO)
    c2 = code_of("new@fx-ways.invalid")
    check("on the list: mailed", st == 202 and len(c2) == 6, st)
    st, hs, b = call(port, "/auth/code", "POST", {"email": "new@fx-ways.invalid", "code": c2}, SO)
    row = q("SELECT pw LIKE '$argon2id$%%' FROM users WHERE email = 'new@fx-ways.invalid'")
    check("the code made the account (a real hash) and signed it in", st == 200 and row == [(True,)]
          and cookies(hs, "astryx_session"), f"{st} {b} {row}")
    sess_new = cookies(hs, "astryx_session")[0].split(";")[0] if cookies(hs, "astryx_session") else ""

    print("W4 GOOGLE")
    st, hs, _ = call(port, "/auth/google")
    loc = hs.get("location", "")
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
    state_c = cookies(hs, "astryx_oauth")
    check("start: 302 to Google, this origin's callback, a Lax state cookie", st == 302 and loc.startswith(
          "https://accounts.google.com/") and qs.get("redirect_uri") == [f"{ORIGIN}/auth/google"]
          and state_c and "samesite=lax" in state_c[0].lower(), f"{st} {loc[:80]} {state_c}")
    state = qs["state"][0]
    jar = {"cookie": f"astryx_oauth={state}"}

    def back(code, with_state=True):
        return call(port, f"/auth/google?code={urllib.parse.quote(code)}&state={state}",
                    headers=jar if with_state else {})
    st, hs, b = back("verified:old@fx-ways.invalid", with_state=False)
    check("no state cookie: refused, no session", "google_failed" in b and not cookies(hs, "astryx_session"), b[:120])
    st, hs, b = back("verified:Old@fx-ways.invalid")
    sc = cookies(hs, "astryx_session")
    check("an account's verified email: signed in (Strict cookie), sent on to /", st == 200 and sc
          and "samesite=strict" in sc[0].lower() and 'replace("/")' in b, f"{st} {sc} {b[:120]}")
    st, hs, b = back("unverified:old@fx-ways.invalid")
    check("an unverified email: refused", "unverified" in b and not cookies(hs, "astryx_session"), b[:120])
    st, hs, b = back("verified:out@elsewhere.invalid")
    check("a new address off the list: not_allowed, no account", "not_allowed" in b and not q(
          "SELECT 1 FROM users WHERE email = 'out@elsewhere.invalid'"), b[:120])
    st, hs, b = back("verified:fresh@fx-ways.invalid")
    check("a new address on the list: made and signed in", cookies(hs, "astryx_session") and q(
          "SELECT 1 FROM users WHERE email = 'fresh@fx-ways.invalid'"), b[:120])
    sess_fresh = cookies(hs, "astryx_session")[0].split(";")[0] if cookies(hs, "astryx_session") else ""

    print("W6 SUPER ADMIN")
    r = subprocess.run([PY, str(REPO / "src" / "astryx" / "cogauth.py"), "cog-admin", "old@fx-ways.invalid"],
                       capture_output=True, text=True, env=env, timeout=120)
    st, hs, _ = call(port, "/auth/login", "POST", {"email": "old@fx-ways.invalid", "password": "fx-dummy-pass-old-0001"}, SO)
    boss = {"cookie": cookies(hs, "astryx_session")[0].split(";")[0], **SO}
    newbie = {"cookie": sess_new, **SO}
    check("signed out: 401", call(port, "/auth/cog/settings", headers=SO)[0] == 401)
    check("an account without the grant: 403", call(port, "/auth/cog/settings", headers=newbie)[0] == 403)
    st, _, b = call(port, "/auth/cog/settings", headers=boss)
    v = json.loads(b) if st == 200 else {}
    check("the admin reads them: secrets as set + hint, never the value", st == 200 and r.returncode == 0
          and v["settings"]["GOOGLE_CLIENT_SECRET"] == {"source": "settings", "set": True, "hint": "cret"}
          and "fx-dummy-google-secret" not in b and v["redirect_uris"] == [f"{ORIGIN}/auth/google"], b[:300])
    st, _, b = call(port, "/auth/cog/settings", "PUT", {"ASTRYX_PLAYGROUND_IDLE_MIN": 0, "ASTRYX_PLAYGROUND_MAX_AWAKE": 3}, boss)
    check("a bad value: 400, nothing written", st == 400 and "ASTRYX_PLAYGROUND_IDLE_MIN" in json.loads(b)["errors"]
          and not q("SELECT 1 FROM settings WHERE key = 'ASTRYX_PLAYGROUND_MAX_AWAKE'"), b)
    st, _, b = call(port, "/auth/cog/settings", "PUT", {"ASTRYX_PLAYGROUND": True}, boss)
    check("opening sign-up is not an admin's: 400, it says where", st == 400 and "on the server" in b, b)
    st, _, b = call(port, "/auth/cog/settings", "PUT", {"ASTRYX_SIGNIN_PASSWORD": False, "ASTRYX_SIGNIN_CODE": False,
                                                        "ASTRYX_SIGNIN_GOOGLE": False}, boss)
    check("every way in off: refused", st == 400 and "keep at least one" in b, b)
    st, _, b = call(port, "/auth/cog/settings", "PUT", {"ASTRYX_PLAYGROUND_IDLE_MIN": 45}, boss)
    check("a good value: saved", st == 200 and json.loads(b)["settings"]["ASTRYX_PLAYGROUND_IDLE_MIN"]["value"] == 45, b[:200])
    st, _, b = call(port, "/auth/cog/allowed", "POST", {"pattern": "Someone@Else.test"}, boss)
    check("allow an address", st == 200 and "someone@else.test" in json.loads(b)["allowed"], b)
    check("a bad pattern: 400", call(port, "/auth/cog/allowed", "POST", {"pattern": "nope"}, boss)[0] == 400)
    st, _, b = call(port, "/auth/cog/allowed/remove", "POST", {"pattern": "someone@else.test"}, boss)
    check("remove it", st == 200 and "someone@else.test" not in json.loads(b)["allowed"], b)
    st, _, b = call(port, "/auth/cog/users", headers=boss)
    us = {u["email"]: u for u in json.loads(b)["users"]} if st == 200 else {}
    check("the user list", us.get("old@fx-ways.invalid", {}).get("cog_admin") is True and "new@fx-ways.invalid" in us, b[:200])
    nid, bid = us["new@fx-ways.invalid"]["id"], us["old@fx-ways.invalid"]["id"]
    check("disabling oneself: 409", call(port, f"/auth/cog/users/{bid}/disable", "POST", {}, boss)[0] == 409)
    st, _, _ = call(port, f"/auth/cog/users/{nid}/disable", "POST", {}, boss)
    check("disable another: its session stops", st == 200 and call(port, "/auth/me", headers=newbie)[0] == 401)
    call(port, f"/auth/cog/users/{nid}/enable", "POST", {}, boss)
    check("enable: it answers again", call(port, "/auth/me", headers=newbie)[0] == 200)
    call(port, f"/auth/cog/users/{nid}/signout", "POST", {}, boss)
    check("sign out everywhere: it stops", call(port, "/auth/me", headers=newbie)[0] == 401)

    print("W7 PLAYGROUND")
    if not front(playground=True):
        return
    put(CLAUDE_CODE_OAUTH_TOKEN="sk-ant-oat01-" + "f" * 40, ASTRYX_SIGNIN_PASSWORD=True)
    call(port, "/auth/code/send", "POST", {"email": "play@fx-ways.invalid"}, SO)
    st, hs, b = call(port, "/auth/code", "POST", {"email": "play@fx-ways.invalid", "code": code_of("play@fx-ways.invalid")}, SO)
    play = {"cookie": cookies(hs, "astryx_session")[0].split(";")[0], **SO} if cookies(hs, "astryx_session") else SO
    time.sleep(1.5)
    life = q("SELECT l.key, l.state, l.login FROM org_life l JOIN users u ON u.id = l.uid WHERE u.email = 'play@fx-ways.invalid'")
    log = [json.loads(x) for x in (t / "tool.log").read_text().splitlines()] if (t / "tool.log").exists() else []
    check("a new account gets its company at once (create on the shared login), running", st == 200 and len(life) == 1
          and life[0][1:] == ("running", "shared") and log and log[0][0][:2] == ["create", life[0][0]]
          and log[0][1] == "sk-ant-oat01-" + "f" * 40, f"{st} {life} {log[:1]}")
    st, _, b = call(port, "/auth/org/state", headers=play)
    check("/auth/org/state: its owner sees it", st == 200 and life and json.loads(b).get("key") == life[0][0], f"{st} {b[:200]}")
    st, _, b = call(port, "/auth/org/state", headers=boss)
    check("another account: none of its own", st == 200 and json.loads(b).get("state") == "none", b[:200])
    st, _, b = call(port, "/auth/cog/orgs", headers=boss)
    check("the super admin's list has it", st == 200 and any(o["email"] == "play@fx-ways.invalid" for o in json.loads(b)["orgs"]), b[:200])
    check("signed out: 401", call(port, "/auth/org/state", headers=SO)[0] == 401)

    print("W5 DISABLED")
    sess = sess_fresh
    check("its session answers /auth/me", call(port, "/auth/me", headers={"cookie": sess, **SO})[0] == 200)
    q("UPDATE users SET disabled = now() WHERE email = 'fresh@fx-ways.invalid'")
    check("disabled: the live session stops answering", call(port, "/auth/me", headers={"cookie": sess, **SO})[0] == 401)
    st, hs, b = back("verified:fresh@fx-ways.invalid")
    check("disabled: Google refuses", "disabled" in b and not cookies(hs, "astryx_session"), b[:120])
    call(port, "/auth/code/send", "POST", {"email": "fresh@fx-ways.invalid"}, SO)
    check("disabled: no code is mailed", mails_to("fresh@fx-ways.invalid") == 0)
    put(ASTRYX_SIGNIN_PASSWORD=False)
    check("password off: /auth/login 404", call(port, "/auth/login", "POST", {"email": "old@fx-ways.invalid",
          "password": "fx-dummy-pass-old-0001"}, SO)[0] == 404)

    print("W8 PLAYGROUND OFF AGAIN")
    if not front(playground=False):
        return
    st, _, b = call(port, "/auth/org/state", headers=play)
    check("a company that exists is still its owner's", st == 200 and json.loads(b).get("key") == life[0][0], f"{st} {b[:200]}")
    check("nobody gets a new one", [call(port, f"/auth/org/{x}", m, d, boss)[0] for x, m, d in
                                    (("state", "GET", None), ("create", "POST", {}))] == [404, 404])
    q("UPDATE org_life SET state = 'failed' WHERE key = %s", life[0][0])
    n = len((t / "tool.log").read_text().splitlines())
    st, _, b = call(port, "/auth/org/create", "POST", {}, play)
    check("one whose making failed isn't made anew either", st == 404 and q("SELECT key, state FROM org_life") == [(life[0][0], "failed")]
          and len((t / "tool.log").read_text().splitlines()) == n, f"{st} {b}")


if __name__ == "__main__":
    sys.exit(main())
