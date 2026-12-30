"""Authored mutants for the judge's two provenance rules, tree form, run by devtools/mutation_probe.py:

    venv/bin/python devtools/mutation_probe.py tests/mutants_sqlguard_provenance.py
"""
JU = "src/astryx/security/sqlguard/judge.py"
ORACLE = "tests/test_sqlguard_provenance.py"
MUTANTS = {
    "V1 a test's frame counts as production code (its own SQL reads blind again)":
        (JU, 'return any(not rel.startswith("tests/") and rel != APPLIER', "return any(rel != APPLIER"),
    "V2 no frame counts as production code (production's unknown SQL is excused)":
        (JU, 'return any(not rel.startswith("tests/") and rel != APPLIER', "return any(False"),
    "V3 the applier counts as production code (what a test hands it reads blind)":
        (JU, 'not rel.startswith("tests/") and rel != APPLIER', 'not rel.startswith("tests/")'),
    "V4 every database reads as fixture_db's (no test is ever its own builder)":
        (JU, 'str(rec.get("db", "")).startswith("astryx_fx_")', 'str(rec.get("db", "")).startswith("")'),
    "V5 what a test hands the applier makes it a maker":
        (JU, "or APPLIER in files:", "or False:"),
    "V6 a failed CREATE makes a maker":
        (JU, 'if not (rec.get("ok") and _CREATE.search(rec["t"]))', 'if not _CREATE.search(rec["t"])'),
}
