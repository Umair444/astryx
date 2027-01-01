"""Authored mutants for what keeps two orgs apart on one database server (goal 12849): the walls a second org needs
(devtools/cog_roles.py), and each org's share of connections (there, and src/astryx/cog_life.py). Tree form.

    venv/bin/python devtools/mutation_probe.py tests/mutants_org_walls.py
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ROLES, LIFE = "devtools/cog_roles.py", "src/astryx/cog_life.py"
ORACLE = REPO / "tests" / "test_org_walls.py"
LIFE_ORACLE = REPO / "tests" / "test_cog_life.py"
TIMEOUT = 400

MUTANTS = {
    "W1 ensure_org asks nothing of the walls":
        (ROLES, "    refuse_unwalled(conn, key)\n    path = org_path(conn, key, parent)\n    sql",
         "    path = org_path(conn, key, parent)\n    sql"),
    "W2 a row-only org asks nothing either":
        (ROLES, "    _slug(key)\n    refuse_unwalled(conn, key)\n", "    _slug(key)\n"),
    "W4 a hand list of lockers, without the shared ones":
        (ROLES, "^pg_(try_)?advisory_(xact_)?lock(_shared)?$", "^pg_(try_)?advisory_(xact_)?lock$"),
    "W5 a guard that is there but not ALWAYS passes":
        (ROLES, " AND evtenabled = 'A'", ""),
    "W6 the first org is refused too":
        (ROLES, 'if conn.execute("SELECT 1 FROM cog.orgs WHERE key <> %s LIMIT 1", (key,)).fetchone():', "if True:"),
    "W7 no limit on an org's connections":
        (ROLES, '{ORG_ATTRS} CONNECTION LIMIT {int(connections)}', '{ORG_ATTRS}'),
    "W8 the pool can log in with nobody to mint its ticket":
        (ROLES, 'f"NOLOGIN {_NOT} NOCREATEDB NOCREATEROLE NOBYPASSRLS"),\n}', 'f"LOGIN {_NOT} NOCREATEDB NOCREATEROLE NOBYPASSRLS"),\n}'),
    "W9 an org's path forgets its parent":
        (ROLES, 'return f"{row[0]}.{key}"', "return key"),
    "W10 another group is kept on re-apply":
        (ROLES, 'conn.execute(sql.SQL("REVOKE {} FROM {}").format(I(other), I(role)))', "pass"),
    "W11 apply limits the primary too":
        (ROLES, 'connections=-1 if e.get("primary") else orgs.ORG_CONNECTIONS)', "connections=orgs.ORG_CONNECTIONS)"),
    "C1 waking a company ignores the connections":
        (LIFE, ',\n                "connections": orgs.ORG_CONNECTIONS}', "}", LIFE_ORACLE),
    "C3 a company at rest counts as what it holds, not its share":
        (LIFE, " - len(awake) * orgs.ORG_CONNECTIONS", "", LIFE_ORACLE),
    "C4 two woken at once each see the other's share as free":
        (LIFE, "(await self.db(awake_keys) | self.busy)", "await self.db(awake_keys)", LIFE_ORACLE),
    "C5 a wake is busy only once it has passed the check":
        (LIFE, "        self.busy.add(key)                       # before anything is awaited: two wakes at once each see the other's share\n"
         "        try:\n", "        try:\n", LIFE_ORACLE),
    "C2 a server too full to ask reads as no limit":
        (LIFE, "            return 0\n", "            return None\n", LIFE_ORACLE),
}
