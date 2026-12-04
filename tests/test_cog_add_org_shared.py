#!/usr/bin/env python3
"""devtools/cog_add_org.py --shared (plan-12849 phase 1; owner 12-04: one database for a cog). On a fixture database
provisioned by devtools/cog_roles.py with a per-run role set (tests/_rls_fixture.py), add org `s1` with --shared:

  S1 no database     the cluster's database count is unchanged (no CREATE DATABASE)
  S2 a role + a row  cog.orgs holds s1, bound to its own login role (the per-run org_s1)
  S3 its .env        ASTRYX_DSN logs in AS that role, and cog.tenant() there is s1
  S4 its registry    the entry names the shared database AND the role (orgs.load accepts a shared db only when bound)
  S5 apart           a row s1 writes is invisible to org a's role, and a's rows to s1 (row-level security, one database)
  S6 refusals        --shared on a database that isn't provisioned, and a key that already has a row there: rc 2
  S7 drop-org        cog_roles.drop_org removes s1's rows in every tenant table, its row and its role; a's stay
Exit 0 · 1 · 77 (no database, or a provisioner that can't make roles).
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_cog_add_org_shared", REPO, deps=("psycopg",), env=False)

import psycopg  # noqa: E402

from tests import _rls_fixture as F  # noqa: E402
from astryx import config  # noqa: E402
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def run(dsn: str, *args) -> tuple[int, str]:
    env = {**os.environ, "ASTRYX_DSN": dsn}
    p = subprocess.run([sys.executable, str(REPO / "devtools" / "cog_add_org.py"), *args], capture_output=True,
                       text=True, env=env, cwd=REPO, timeout=300)
    return p.returncode, p.stdout + p.stderr


def main() -> int:
    try:
        ctx = F.provisioned(keys=("a",))
        fx, adm, names, orgs = ctx.__enter__()
    except FixtureUnavailable as e:
        print(f"SKIP: {e}")
        return 77
    pid = os.getpid()
    shared = f"fxorg_shared_{pid}"
    try:
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            reg = td / "cog.json"
            reg.write_text(json.dumps({"orgs": {"astryx": {"home": str(td / "primary"), "db": f"fxorg_primary_{pid}",
                                                          "primary": True, "door": True, "ports": {}}}}))
            dbs_before = adm.execute("SELECT count(*) FROM pg_database").fetchone()[0]
            adm.execute("INSERT INTO steps (agent, kind, content, tenant) VALUES ('seed', 'probe', 'leak_a', 'a')")
            home = td / "s1"
            rc, out = run(fx["dsn"], "s1", "--home", str(home), "--name", "s1.fixture.test", "--shared", shared,
                          "--dsn", fx["dsn"], "--registry", str(reg), "--out", str(td / "out.json"),
                          "--ports", f"astryx-observatory-org={30000 + pid % 20000}", "--role-prefix", names.prefix)
            check("cog_add_org --shared exits 0", rc == 0, out[-600:])

            print("S1 no database")
            check("no database was created", adm.execute("SELECT count(*) FROM pg_database").fetchone()[0] == dbs_before)

            print("S2 a role and a row")
            row = adm.execute("SELECT role FROM cog.orgs WHERE key = 's1'").fetchone()
            check("cog.orgs holds s1 bound to its own login role", row == (names.org_role("s1"),), row)

            print("S3 its .env")
            dsn = config.read_env(home / ".env").get("ASTRYX_DSN", "") if (home / ".env").is_file() else ""
            who = None
            if dsn:
                with psycopg.connect(dsn, autocommit=True) as c:
                    who = c.execute("SELECT current_user, cog.tenant()").fetchone()
            check("its ASTRYX_DSN logs in as its role, and its tenant is s1", who == (names.org_role("s1"), "s1"), who)

            print("S4 its registry")
            ent = json.loads((td / "out.json").read_text())["orgs"].get("s1", {}) if (td / "out.json").is_file() else {}
            check("the entry names the shared database and the role",
                  ent.get("db") == shared and ent.get("role") == names.org_role("s1"), ent)

            print("S5 apart")
            if dsn:
                with psycopg.connect(dsn, autocommit=True) as c:
                    c.execute("INSERT INTO steps (agent, kind, content) VALUES ('seed', 'probe', 'leak_s1')")
                    mine = sorted(r[0] for r in c.execute("SELECT DISTINCT content FROM steps WHERE content LIKE 'leak_%'"))
                with orgs["a"].connect() as ca:
                    theirs = sorted(r[0] for r in ca.execute("SELECT DISTINCT content FROM steps WHERE content LIKE 'leak_%'"))
                check("s1 reads only its own rows", mine == ["leak_s1"], mine)
                check("org a reads none of s1's", theirs == ["leak_a"], theirs)

            print("S6 refusals")
            rc2, out2 = run(fx["dsn"], "s1", "--home", str(td / "s1b"), "--name", "s1b.fixture.test", "--shared", shared,
                            "--dsn", fx["dsn"], "--registry", str(reg), "--out", str(td / "out2.json"),
                            "--role-prefix", names.prefix, "--ports", f"astryx-observatory-org={30002 + pid % 20000}")
            check("a key that already has a row there is refused (rc 2)", rc2 == 2 and "already has a row" in out2, out2[-300:])
            with fixture_db() as bare:
                rc3, out3 = run(bare["dsn"], "s2", "--home", str(td / "s2"), "--name", "s2.fixture.test", "--shared",
                                f"fxorg_bare_{pid}", "--dsn", bare["dsn"], "--registry", str(reg),
                                "--out", str(td / "out3.json"), "--role-prefix", names.prefix,
                                "--ports", f"astryx-observatory-org={30001 + pid % 20000}")
            check("a database that isn't provisioned is refused (rc 2)", rc3 == 2 and "provisioned" in out3, out3[-300:])
            dsn = ""

            print("S7 drop-org")
            from devtools import cog_roles as cr
            gone = cr.drop_org(adm, names, "s1")
            left = adm.execute("SELECT count(*) FROM steps WHERE tenant = 's1'").fetchone()[0]
            row = adm.execute("SELECT 1 FROM cog.orgs WHERE key = 's1'").fetchone()
            role = adm.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (names.org_role("s1"),)).fetchone()
            a_left = adm.execute("SELECT count(*) FROM steps WHERE tenant = 'a' AND content = 'leak_a'").fetchone()[0]
            check("drop_org removes s1's rows, its row and its role", gone and left == 0 and row is None and role is None,
                  (gone, left, row, role))
            check("drop_org leaves org a's rows", a_left == 1, a_left)
    finally:
        try:
            adm.execute("DELETE FROM cog.orgs WHERE key = 's1'")
        except psycopg.Error:
            pass
        F.drop_roles(adm, [names.org_role("s1")])
        ctx.__exit__(None, None, None)
    print(f"\n{'FAILED (' + str(len(fails)) + ')' if fails else 'one database, an org is a role and a row'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
