"""Authored mutants for R-FELL (goal 14841): a listed site observed below the rung its row says. Tree form:

    venv/bin/python devtools/mutation_probe.py tests/mutants_sqlguard_fell.py
"""
JU, EN, LE = (f"src/astryx/security/sqlguard/{f}.py" for f in ("judge", "enforce", "ledger"))
ORACLE = "tests/test_sqlguard_touched.py"
MUTANTS = {
    "F1 enforce never asks":
        (EN, 'fell = bool(row) and judge.fell(row["debt"], s["rung"])', "fell = False"),
    "F2 any other rung is a fall, a climb too":
        (JU, "RUNGS.index(rung) < RUNGS.index(debt)", "rung != debt"),
    "F3 a site nobody searched has fallen":
        (JU, "    if rung not in RUNGS or debt in UNSEARCHED_DEBT:\n        return False\n",
             "    if debt in UNSEARCHED_DEBT:\n        return False\n    if rung not in RUNGS:\n        return True\n"),
    "F4 a rung that isn't one passes":
        (JU, "return debt not in RUNGS or RUNGS", "return debt in RUNGS and RUNGS"),
    "F5 a row listed unsearched has fallen":
        (JU, "if rung not in RUNGS or debt in UNSEARCHED_DEBT:", "if rung not in RUNGS:"),
    "F6 admit refuses a fallen row":
        (LE, ' and not judge.fell(row["debt"], rung):', ":"),
    "F7 admit takes any listed row":
        (LE, 'row.get("fn") in (None, fn) and not judge.fell(row["debt"], rung):', 'row.get("fn") is None:'),
    "F8 a listed extractor excuses nothing":
        (EN, 's["rung"] == "EXECUTED/FIXTURE-DDL" and cov and', 'not fell and s["rung"] == "EXECUTED/FIXTURE-DDL" and cov and'),
    "F9 what it excuses goes unsaid":
        (EN, 'report.append(f"EX3', '(f"EX3'),
}
