#!/usr/bin/env python3
"""plan-12849, wall 3 (docs/design/public-astryx.md): the public cog's ONE pooled role, each transaction naming its org
with a signed ticket (schema.sql cog.ticket_tenant; src/astryx/security/ticket.py). Two ROW-ONLY orgs `p` and `q`
(cog_roles.ensure_tenant: no login role) on a fixture provisioned by devtools/cog_roles.py, each seeded with steps rows
whose text says `leak_<org>`; then, connected AS THE POOL:

  T1 no ticket          sees no row, of any org (fail closed)
  T2 p's ticket         sees p's rows and none of q's; an INSERT naming no tenant lands as p; one naming q is refused
  T3 forged             a ticket with a wrong MAC, another org's name under p's MAC, garbage: nothing
  T4 copied             p's ticket minted for ANOTHER backend pid, set here: nothing (a ticket is one connection's)
  T5 expired            a ticket past its expiry: nothing
  T6 unknown org        a well-signed ticket naming an org cog.orgs doesn't hold: nothing
  T7 the key            the pool can't read cog.ticket_key, can't SET ROLE to an org group, can't CREATE in store
  T8 org roles          an org's own login role (a, b) is untouched: still maps by role, and a ticket it sets for p
                        changes nothing (the role wins)
  T9 A forges B's       the launch switch's hostile arm (public-astryx.md): org a's own role can't read cog.ticket_key,
                        and a ticket for p that a signs under any key it can make (a guess, a's own password) reads
                        nothing on the pool. Red here = the public cog launches in approval mode
Exit 0 · 1 · 77 (no database, or a provisioner that can't make roles).
"""
import os
import secrets
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_pool_ticket", REPO, deps=("psycopg",), env=False)

import psycopg  # noqa: E402

from tests import _rls_fixture as F  # noqa: E402
from devtools import cog_roles as cr  # noqa: E402
from astryx.security import ticket  # noqa: E402
from astryx.security.sqlguard.fixture import FixtureUnavailable  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def seen(conn, t: str | None) -> list:
    """The leak_ texts this connection reads inside ONE transaction that set ticket t (None: no ticket)."""
    with conn.transaction():
        if t is not None:
            conn.execute("SELECT set_config('astryx.ticket', %s, true)", (t,))
        return sorted(r[0] for r in conn.execute("SELECT DISTINCT content FROM steps WHERE content LIKE 'leak_%'"))


def main() -> int:
    try:
        ctx = F.provisioned(keys=("a", "b"))
        fx, adm, names, orgs = ctx.__enter__()
    except FixtureUnavailable as e:
        print(f"SKIP: {e}")
        return 77
    try:
        if adm.execute("SELECT to_regprocedure('cog.hmac(bytea,bytea,text)')").fetchone()[0] is None:
            check("pgcrypto is in schema cog (the verifier's MAC)", False, "cog.hmac missing")
            return 1
        for k in ("p", "q"):
            cr.ensure_tenant(adm, k)
        key = cr.ticket_key(adm)
        pw = secrets.token_urlsafe(18)
        cr.password(adm, names.pool, pw)
        adm.execute(f'ALTER ROLE "{names.pool}" LOGIN')     # as the change that adds the first minter will (KINDS says NOLOGIN)
        for k in ("p", "q", "a", "b"):
            adm.execute("INSERT INTO steps (agent, kind, content, tenant) VALUES ('seed', 'probe', %s, %s)", (f"leak_{k}", k))
        pool = psycopg.connect(cr.role_dsn(fx["dsn"], names.pool, pw))
        pid = pool.info.backend_pid

        print("T1 no ticket")
        check("the pool with no ticket sees no row of any org", seen(pool, None) == [], seen(pool, None))

        print("T2 a valid ticket")
        got = seen(pool, ticket.mint(key, "p", pid))
        check("p's ticket reads p's rows and no one else's", got == ["leak_p"], got)
        with pool.transaction():
            pool.execute("SELECT set_config('astryx.ticket', %s, true)", (ticket.mint(key, "p", pid),))
            pool.execute("INSERT INTO steps (agent, kind, content) VALUES ('seed', 'probe', 'mine_p')")
        landed = adm.execute("SELECT tenant FROM steps WHERE content = 'mine_p'").fetchall()
        check("an INSERT naming no tenant lands as the ticket's org", landed == [("p",)], landed)
        refused = False
        try:
            with pool.transaction():
                pool.execute("SELECT set_config('astryx.ticket', %s, true)", (ticket.mint(key, "p", pid),))
                pool.execute("INSERT INTO steps (agent, kind, content, tenant) VALUES ('seed', 'probe', 'into_q', 'q')")
        except psycopg.Error:
            refused = True
        check("an INSERT naming another org is refused (WITH CHECK)", refused)

        print("T3 forged")
        good = ticket.mint(key, "p", pid)
        body, mac = good.rsplit(".", 1)
        bad_mac = body + "." + ("0" if mac[0] != "0" else "1") + mac[1:]
        check("a wrong MAC reads nothing", seen(pool, bad_mac) == [])
        check("q's name under p's MAC reads nothing", seen(pool, "q" + body[1:] + "." + mac) == [])
        check("garbage reads nothing", seen(pool, "q") == [] and seen(pool, "q.1.2.3.4") == [])

        print("T4 copied")
        check("p's ticket for ANOTHER backend pid reads nothing here", seen(pool, ticket.mint(key, "p", pid + 1)) == [])

        print("T5 expired")
        check("an expired ticket reads nothing", seen(pool, ticket.mint(key, "p", pid, ttl=-5)) == [])

        print("T6 unknown org")
        check("a well-signed ticket for an org cog.orgs lacks reads nothing", seen(pool, ticket.mint(key, "zz", pid)) == [])

        print("T7 the key and the walls around it")
        pool.autocommit = True
        d, why = F.denied(pool, "SELECT key FROM cog.ticket_key")
        check("the pool can't read cog.ticket_key", d, why)
        d, why = F.denied(pool, f'SET ROLE "{names.org}"')
        check("the pool can't SET ROLE to the org group", d, why)
        d, why = F.denied(pool, "CREATE TABLE store.p__x (i int)")
        check("the pool can't CREATE in the shared store", d, why)
        pool.autocommit = False

        print("T8 an org's own role")
        with orgs["a"].connect() as ca:
            with ca.transaction():
                ca.execute("SELECT set_config('astryx.ticket', %s, true)", (ticket.mint(key, "p", ca.info.backend_pid),))
                got = sorted(r[0] for r in ca.execute("SELECT DISTINCT content FROM steps WHERE content LIKE 'leak_%'"))
        check("org a's role still reads only a's rows, a ticket for p changes nothing", got == ["leak_a"], got)

        print("T9 org a forges a ticket for p")
        with orgs["a"].connect() as ca:
            d, why = F.denied(ca, "SELECT key FROM cog.ticket_key")
            check("org a's role can't read cog.ticket_key", d, why)
        guesses = [secrets.token_hex(32), "00" * 32, pw.encode().hex().ljust(64, "0")]
        forged = [seen(pool, ticket.mint(g, "p", pid)) for g in guesses]
        check("a ticket for p signed under a key a could make reads nothing", forged == [[]] * len(guesses), forged)
        pool.close()
    finally:
        ctx.__exit__(None, None, None)
    print(f"\n{'FAILED (' + str(len(fails)) + ')' if fails else 'every pool wall holds'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
