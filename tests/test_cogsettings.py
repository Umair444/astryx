#!/usr/bin/env python3
"""The cog's settings (src/astryx/cogsettings.py) on a REAL store (a fixture database with cog_schema.sql):

  S1 FALLBACK: a key with no row reads the .env, else its default; a typo in the .env never lifts a cap (the default)
  S2 OVERRIDE: a row wins over the .env; None returns the key to the .env; an invalid value or unknown key is refused and
     NOTHING of that batch is written
  S3 SECRETS: a secret is stored sealed (the row holds no plain value); it reads back through the same key; another
     cog's key opens nothing (falls back); the admin view shows only set + the last four, never the value
  S4 ALLOWLIST: patterns are normalised (address, *@domain, *); bad ones refused; with ASTRYX_COG_ALLOWLIST off anyone
     may join, on only a match
  S7 HOST: open sign-up is the .env's alone: the app's write is refused, an old row is ignored and said
  S5 MAIL: the mailbox dict exists only with MAIL_FROM and MAIL_SMTP, from rows or the .env
Exit 0 · 1 · 77 (no database).
"""
import asyncio
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate('test_cogsettings', REPO, deps=('psycopg', 'nacl'), env=False)
from astryx.security.sqlguard.fixture import gate_db  # noqa: E402
from astryx import cogsettings  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {detail}"))
    if not ok:
        fails.append(name)


async def run(dsn: str):
    import psycopg
    from nacl.signing import SigningKey
    conn = await psycopg.AsyncConnection.connect(dsn, autocommit=True)
    key = cogsettings.seal_key(SigningKey.generate())
    env = {"ASTRYX_COG_SIGNUP_DAILY": "40", "ASTRYX_COG_SIGNUP_PER_IP": "lots", "MAIL_FROM": "a@x.test"}
    s = await cogsettings.Settings(env, key).refresh(conn, force=True)

    print("S1 FALLBACK")
    check("the .env's value", s.get("ASTRYX_COG_SIGNUP_DAILY") == 40, s.get("ASTRYX_COG_SIGNUP_DAILY"))
    check("a typo in the .env reads the default", s.get("ASTRYX_COG_SIGNUP_PER_IP") == 3)
    check("no row, no .env: the default", s.get("ASTRYX_PLAYGROUND") is False and s.get("ASTRYX_SIGNIN_PASSWORD") is True)

    print("S2 OVERRIDE")
    err = await s.put(conn, {"ASTRYX_COG_SIGNUP_DAILY": 5, "ASTRYX_SIGNIN_CODE": "on"}, None)
    check("a row wins", not err and s.get("ASTRYX_COG_SIGNUP_DAILY") == 5 and s.get("ASTRYX_SIGNIN_CODE") is True, err)
    err = await s.put(conn, {"ASTRYX_COG_SIGNUP_DAILY": -1, "ASTRYX_PLAYGROUND_IDLE_MIN": 9}, None)
    check("an invalid value refuses the batch", "ASTRYX_COG_SIGNUP_DAILY" in err
          and s.get("ASTRYX_PLAYGROUND_IDLE_MIN") == 30, f"{err} {s.get('ASTRYX_PLAYGROUND_IDLE_MIN')}")
    err = await s.put(conn, {"NOPE": 1}, None)
    check("an unknown key is refused", err == {"NOPE": "unknown setting"}, err)
    await s.put(conn, {"ASTRYX_COG_SIGNUP_DAILY": None}, None)
    check("None returns it to the .env", s.get("ASTRYX_COG_SIGNUP_DAILY") == 40 and s.source("ASTRYX_COG_SIGNUP_DAILY") == "env")
    check("None for a key with no row: nothing to do", await s.put(conn, {"ASTRYX_COG_SIGNUP_DAILY": None}, None) == {})

    print("S3 SECRETS")
    secret = "fx-dummy-client-secret-1234"
    await s.put(conn, {"GOOGLE_CLIENT_SECRET": secret}, None)
    cur = await conn.execute("SELECT value::text FROM settings WHERE key = 'GOOGLE_CLIENT_SECRET'")
    raw = (await cur.fetchone())[0]
    check("stored sealed, never plain", secret not in raw and "sealed" in json.loads(raw), raw[:40])
    check("reads back", s.get("GOOGLE_CLIENT_SECRET") == secret)
    other = await cogsettings.Settings({}, cogsettings.seal_key(SigningKey.generate())).refresh(conn, force=True)
    check("another cog's key opens nothing", other.get("GOOGLE_CLIENT_SECRET") == "")
    v = s.view()
    check("the view shows set + last four only", v["settings"]["GOOGLE_CLIENT_SECRET"] == {"source": "settings", "set": True,
          "hint": "1234"} and secret not in json.dumps(v), v["settings"]["GOOGLE_CLIENT_SECRET"])

    print("S4 ALLOWLIST")
    check("patterns normalise", [cogsettings.pattern_ok(p) for p in ("A@X.io ", "*@x.io", "*", "a@b", "x*@y.io", "a,b@c.io")]
          == ["a@x.io", "*@x.io", "*", None, None, None])
    check("off: anyone may join", s.may_join("who@ever.test"))
    await s.put(conn, {"ASTRYX_COG_ALLOWLIST": True}, None)
    check("on, empty list: nobody", not s.may_join("who@ever.test"))
    await s.allow(conn, "Boss@Co.test", None)
    await s.allow(conn, "*@team.test", None)
    check("an address and a domain match", s.may_join("boss@co.test") and s.may_join("x@team.test")
          and not s.may_join("boss@co.test.evil") and not s.may_join("x@sub.team.test"))
    check("removed: no longer", await s.disallow(conn, "boss@co.test") and not s.may_join("boss@co.test"))

    print("S5 MAIL")
    check("no SMTP: no mailbox", s.mail() is None)
    await s.put(conn, {"MAIL_SMTP": "smtp.x.test:465", "MAIL_PASSWORD": "fx-dummy-mail-pass"}, None)
    m = s.mail()
    check("FROM (.env) + SMTP (row): a mailbox, its password unsealed", m == {"MAIL_FROM": "a@x.test",
          "MAIL_SMTP": "smtp.x.test:465", "MAIL_PASSWORD": "fx-dummy-mail-pass"}, m and sorted(m))

    print("S6 DEFAULT MODEL")
    check("no row: opus", s.get("ASTRYX_DEFAULT_MODEL") == "opus")
    errs = await s.put(conn, {"ASTRYX_DEFAULT_MODEL": "claude-sonnet-5-5"}, None)
    check("a name the harness may not offer is refused (it would leave every agent asleep)",
          bool(errs and "ASTRYX_DEFAULT_MODEL" in errs), errs)
    errs = await s.put(conn, {"ASTRYX_DEFAULT_MODEL": "fable"}, None)
    check("fable is refused (usage credits only)", bool(errs and "ASTRYX_DEFAULT_MODEL" in errs), errs)
    await s.put(conn, {"ASTRYX_DEFAULT_MODEL": "Sonnet"}, None)
    await s.refresh(conn, force=True)
    check("a harness option is kept, lower-cased", s.get("ASTRYX_DEFAULT_MODEL") == "sonnet", s.get("ASTRYX_DEFAULT_MODEL"))

    print("S7 THE SERVER OWNER'S")
    err = await s.put(conn, {"ASTRYX_PLAYGROUND": True, "ASTRYX_COG_SIGNUP_DAILY": 7}, None)
    check("the app can't open sign-up, nor write anything beside it", list(err) == ["ASTRYX_PLAYGROUND"]
          and s.get("ASTRYX_COG_SIGNUP_DAILY") == 40, err)
    await conn.execute("INSERT INTO settings (key, value) VALUES ('ASTRYX_PLAYGROUND', 'true')")
    await s.refresh(conn, force=True)
    v = s.view()["settings"]["ASTRYX_PLAYGROUND"]
    check("a row an older version wrote counts for nothing, and the view says so", s.get("ASTRYX_PLAYGROUND") is False
          and v == {"source": "default", "value": False, "host": True, "ignored": True}, v)
    on = await cogsettings.Settings({"ASTRYX_PLAYGROUND": "1"}, key).refresh(conn, force=True)
    check("the .env opens it", on.get("ASTRYX_PLAYGROUND") is True)
    await conn.close()


def main() -> int:
    cog_sql = (REPO / "src" / "astryx" / "sql" / "cog_schema.sql").read_text()
    with gate_db("test_cogsettings", fails, extra=(cog_sql,)) as d:
        asyncio.run(run(d["dsn"]))
    print(f"\n{'FAILED (%d)' % len(fails) if fails else 'OK'}: the cog's settings")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
