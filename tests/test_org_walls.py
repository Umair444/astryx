#!/usr/bin/env python3
"""What a second org on one database server needs (goal 12849), devtools/cog_roles.py on a fixture database.

  walls     another org is refused, having made no row and no role, while one wall between orgs is down: a raw advisory
            locker PUBLIC again, or the store guard not ENABLE ALWAYS. So is a row-only org (ensure_tenant)
  the path  a database provisioned by a CREATEROLE role that is no superuser never got either wall: its FIRST org is
            let in, its second refused for both
  share     an org's role holds at most orgs.ORG_CONNECTIONS, put back on re-apply; the primary's has no limit
  tree      an org's path runs under its parent's; an unknown parent is refused, having made nothing
  alone     an org's role is taken out of any other group on re-apply
  apply     `cog_roles.py apply`, whole: the primary has no limit, the other org its share, the schema's digest is kept
  pool      the pooled role can't log in: nothing mints its ticket yet (plan-12850 turns it on with its first caller)
Mutants: tests/mutants_org_walls.py. Exit 0 · 1 · 77 (no database, or a fixture admin that isn't a superuser).
"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_org_walls", REPO, deps=("psycopg",), env=False)

import psycopg  # noqa: E402
from psycopg.conninfo import conninfo_to_dict  # noqa: E402

from tests import _rls_fixture as F  # noqa: E402
from devtools import cog_roles as cr  # noqa: E402
from astryx import orgs as registry  # noqa: E402
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db, live_dsn  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def _refused(conn, names, key, make) -> tuple[bool, str]:
    """(make() raised Unwalled and left neither the org's row nor its role, why)."""
    try:
        make()
        return False, "made"
    except cr.Unwalled as e:
        left = conn.execute("SELECT (SELECT count(*) FROM cog.orgs WHERE key = %s) + (SELECT count(*) FROM pg_roles "
                            "WHERE rolname = %s)", (key, names.org_role(key))).fetchone()[0]
        return left == 0, f"left={left} {e}"


def walls(c, names):
    locker = "pg_catalog.pg_try_advisory_lock_shared(int, int)"
    for what, down, up, says in (
            ("one raw locker PUBLIC again", f"GRANT EXECUTE ON FUNCTION {locker} TO PUBLIC",
             f"REVOKE EXECUTE ON FUNCTION {locker} FROM PUBLIC", "advisory lockers"),
            ("the store guard not ENABLE ALWAYS", "ALTER EVENT TRIGGER astryx_store_guard ENABLE",
             "ALTER EVENT TRIGGER astryx_store_guard ENABLE ALWAYS", "astryx_store_guard")):
        c.execute(down)
        try:
            for make in (lambda: cr.ensure_org(c, names, "c"), lambda: cr.ensure_tenant(c, "c")):
                ok, why = _refused(c, names, "c", make)
                check(f"{what}: another org is refused, naming it, and nothing was made", ok and says in why, why)
        finally:
            c.execute(up)
    check("control: with the walls up there is nothing to refuse", cr.walls_down(c) == [], str(cr.walls_down(c)))


def not_super():
    """The path itself: a CREATEROLE role that is no superuser provisions a database of its own."""
    outer, inner = cr.Names(f"astryx_cr{os.getpid()}_p_"), cr.Names(f"astryx_cr{os.getpid()}_q_")
    adm = psycopg.connect(live_dsn(), autocommit=True)
    was = os.environ.get("ASTRYX_TEST_DSN")              # org-home: the cluster's test role, put back as it was below
    try:
        cr.ensure_roles(adm, outer)
        adm.execute(f'GRANT CONNECT ON DATABASE postgres TO "{outer.test}"')     # as harden_cluster gives the test role
        os.environ["ASTRYX_TEST_DSN"] = cr.role_dsn(live_dsn(), outer.test, cr.password(adm, outer.test), "postgres")
        with psycopg.connect(live_dsn(), autocommit=True) as prov, fixture_db() as fx:
            cr.ensure_roles(prov, inner)
            with psycopg.connect(fx["dsn"], autocommit=True) as c:
                cr.provision_db(c, inner)
                try:
                    cr.ensure_org(c, inner, "a")
                except cr.Unwalled as e:
                    check("a lone org is let in with both walls down", False, str(e))
                first = c.execute("SELECT count(*) FROM cog.orgs").fetchone()[0]
                ok, why = _refused(c, inner, "b", lambda: cr.ensure_org(c, inner, "b"))
        check("provisioned by no superuser: the first org is made, the second refused for both walls",
              first == 1 and ok and "advisory lockers" in why and "astryx_store_guard" in why, f"first={first} {why}")
    finally:
        if was is None:
            os.environ.pop("ASTRYX_TEST_DSN", None)
        else:
            os.environ["ASTRYX_TEST_DSN"] = was
        left = F.drop_roles(adm, [inner.org_role("a"), inner.org_role("b"), *reversed(inner.all()), *reversed(outer.all())])
        adm.close()
        check("its roles are gone", not left, str(left))


def share(c, names):
    lim = lambda: c.execute("SELECT rolconnlimit FROM pg_roles WHERE rolname = %s", (names.org_role("a"),)).fetchone()[0]  # noqa: E731
    got = [lim()]
    cr.ensure_org(c, names, "a", connections=-1)
    got.append(lim())
    cr.ensure_org(c, names, "a")
    check("its connection limit is one org's share, none when asked (the primary), and the share again on re-apply",
          got + [lim()] == [registry.ORG_CONNECTIONS, -1, registry.ORG_CONNECTIONS], str(got))


def tree(c, names):
    cr.ensure_tenant(c, "c", parent="a")
    path = c.execute("SELECT path FROM cog.orgs WHERE key = 'c'").fetchone()[0]
    try:
        cr.ensure_org(c, names, "d", parent="nobody")
        why = "made"
    except LookupError as e:
        why = str(e)
    left = c.execute("SELECT count(*) FROM pg_roles WHERE rolname = %s", (names.org_role("d"),)).fetchone()[0]
    check("an org sits under its parent; an unknown parent is refused and no role is made",
          path == "a.c" and "nobody" in why and left == 0, f"path={path} left={left} {why}")


def alone(c, names):
    groups = lambda: {g for (g,) in c.execute(  # noqa: E731
        "SELECT roleid::regrole::text FROM pg_auth_members WHERE member = %s::regrole", (names.org_role("a"),))}
    c.execute(f'GRANT "{names.monitor}" TO "{names.org_role("a")}"')
    before = groups()
    cr.ensure_org(c, names, "a")
    check("re-apply takes an org's role out of every group but the orgs'",
          before == {names.org, names.monitor} and groups() == {names.org}, f"{before} -> {groups()}")


def applied():
    """The command itself, on a database of its own."""
    names = cr.Names(f"astryx_cr{os.getpid()}_r_")
    keys = cr._org_keys
    cr._org_keys = lambda: {"q": {"primary": False}, "p": {"primary": True}}
    try:
        with fixture_db() as fx, tempfile.TemporaryDirectory() as d:
            sup = Path(d) / "super"
            sup.touch(0o600)
            sup.write_text(live_dsn())
            rc = cr.main(["--prefix", names.prefix, "--super-file", str(sup), "apply", "--db", conninfo_to_dict(fx["dsn"])["dbname"]])
            with psycopg.connect(fx["dsn"]) as c:
                lims = dict(c.execute("SELECT o.key, r.rolconnlimit FROM cog.orgs o JOIN pg_roles r ON r.rolname = o.role"))
                sha = c.execute("SELECT sha FROM schema_applied").fetchone()[0]
        check("apply: the primary has no limit, the other org its share", rc == 0 and lims == {"p": -1, "q": registry.ORG_CONNECTIONS},
              f"rc={rc} {lims}")
        check("apply: it keeps the digest of the schema it applied", sha == hashlib.sha256(cr.SCHEMA.read_bytes()).hexdigest(), sha)
    finally:
        cr._org_keys = keys
        with psycopg.connect(live_dsn(), autocommit=True) as adm:
            left = F.drop_roles(adm, [names.org_role("p"), names.org_role("q"), *reversed(names.all())])
        check("apply: its roles are gone", not left, str(left))


def pool(c, names):
    login = c.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", (names.pool,)).fetchone()[0]
    check("the pooled role can't log in", login is False, str(login))


def main() -> int:
    try:
        with F.provisioned() as (_, c, names, orgs):
            walls(c, names)
            share(c, names)
            tree(c, names)
            alone(c, names)
            pool(c, names)
            with orgs["a"].connect(), orgs["b"].connect() as b:
                n = b.execute("SELECT count(*) FROM pg_stat_activity WHERE datid IS NOT NULL AND usename = %s",
                              (orgs["a"].role,)).fetchone()[0]
            check("a plain role can count another role's sessions (cog_life reads the server's that way)", n >= 1, str(n))
        not_super()
        applied()
    except FixtureUnavailable as e:
        print(f"NOT SEARCHED: {e}")
        return 77
    print(f"\n{'FAIL: ' + str(len(fails)) + ' arm(s) red' if fails else 'PASS: a second org needs its walls'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
