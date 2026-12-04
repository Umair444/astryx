#!/usr/bin/env python3
"""One-off: carry the old astryx-playground web app's state into the cog itself (settings, allowlist, super admins,
companies), so the playground app can be retired. Idempotent; prints what it did, never a secret.

    sudo -u astryx venv/bin/python devtools/cog/migrate_playground.py /home/astryx/astryx-playground/.env [--apply]

Without --apply it only says what it would do. It reads:
  - the playground's .env: GOOGLE_CLIENT_ID/SECRET, RESEND_API_KEY + PLAYGROUND_MAIL_FROM (Resend's SMTP), the shared
    CLAUDE_CODE_OAUTH_TOKEN, PLAYGROUND_ALLOWED, PLAYGROUND_ADMINS, PLAYGROUND_TOKEN_CAP/IDLE_MIN/... and its database
    (PLAYGROUND_PG_PASSWORD → playground@127.0.0.1:5433/playground), and PLAYGROUND_SECRET to open owners' own logins
and writes, in the cog's store: settings (secrets sealed), allowed_emails (EXACTLY the playground's list, never wider),
cog_grants for its admins, an org_life row per company that still exists (its owner's own Claude login re-sealed),
users.disabled; and ASTRYX_ARUN_DSN into the cog .env (arun's database, same server and role).
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from astryx import cogauth, cogsettings, config, orgs  # noqa: E402
from astryx.security import identity  # noqa: E402

MAP = {"PLAYGROUND_TOKEN_CAP": "ASTRYX_PLAYGROUND_TOKEN_CAP", "PLAYGROUND_MAX_RUNNING": "ASTRYX_PLAYGROUND_MAX_AWAKE",
       "PLAYGROUND_IDLE_MIN": "ASTRYX_PLAYGROUND_IDLE_MIN", "PLAYGROUND_SHUTDOWN_HOURS": "ASTRYX_PLAYGROUND_SHUTDOWN_HOURS",
       "PLAYGROUND_EXPIRE_DAYS": "ASTRYX_PLAYGROUND_EXPIRE_DAYS", "PLAYGROUND_WARM_S": "ASTRYX_PLAYGROUND_WARM_S"}


def handles(v: str) -> list[str]:
    """The email addresses a PLAYGROUND_ALLOWED / _ADMINS list names (email:x, google:x; github: has no address)."""
    out = []
    for item in (v or "").replace("\n", ",").split(","):
        prov, _, h = item.strip().partition(":")
        h = h.strip().lower()
        if prov in ("email", "google") and h and h not in out:
            out.append("*" if h == "*" else h)
    return out


def main(argv: list[str]) -> int:
    import psycopg
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    apply = "--apply" in argv
    pg = config.read_env(Path(argv[1]))
    c = orgs.cog()
    if not c:
        print("migrate: this host has no cog", file=sys.stderr)
        return 1
    home = Path(c["home"])
    st = cogsettings.Settings({}, cogsettings.seal_key(identity.load_signer(home)))
    store = psycopg.connect(config.dsn(home / ".env", env_first=False), autocommit=False)
    st.refresh_sync(store)
    pdsn = f"postgresql://playground:{pg['PLAYGROUND_PG_PASSWORD']}@127.0.0.1:5433/playground"
    old = psycopg.connect(pdsn)
    say = print

    # 1. settings
    want: dict[str, object] = {"ASTRYX_PLAYGROUND": True, "ASTRYX_COG_SIGNUP": True, "ASTRYX_COG_ALLOWLIST": True}
    if pg.get("GOOGLE_CLIENT_ID") and pg.get("GOOGLE_CLIENT_SECRET"):
        want.update(GOOGLE_CLIENT_ID=pg["GOOGLE_CLIENT_ID"], GOOGLE_CLIENT_SECRET=pg["GOOGLE_CLIENT_SECRET"],
                    ASTRYX_SIGNIN_GOOGLE=True)
    if pg.get("RESEND_API_KEY"):
        from email.utils import parseaddr      # mail.py wants the bare address (it adds a display name itself)
        sender = parseaddr(pg.get("PLAYGROUND_MAIL_FROM") or "")[1] or "onboarding@resend.dev"
        want.update(MAIL_SMTP="smtp.resend.com:465", MAIL_USER="resend", MAIL_PASSWORD=pg["RESEND_API_KEY"],
                    MAIL_FROM=sender, ASTRYX_SIGNIN_CODE=True)
    if pg.get("CLAUDE_CODE_OAUTH_TOKEN"):
        want["CLAUDE_CODE_OAUTH_TOKEN"] = pg["CLAUDE_CODE_OAUTH_TOKEN"]
    for src, dst in MAP.items():
        if pg.get(src):
            want[dst] = pg[src]
    say("settings: " + ", ".join(sorted(want)))
    for k, v in want.items():
        cell = st._cell(k, v)
        if apply:
            store.execute("INSERT INTO settings (key, value) VALUES (%s, %s::jsonb) ON CONFLICT (key) DO UPDATE SET "
                          "value = EXCLUDED.value, updated = now()", (k, cell))

    # 2. the allowlist: exactly the playground's
    allowed = handles(pg.get("PLAYGROUND_ALLOWED", ""))
    say(f"allowed emails: {len(allowed)}")
    for p in allowed:
        ok = cogsettings.pattern_ok(p)
        if ok and apply:
            store.execute("INSERT INTO allowed_emails (pattern, note) VALUES (%s, 'from the playground') "
                          "ON CONFLICT DO NOTHING", (ok,))

    # 3. super admins
    for e in handles(pg.get("PLAYGROUND_ADMINS", "")):
        uid = cogauth.uid_of(store, e)
        say(f"super admin: {'an account' if uid else 'NO account yet (grant later)'}")
        if uid and apply:
            store.execute("INSERT INTO cog_grants (uid, role) VALUES (%s, 'cog_admin') ON CONFLICT DO NOTHING", (uid,))

    # 4. companies
    from nacl.secret import SecretBox
    box = None
    raw = pg.get("PLAYGROUND_SECRET") or ""
    for decode in (bytes.fromhex, base64.b64decode):          # server-update.sh wrote it as hex; seal.py read base64
        try:
            k = decode(raw)
            if len(k) == 32:
                box = SecretBox(k)
                break
        except ValueError:
            continue
    reg = json.loads(orgs.path().read_text()).get("orgs", {})
    rows = old.execute(
        "SELECT s.id, s.state, s.stop_reason, s.created_at, coalesce(s.last_seen, s.last_active, s.created_at), "
        "s.boot_at, s.boot_kind, coalesce(s.tokens, 0), coalesce(s.own_tokens, 0), s.login, u.id, u.email, "
        "u.token_cap, u.login_sealed, u.disabled FROM sandboxes s JOIN users u ON u.id = s.user_id "
        "WHERE s.state <> 'deleted'").fetchall()
    for (key, state, why, created, seen, boot_at, boot_kind, tokens, own_tokens, login, puid, email, cap, sealed,
         disabled) in rows:
        if key not in reg:
            say(f"company {key}: not in the registry, skipped")
            continue
        acct = (email or "").strip().lower() or f"u{puid}@astryx.hivors.com"
        uid = cogauth.uid_of(store, acct)
        if uid is None:
            say(f"company {key}: its owner has no cog account, skipped")
            continue
        name = config.read_env(Path(reg[key]["home"]) / ".env").get("ASTRYX_ORG") or key
        own = None
        if sealed and box:
            try:
                own = st.seal(box.decrypt(bytes(sealed)).decode())
            except Exception:  # noqa: BLE001 — sealed under another secret: as good as none
                own = None
        say(f"company {key}: {state}, {'own login' if own else 'shared login'}")
        if apply:
            store.execute(
                "INSERT INTO org_life (key, uid, name, state, stop_reason, created, last_seen, boot_at, boot_kind, tokens, "
                "own_tokens, token_cap, login, own_login) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb) "
                "ON CONFLICT (key) DO NOTHING",
                (key, uid, name, state if state in ("running", "paused", "stopped") else "stopped", why, created, seen,
                 boot_at, boot_kind if boot_kind in ("fresh", "resume") else None, tokens, own_tokens, cap,
                 "own" if own and login == "own" else "shared", own))
            if disabled:
                store.execute("UPDATE users SET disabled = coalesce(disabled, now()) WHERE id = %s", (uid,))

    # 5. arun's database for the lifecycle (the same server and role as the playground's)
    arun = pdsn.rsplit("/", 1)[0] + "/arun"
    have = config.read_env(home / ".env").get("ASTRYX_ARUN_DSN")
    say(f"ASTRYX_ARUN_DSN: {'already set' if have else 'to be set in the cog .env'}")
    if apply and not have:
        config.set_env("ASTRYX_ARUN_DSN", arun, home / ".env")

    if apply:
        store.commit()
        say("applied")
    else:
        store.rollback()
        say("dry run: nothing written (add --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
