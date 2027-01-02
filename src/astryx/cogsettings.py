"""The cog's settings: what its super admin (a cog_admin, cog_grants) sets from the app, without a restart.

A setting is named like the cog .env key it overrides (ASTRYX_COG_SIGNUP, MAIL_SMTP, GOOGLE_CLIENT_ID ...): a row in
the store's `settings` table wins, else the cog .env, else the default below. So a cog that never opened its settings
behaves exactly as its .env says, and the .env can bootstrap them.

OPEN SIGN-UP IS THE SERVER OWNER'S (`HOST`): that one is read from the .env alone, so a cog admin in the app can't turn it
on. That wall is the Linux user: anything with a shell as the front's own user can edit the .env (every agent, on a host
with one user), and nothing watches for it. The front reads the .env once: restart it after a change.
Before opening it, look at GitHub's `tests` run for the commit this server runs (`git rev-parse HEAD` there): its step "one org against another" must be
green. Nobody checks that for you, and nothing stops you opening on a red one: reading it is enough only while a person
sets this, so anything else that comes to set it must check that step itself.

A SECRET (a password, a client secret, a login token) is stored sealed (libsodium SecretBox) under a key derived from
the cog's own signing key, so a read of the table alone opens none of them; the admin's view of one is only whether
it is set and its last four characters, never the value.

ALLOWED EMAILS (`allowed_emails`): with ASTRYX_COG_ALLOWLIST on, only an address the list matches may make a NEW account
(sign-up, Google, an email code). A pattern is one address, `*@domain`, or `*`. Accounts that exist keep signing in.
"""
from __future__ import annotations

import base64
import hashlib
import time

TTL = 5.0       # seconds a loaded copy is trusted: a change in the app applies within this, on every front


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _int(lo: int, hi: int):
    def parse(v) -> int:
        n = int(str(v).strip())
        if not lo <= n <= hi:
            raise ValueError(f"must be between {lo} and {hi}")
        return n
    return parse


# the models a company's agents may default to: exactly options arun's Claude harness offers (claude-agent-sdk's
# supportedModels; each means the newest of its family the installed harness knows: with claude-agent-acp 0.114 /
# sdk 0.3.333, Sonnet 5.5, Opus 5.5, Haiku 5.5; "default" is its recommended one, Sonnet). A name the harness doesn't
# offer leaves every agent unable to wake, and arun's failed warms then fill its memory. Fable is offered by the
# harness too, but only on usage credits, which the shared login has none of.
MODELS = ("sonnet", "opus", "haiku", "default")


def _model(v) -> str:
    s = str(v).strip().lower()
    if s not in MODELS:
        raise ValueError("must be one of " + ", ".join(MODELS))
    return s


def _str(v) -> str:
    s = str(v).strip()
    if len(s) > 4000 or any(c in s for c in "\r\n\0"):
        raise ValueError("must be one line")
    return s


# key: (parse, default, secret)
SPEC: dict[str, tuple] = {
    # playground mode: a sign-up makes its company at once. It lets new companies in and decides nothing about those that
    # exist: they are metered, paused and reached by their owners whatever it says (cog_life.Life.tick, front._mine)
    "ASTRYX_PLAYGROUND": (_bool, False, False),
    # How many companies may be awake is the server's free memory (cog_life.Life.room): one more wakes only while
    # MemAvailable less RESERVE_MB still holds COMPANY_MB, and arun's own cap (its unit's MemoryMax) has room for one
    # warm agent (AGENT_MB). Measured 2026-12-08: a company's services ~270 MB, each warm agent ~570 MB (agents rest
    # when idle, so a quiet company holds only its services). MAX_AWAKE is an optional ceiling on top: 0, none.
    "ASTRYX_PLAYGROUND_MAX_AWAKE": (_int(0, 1000), 0, False),
    "ASTRYX_PLAYGROUND_COMPANY_MB": (_int(100, 100000), 900, False),
    "ASTRYX_PLAYGROUND_AGENT_MB": (_int(100, 100000), 600, False),
    "ASTRYX_PLAYGROUND_RESERVE_MB": (_int(0, 100000), 1024, False),
    "ASTRYX_PLAYGROUND_TOKEN_CAP": (_int(0, 10**12), 2_000_000, False),
    "ASTRYX_PLAYGROUND_IDLE_MIN": (_int(1, 100000), 30, False),
    "ASTRYX_PLAYGROUND_SHUTDOWN_HOURS": (_int(1, 100000), 6, False),
    "ASTRYX_PLAYGROUND_EXPIRE_DAYS": (_int(0, 100000), 7, False),     # 0: never removed
    "ASTRYX_PLAYGROUND_WARM_S": (_int(0, 600), 15, False),
    # the model every company's agents run on, unless an agent's charter names its own (Model:)
    "ASTRYX_DEFAULT_MODEL": (_model, "opus", False),
    # an idle agent's process is let go after this many minutes (0: never); its next message wakes it on its session
    # in seconds. Each warm agent holds ~0.5 GB of arun's memory, so resting agents are what lets companies fit.
    "ASTRYX_AGENT_SLEEP_MIN": (_int(0, 1440), 15, False),
    # sign-up and sign-in
    "ASTRYX_COG_SIGNUP": (_bool, False, False),
    "ASTRYX_COG_SIGNUP_DAILY": (_int(0, 100000), 20, False),
    "ASTRYX_COG_SIGNUP_PER_IP": (_int(0, 100000), 3, False),
    "ASTRYX_COG_ALLOWLIST": (_bool, False, False),
    "ASTRYX_SIGNIN_PASSWORD": (_bool, True, False),
    "ASTRYX_SIGNIN_CODE": (_bool, False, False),
    "ASTRYX_SIGNIN_GOOGLE": (_bool, False, False),
    "GOOGLE_CLIENT_ID": (_str, "", False),
    "GOOGLE_CLIENT_SECRET": (_str, "", True),
    # external connections: the cog's mailbox (src/astryx/mail.py) and the Claude login orgs run on by default
    "MAIL_FROM": (_str, "", False),
    "MAIL_SMTP": (_str, "", False),
    "MAIL_SECURITY": (_str, "", False),
    "MAIL_USER": (_str, "", False),
    "MAIL_PASSWORD": (_str, "", True),
    "CLAUDE_CODE_OAUTH_TOKEN": (_str, "", True),
}
HOST = ("ASTRYX_PLAYGROUND",)
MAIL_KEYS = ("MAIL_FROM", "MAIL_SMTP", "MAIL_SECURITY", "MAIL_USER", "MAIL_PASSWORD")


def seal_key(signer) -> bytes:
    """The settings' SecretBox key: derived from the cog's Ed25519 signing key (nacl SigningKey), one-way."""
    return hashlib.sha256(b"astryx cog settings\0" + bytes(signer.encode())).digest()


def pattern_ok(p: str) -> str | None:
    """The pattern, normalised, or None: `a@b.c`, `*@b.c` or `*`."""
    p = p.strip().lower()
    if p == "*":
        return p
    local, at, domain = p.partition("@")
    if not at or not local or not domain or "." not in domain or len(p) > 254:
        return None
    if any(c.isspace() or c in ',;<>"()\\[]:' for c in p) or "*" in domain or ("*" in local and local != "*"):
        return None
    return p


def matches(patterns, email: str) -> bool:
    e = email.strip().lower()
    dom = e.rpartition("@")[2]
    return any(p == "*" or p == e or p == "*@" + dom for p in patterns)


class Settings:
    """One cog's settings: the env it falls back to, and the store's rows, loaded at most every TTL seconds."""

    def __init__(self, env: dict, key: bytes | None):
        self.env = env
        self._box = None
        if key:
            from nacl.secret import SecretBox
            self._box = SecretBox(key)
        self.rows: dict[str, object] = {}
        self.ignored: set[str] = set()         # HOST keys an older version let the app set
        self.allowed: list[str] = []
        self.loaded = 0.0

    # -------------------------------------------------------------- reading
    async def refresh(self, conn, force: bool = False) -> "Settings":
        if force or time.monotonic() - self.loaded > TTL:
            cur = await conn.execute("SELECT key, value FROM settings")
            rows = dict(await cur.fetchall())
            self.ignored = {k for k in HOST if rows.pop(k, None) is not None}
            self.rows = rows
            cur = await conn.execute("SELECT pattern FROM allowed_emails ORDER BY pattern")
            self.allowed = [r[0] for r in await cur.fetchall()]
            self.loaded = time.monotonic()
        return self

    def _open(self, v):
        if isinstance(v, dict) and "sealed" in v:
            if self._box is None:
                return None
            try:
                return self._box.decrypt(base64.b64decode(v["sealed"])).decode()
            except Exception:  # noqa: BLE001 — a seal this key can't open is no value (the key changed)
                return None
        return v

    def source(self, key: str) -> str:
        if key in self.rows and self._open(self.rows[key]) is not None:
            return "settings"
        return "env" if (self.env.get(key) or "").strip() else "default"

    def get(self, key: str):
        parse, default, _ = SPEC[key]
        if key in self.rows:
            v = self._open(self.rows[key])
            if v is not None:
                try:
                    return parse(v)
                except (TypeError, ValueError):
                    pass
        raw = self.env.get(key)
        if raw is not None and str(raw).strip() != "":
            try:
                return parse(raw)
            except (TypeError, ValueError):
                pass                   # a typo in the .env never lifts a cap: the default
        return default

    def would_be(self, key: str, value):
        """What get(key) would read after put({key: value}) (an invalid value: what it reads now)."""
        parse, default, _ = SPEC[key]
        if value is None:
            raw = self.env.get(key)
            try:
                return parse(raw) if raw is not None and str(raw).strip() != "" else default
            except (TypeError, ValueError):
                return default
        try:
            return parse(value)
        except (TypeError, ValueError):
            return self.get(key)

    def mail(self) -> dict | None:
        """The cog's mailbox as src/astryx/mail.py takes it, or None when it has none."""
        m = {k: self.get(k) for k in MAIL_KEYS}
        m = {k: v for k, v in m.items() if v}
        return m if m.get("MAIL_FROM") and m.get("MAIL_SMTP") else None

    def may_join(self, email: str) -> bool:
        """May this address make a NEW account? Always, unless the allowlist is on and doesn't match it."""
        return not self.get("ASTRYX_COG_ALLOWLIST") or matches(self.allowed, email)

    def view(self) -> dict:
        """What the super admin sees: every setting, its value or (a secret) only whether it is set and its last
        four characters, and where it comes from."""
        out = {}
        for k, (_, default, secret) in SPEC.items():
            v = self.get(k)
            d = {"source": self.source(k)}
            if secret:
                d.update(set=bool(v), hint=(v[-4:] if v and len(v) >= 12 else ""))
            else:
                d["value"] = v
            if k in HOST:
                d.update(host=True, ignored=k in self.ignored)
            out[k] = d
        return {"settings": out, "allowed": list(self.allowed)}

    def unseal(self, v):
        """A stored cell's value (a sealed one opened; None when this key can't open it)."""
        return self._open(v)

    def seal(self, value: str) -> str:
        """A secret as the jsonb its cell holds."""
        import json
        if self._box is None:
            raise ValueError("this cog has no signing key to seal it with")
        return json.dumps({"sealed": base64.b64encode(bytes(self._box.encrypt(str(value).encode()))).decode()})

    # -------------------------------------------------------------- writing
    def _cell(self, key: str, value):
        """The jsonb a value is stored as (a secret: sealed), after its parse validated it."""
        import json
        parse, _, secret = SPEC[key]
        v = parse(value)
        if secret and v:
            return self.seal(v)
        return json.dumps(v)

    async def put(self, conn, changes: dict, uid: int | None) -> dict[str, str]:
        """Apply {key: value | None}; None returns the key to its .env value or default. Every value is validated
        before any is written; the errors by key, or {} when all applied."""
        errors, cells = {}, {}
        for k, v in changes.items():
            if k not in SPEC:
                errors[k] = "unknown setting"
                continue
            if k in HOST:
                errors[k] = "set on the server, in the cog's .env"
                continue
            if v is None:
                cells[k] = None
                continue
            try:
                cells[k] = self._cell(k, v)
            except (TypeError, ValueError) as e:
                errors[k] = str(e) or "invalid"
        if errors:
            return errors
        for k, c in cells.items():
            if c is None:
                await conn.execute("DELETE FROM settings WHERE key = %s", (k,))
            else:
                await conn.execute("INSERT INTO settings (key, value, by_uid) VALUES (%s, %s::jsonb, %s) "
                                   "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, by_uid = EXCLUDED.by_uid, "
                                   "updated = now()", (k, c, uid))
        await self.refresh(conn, force=True)
        return {}

    async def allow(self, conn, pattern: str, uid: int | None, note: str = "") -> str | None:
        p = pattern_ok(pattern)
        if p is None:
            return None
        await conn.execute("INSERT INTO allowed_emails (pattern, note, by_uid) VALUES (%s, %s, %s) "
                           "ON CONFLICT (pattern) DO NOTHING", (p, note[:200], uid))
        await self.refresh(conn, force=True)
        return p

    async def disallow(self, conn, pattern: str) -> bool:
        cur = await conn.execute("DELETE FROM allowed_emails WHERE pattern = %s", (pattern.strip().lower(),))
        await self.refresh(conn, force=True)
        return cur.rowcount > 0
