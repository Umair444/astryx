"""The pooled tenant ticket (plan-12849; docs/design/public-astryx.md, wall 3; schema.sql cog.ticket_tenant).

On the public cog one pooled role serves every row-only org. Each transaction names its org with a ticket the
database verifies: `<tenant>.<backend pid>.<expiry epoch s>.<hmac-sha256 hex>` under the cog's key (ASTRYX_TICKET_KEY,
the same bytes as cog.ticket_key). Only the holder of the key mints one, so raw SQL on the pool can read its own ticket
back but never name another org; the pid binds it to one connection and the expiry to a short window.

    mint(key_hex, tenant, pid, ttl=60) -> str
    await bind(conn, key_hex, tenant)      asyncpg, inside a transaction: SET LOCAL by bind parameter
The tenant comes from the caller's VERIFIED identity (the front's signed session, the gateway's kernel word), never
from a request field.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time

TENANT = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
TTL = 60


def mint(key_hex: str, tenant: str, pid: int, ttl: int = TTL, now: float | None = None) -> str:
    if not TENANT.fullmatch(tenant or ""):
        raise ValueError("not an org key")
    if not isinstance(pid, int) or pid <= 0:
        raise ValueError("not a backend pid")
    exp = int((time.time() if now is None else now) + ttl)
    msg = f"{tenant}.{pid}.{exp}"
    return msg + "." + hmac.new(bytes.fromhex(key_hex), msg.encode(), hashlib.sha256).hexdigest()


async def bind(conn, key_hex: str, tenant: str, ttl: int = TTL) -> None:
    """Name `tenant` for the rest of conn's CURRENT transaction (set_config local; a bind parameter keeps the ticket
    out of pg_stat_activity). Outside a transaction it would last one statement: call it inside one."""
    await conn.execute("SELECT set_config('astryx.ticket', $1, true)", mint(key_hex, tenant, conn.get_server_pid(), ttl))
