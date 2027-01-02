"""Authored mutants for a company at its connection limit (goal 12849): said exactly when Postgres refuses. Tree form.

    venv/bin/python devtools/mutation_probe.py tests/mutants_conn_limit.py
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LIFE = "src/astryx/cog_life.py"
ORACLE = REPO / "tests" / "test_cog_life.py"
TIMEOUT = 400

MUTANTS = {
    "D1 said one connection late":
        (LIFE, "r.rolconnlimit <= (SELECT", "r.rolconnlimit < (SELECT"),
    "D2 judged by our constant, not by the role's own limit":
        (LIFE, "r.rolconnlimit <= (SELECT", "40 <= (SELECT"),
    "D3 no limit read as a number":
        (LIFE, "r.rolconnlimit >= 0 AND ", ""),
    "D4 a parallel worker counted":
        (LIFE, "IS DISTINCT FROM 'parallel worker'", "IS DISTINCT FROM 'nobody'"),
    "D5 a reader without monitoring rights counts nobody":
        (LIFE, "IS DISTINCT FROM 'parallel worker'", "= 'client backend'"),
    "D6 the role guessed from the key":
        (LIFE, '(_registry().get("orgs", {}).get(key) or {}).get("role")', '"org_" + key'),
    "D7 an unknown role read as not at it":
        (LIFE, "return r[0][0] if r else None", "return r[0][0] if r else False"),
}
