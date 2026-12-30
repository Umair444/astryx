"""Authored mutants for the shipped triggers' decision and the pulse acting on it, tree form, run by devtools/mutation_probe.py:

    venv/bin/python devtools/mutation_probe.py tests/mutants_shipped.py
"""
SH, PU, RU = "src/astryx/pulse/shipped.py", "src/astryx/pulse/pulse.py", "src/astryx/pulse/pulse_run.py"
ORACLE = "tests/test_shipped.py"
MUTANTS = {
    "S1 a replaced name the org defines doesn't count (the same job runs twice)":
        (SH, "        for n in job:\n            if n in org.defined:", "        for n in names:\n            if n in org.defined:"),
    "S2 a replaced name's tombstone doesn't count (a parked job comes back)":
        (SH, "            if n in org.retired:\n                return RETIRED", "            if False:\n                return RETIRED"),
    "S3 an org file that doesn't load defers nothing":
        (SH, "        if org.unread:", "        if False:"),
    "S4 a row with no file defers nothing":
        (SH, "            if n in org.orphans:", "            if False:"),
    "S5 here() is never asked":
        (SH, "        if not file.here:", "        if False:"),
    "S6 one broken file stops the rest":
        (SH, "        except BaseException as e:", "        except ZeroDivisionError as e:"),
    "S7 a missing folder reads as an empty one":
        (SH, "    if not DIR.is_dir():", "    if False:"),
    "S10 a file that hangs holds up all of them":
        (SH, "        signal.alarm(FILE_S)\n", ""),
    "S11 a file's own except swallows the time limit":
        (SH, "class Slow(BaseException):", "class Slow(Exception):"),
    "S12 a folder too slow to read isn't called so":
        (SH, "        return f\"not read within {ALL_S} s\"", "        return []"),
    "S8 a shipped check is looked for in the org's home":
        (SH, 'return (REPO if file.startswith("src/") else estate) / file', "return estate / file"),
    "S9 an org's own check is looked for in the checkout":
        (SH, 'return (REPO if file.startswith("src/") else estate) / file', "return REPO / file"),
    "P1 the org's own doesn't switch a running shipped row off":
        (PU, "AND (enabled OR off_reason='deferred')", "AND off_reason='deferred'"),
    "P2 the seed's own shim row is taken for a second one and switched off":
        (PU, "            if key in seen:\n                continue\n            if answer", "            if answer"),
    "P3 a deferred row is switched off":
        (PU, "            elif answer == shipped.DEFERRED:", "            elif False:"),
    "P4 the new ones are never announced":
        (PU, "    if new:\n", "    if False:\n"),
    "P5 a broken file's rows go off":
        (PU, '            seen |= {(SEED, n) for (n,) in conn.execute("SELECT name FROM triggers WHERE agent=%s AND check_src LIKE %s",',
             '            {(SEED, n) for (n,) in conn.execute("SELECT name FROM triggers WHERE agent=%s AND check_src LIKE %s",'),
    "P6 'deferred' is never cleared":
        (PU, "IN ('vanished', 'retired', 'deferred') THEN NULL", "IN ('vanished', 'retired') THEN NULL"),
    "P7 what goes wrong in this step stops the tick":
        (PU, "    except Exception as e:\n        got = f\"{type(e).__name__}: {str(e)[:300]}\"", "    except AssertionError as e:\n        got = str(e)"),
    "P8 discover() finds the checkout's triggers/, not the org's":
        (PU, "sys.modules['triggers'] = own = types", "own = types"),
    "R1 the runner reads every check from the org's home":
        (RU, "runpy.run_path(str(shipped.source(file, home)))", "runpy.run_path(str(home / file))"),
}
