#!/usr/bin/env python3
"""Oracle: src/astryx/core/trigger_names.py, "is trigger N installed?" (plan-9853 D1/D3; a4 #49108, a1 BC-1, a2 R2, a3 BC-1).
The helper runs as init.sh runs it (`venv/bin/python -m astryx.core.trigger_names …` in a throwaway tree, tests/trigger_tree)
and is checked against the PULSE's own discover() (`pulse.py --names`), the semantics it models.

  C  the closure, each by its own module so the file that installs it is named: C1 an own def under any filename;
     C2 (i) `from M import a` registers ALL of M; C3 (ii) an alias registers the def's name, never the alias;
     C4 (iii) `import M`; C5 transitive; C6 `from pkg import submodule` (a2 R2), and the real shim in that form;
     C7 the sys.path idiom (src/astryx/hands/android.py's: insert a dir built from __file__, import from it); C8 an
     `if __name__ == "__main__":` block is dead under discover, not blind; C9 the init.sh shim under another name
  S  states: S1 absent (control) exit 2; S2 RETIRED per TARGET agent (a3 BC-1): another agent's tombstoned copy
     doesn't retire seed's, seed's own tombstone does (exit 1); an untombstoned copy elsewhere is installed (exit 0)
  L  legacy: a python row with no file and no tombstone → DEFERRED (exit 3) naming the agent and BOTH exits; its
     tombstone → absent; a non-python row is never legacy (a2 G3); L3 the row read in-process on the stamped
     fixture at 0 and ≥1 rows (sqlguard's RESPONSIVE witness for _python_rows, steward #50564)
  D  the table unreadable → would-be-absent names DEFER; installed ones still read installed
  E  import-safe with no .env and no ASTRYX_DSN (a4 #49617): it answers (deferred), never crashes
  B  a1 BC-1: every construct the model doesn't positively understand makes the file BLIND → DEFERRED (20 fixtures,
     one at a time, each named in the detail with its exits, a4 #50070; `names` exits 3), with a control beside them
  H  a cog org's triggers are its HOME's (the pulse's ESTATE): a name only its HOME defines reads installed under that
     HOME, one only the code tree defines reads absent, with no registry the tree is the estate (control), and a registry with no HOME carried defers (never a crash)
  P  parity: names == discover for every non-blind fixture AND for the live corpus (triggers/*/*.py, where present)
Needs a fixture database, else 77.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


import sys as _sys  # noqa: E402
_sys.path.insert(0, str(REPO / "tests"))
from org_estate import astryx_call  # noqa: E402


def _astryx(mod, fn, *args):   # astryx.<mod>.<fn>(*args) from THIS tree, side-effect free (tests/org_estate.py)
    return astryx_call(REPO, mod, fn, *args)


ESTATE = _astryx("paths", "estate", __file__)   # the org's estate: this tree on one org, its HOME on several (S3a)
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
fails = []


def want(label, cond, why=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}" + (f"  [{why}]" if why and not cond else ""))
    if not cond:
        fails.append(label)


try:
    import psycopg
    from astryx.security.sqlguard.fixture import fixture_db, FixtureUnavailable
except ImportError as e:
    print(f"SKIP: deps ({e}). Nothing was verified here.")
    sys.exit(77)
import trigger_tree  # noqa: E402

T = Path(tempfile.mkdtemp(prefix="tnames-oracle-"))
trigger_tree.build(T, os.environ.get("TRIGGER_NAMES_SRC"))   # the seam: a mutant under the probe
PY = str(T / "venv/bin/python")
NODSN = "postgresql://nobody@127.0.0.1:1/none"


def put(rel, text):
    p = T / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def state(name, target="seed", dsn=None, env=None):
    e = {k: v for k, v in os.environ.items() if k != "ASTRYX_DSN"} if env is None else env
    if dsn:
        e["ASTRYX_DSN"] = dsn
    # own-env: no caller here passes env, so e is os.environ minus ASTRYX_DSN (the pin kept)
    r = subprocess.run([PY, "-m", "astryx.core.trigger_names", "state", name, "--target", target], cwd=T,
                       capture_output=True, text=True, timeout=120, env=e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()[-300:]


def names_cli(path):
    r = subprocess.run([PY, "-m", "astryx.core.trigger_names", "names", str(path)], cwd=T, capture_output=True, text=True,
                       timeout=60, env={**os.environ, "ASTRYX_DSN": NODSN})
    try:
        return r.returncode, set(json.loads(r.stdout))
    except ValueError:
        return r.returncode, None


def discover(path, repo=T):
    """The pulse's own answer: `pulse.py --names` (the tree's pulse discovers the tree)."""
    r = subprocess.run([PY, str(repo / "src/astryx/pulse/pulse.py"), "--names", str(path)], cwd=repo, capture_output=True,
                       text=True, timeout=60, env={**os.environ, "ASTRYX_DSN": NODSN})
    return set(json.loads(r.stdout)) if r.returncode == 0 else None


TRIG = 'from astryx import trigger\n\n\n'
DEF = '@trigger("*/5 * * * *", note="x")\ndef {}(ctx):\n    return None\n\n\n'
# the modules the closure arms import (one per arm, so the installing file is attributable)
put("zzpkg/__init__.py", "")
put("zzpkg/mod_i.py", TRIG + DEF.format("zz_i1") + DEF.format("zz_i2"))
put("zzpkg/mod_ii.py", TRIG + DEF.format("zz_ii"))
put("zzpkg/mod_iii.py", TRIG + DEF.format("zz_iii"))
put("zzpkg/deep.py", TRIG + DEF.format("zz_deep") + "X = 1\n")
put("zzpkg/mid.py", "from zzpkg.deep import X  # noqa: F401\n")
put("zzpkg/sub/__init__.py", "")
put("zzpkg/sub/leaf.py", TRIG + DEF.format("zz_leaf"))
put("zzside/zzside_mod.py", TRIG + DEF.format("zz_side"))
put("zzpkg/pathy.py", 'import sys\nfrom pathlib import Path\n\nHERE = Path(__file__).resolve().parents[1]\n'
                      'if str(HERE / "zzside") not in sys.path:\n    sys.path.insert(0, str(HERE / "zzside"))\n'
                      'import zzside_mod  # noqa: E402,F401\n')
ROOTED = ('import sys\nfrom {} import repo_root\n\nREPO = repo_root(__file__)\nsys.path.insert(0, str(REPO / "zzside"))\n'
          'import zzside_mod  # noqa: E402,F401\n')
# the standalone-fallback idiom: a no-op decorator when the file runs outside the pulse (57 live files, 11-11)
FALLBACK = 'try:\n    from astryx import trigger\nexcept ImportError:\n    def trigger(*_a, **_k):\n        return lambda f: f\n\n\n'
GOOD = {
    "owner/anything_named.py": TRIG + DEF.format("zz_own"),
    "a_i/i.py": "from zzpkg.mod_i import zz_i1  # noqa: F401\n",
    "a_root/r.py": ROOTED.format("astryx.paths"),
    "a_ii/ii.py": "from zzpkg.mod_ii import zz_ii as zz_alias  # noqa: F401\n",
    "a_iii/iii.py": "import zzpkg.mod_iii  # noqa: F401\n",
    "a_t/t.py": "import zzpkg.mid  # noqa: F401\n",
    "a_sub/sub.py": "from zzpkg.sub import leaf  # noqa: F401\n",
    "a_sub/cc_submodule_form.py": "from astryx.pulse.shipped_triggers import context_compact  # noqa: F401\n",
    "a_path/p.py": "import zzpkg.pathy  # noqa: F401\n",
    "a_main/m.py": TRIG + DEF.format("zz_main") + 'if __name__ == "__main__":\n    import zzpkg.never  # noqa\n',
    "umair/my_review.py": trigger_tree.shim("pr_review"),
    "memory/m.py": TRIG + DEF.format("zz_mem"),
    "a_fb/fb.py": FALLBACK + DEF.format("zz_fb"),
    # doctor DEFERRED x4 (11-17): config.py's run-by-path shim and channels.py's @property read as blind
    "a_std/std.py": "if not __package__:\n    import os as _os, json as _json  # noqa: F401\n\n\n"
                    + TRIG + DEF.format("zz_std"),
    "a_cls/cls.py": TRIG + DEF.format("zz_cls") + "class K:\n    @property\n    def p(self):\n        return 1\n\n"
                    "    @staticmethod\n    def q():\n        return 2\n",
}
for rel, body in GOOD.items():
    put(f"triggers/{rel}", body)
METHOD = "if True:\n    class K:\n        @property\n        def p(self):\n            return 1\n"
BLIND = {
    "b1 an import inside a top-level try": "try:\n    from zzpkg.mod_i import *  # noqa\nexcept ImportError:\n    pass\n",
    "b2 a decorated def inside a top-level if": TRIG + 'if True:\n    @trigger("* * * * *")\n    def zz_b2(ctx):\n'
                                                      '        return None\n',
    "b3 a decorated method in a class": TRIG + 'class K:\n    @trigger("* * * * *")\n    def zz_b3(self):\n'
                                               '        return None\n',
    "b4 `from astryx import trigger as T`, used by call": 'from astryx import trigger as T\n\n\ndef zz_b4(ctx):\n'
                                                          '    return None\n\n\nT("* * * * *")(zz_b4)\n',
    "b5 an alias of the decorator": TRIG + 't = trigger\n\n\n@t("* * * * *")\ndef zz_b5(ctx):\n    return None\n',
    "b6 an attribute-chain decorator": 'import astryx\nx = astryx\n\n\n@x.trigger("* * * * *")\ndef zz_b6(ctx):\n'
                                       '    return None\n',
    "b7 a call-result decorator": TRIG + 'def make():\n    return trigger\n\n\n@make()("* * * * *")\n'
                                         'def zz_b7(ctx):\n    return None\n',
    "b8 exec at top level": 'exec("from zzpkg.mod_i import zz_i1")\n',
    "b9 importlib at top level": 'import importlib\nimportlib.import_module("zzpkg.mod_i")\n',
    "b10 __import__ at top level": '__import__("zzpkg.mod_i")\n',
    "b11 runpy at top level": 'import runpy\nrunpy.run_path("zzpkg/mod_i.py")\n',
    "b12 a star-import that doesn't resolve": "from zzpkg.nothere import *  # noqa\n",
    "b13 an in-repo import that doesn't resolve": "import zzpkg.nothere  # noqa\n",
    "b14 a relative import": "from . import x  # noqa\n",
    "b15 a file that doesn't parse": "def zz_b15(ctx:\n    return None\n",
    "b16 sys.path other than the idiom": 'import sys\nsys.path.append("/elsewhere")\nimport zzelsewhere  # noqa\n',
    "b17 the trigger used other than as a decorator": TRIG + 'def f(ctx):\n    return None\n\n\n'
                                                             'trigger("* * * * *")(f)\n',
    "b18 the fallback idiom whose handler imports": FALLBACK.replace("    def trigger", "    import zzpkg.mod_i  # noqa\n    def trigger"),
    "b19 the fallback idiom with a second statement in the try": FALLBACK.replace(
        "    from astryx import trigger\n", "    from astryx import trigger\n    import zzpkg.mod_i  # noqa\n"),
    "b20 the fallback idiom under a broad except": FALLBACK.replace("except ImportError:", "except Exception:"),
    "b21 a LOCAL import inside a top-level if": "if True:\n    import zzpkg.mod_i  # noqa\n",
    "b22 a builtin decorator the file rebinds": "from zzpkg.mod_i import zz_i1 as property  # noqa\n\n\n"
                                                 + "class K:\n    @property\n    def p(self):\n        return 1\n",
    "b23 a builtin decorator under a star-import": "from zzpkg.mod_iii import *  # noqa\n\n\n" + "class K:\n    @property\n    def p(self):\n        return 1\n",
    "b24 a non-builtin decorator on a method": "import functools\n\n\n" + "class K:\n    @functools.cache\n    def p(self):\n        return 1\n",
    # seed 13185 R1: a builtin rebound other than by assignment
    "b25 a builtin rebound by an except capture": "try:\n    pass\nexcept Exception as property:\n    pass\n\n\n" + METHOD,
    "b26 a builtin rebound by a match capture": "match 1:\n    case property:\n        pass\n\n\n" + METHOD,
    "b27 a builtin rebound through the builtins module": "import builtins\nbuiltins.property = id\n\n\n" + METHOD,
    "b28 a builtin rebound through globals()": "globals()[\"property\"] = id\n\n\n" + METHOD,
    "b29 a builtin rebound through the builtins module, aliased": "import builtins as b\nb.property = id\n\n\n" + METHOD,
    "b30 a builtin rebound by a match-mapping rest": "match {}:\n    case {**property}:\n        pass\n\n\n" + METHOD,
    "b31 a builtin decorator other than property/staticmethod/classmethod": METHOD.replace("@property", "@print"),
    "b32 a repo_root that isn't astryx.paths'": ROOTED.format("zzpkg.mod_iii"),
    "b33 a repo_root the file redefines": ROOTED.format("astryx.paths").replace("\nREPO", "\ndef repo_root(f):\n    return f\n\n\nREPO"),
}

try:
    with fixture_db() as fx:
        DSN = fx["dsn"]
        with psycopg.connect(DSN, autocommit=True) as c:
            # ── C: the closure ────────────────────────────────────────────────────────────────────────────────────
            for label, name, where in (
                    ("C1 an own def under any filename", "zz_own", "triggers/owner/anything_named.py"),
                    ("C2 (i) `from M import a` registers ALL of M (the other def too)", "zz_i2", "triggers/a_i/i.py"),
                    ("C3 (ii) an alias registers the def's name", "zz_ii", "triggers/a_ii/ii.py"),
                    ("C4 (iii) `import M` registers M's triggers", "zz_iii", "triggers/a_iii/iii.py"),
                    ("C5 transitive: file → mid → deep", "zz_deep", "triggers/a_t/t.py"),
                    ("C6 `from pkg import submodule` imports the submodule (a2 R2)", "zz_leaf", "triggers/a_sub/sub.py"),
                    ("C6 ...the real shim in that form: `from astryx.pulse.shipped_triggers import context_compact`",
                     "context_compact", "triggers/a_sub/cc_submodule_form.py"),
                    ("C7 the sys.path idiom: an inserted dir is searched first, as at runtime", "zz_side",
                     "triggers/a_path/p.py"),
                    ("C8 an `if __name__ == \"__main__\":` block is dead under discover, not blind", "zz_main",
                     "triggers/a_main/m.py"),
                    ("C9 the init.sh shim under another agent and filename", "pr_review", "triggers/umair/my_review.py"),
                    ("C10 the standalone-fallback idiom (`try: from astryx import trigger` / `except ImportError`) is "
                     "the plain import, not blind", "zz_fb", "triggers/a_fb/fb.py"),
                    ("C11 an import of a module that isn't local (stdlib) inside a top-level if is not blind",
                     "zz_std", "triggers/a_std/std.py"),
                    ("C12 a builtin decorator (`@property`, `@staticmethod`) on a method is not blind", "zz_cls",
                     "triggers/a_cls/cls.py")):
                rc, out, err = state(name, dsn=DSN)
                want(f"{label} → installed (exit 0), naming {where}", rc == 0 and out == f"installed {where}",
                     f"rc={rc} {out} {err}")
            rc, out, _ = state("zz_alias", dsn=DSN)
            want("C3 ...and the ALIAS is not a trigger name (absent)", rc == 2 and out.startswith("absent"), out)
            # ── S: states, retirement per target ───────────────────────────────────────────────────────────────────
            rc, out, err = state("zz_none", dsn=DSN)
            want("S1 a name nothing defines → absent, exit 2 (control)", rc == 2 and out.startswith("absent"),
                 f"{rc} {out} {err}")
            put("triggers/memory/.retired/zz_mem", "retired by the trigger tool\n")
            rc, out, _ = state("zz_mem", dsn=DSN)
            want("S2 another agent's tombstoned copy retires only THAT copy: seed's answer is absent (a3 BC-1)",
                 rc == 2 and out.startswith("absent"), f"{rc} {out}")
            put("triggers/seed/.retired/zz_mem", "retired by the trigger tool\n")
            rc, out, _ = state("zz_mem", dsn=DSN)
            want("S2 ...seed's own tombstone → retired, exit 1, naming it",
                 rc == 1 and "triggers/seed/.retired/zz_mem" in out, f"{rc} {out}")
            put("triggers/umair/mem_copy.py", TRIG + DEF.format("zz_mem"))
            rc, out, _ = state("zz_mem", dsn=DSN)
            want("S2 ...an untombstoned copy anywhere → installed (the duplicate check stays global)",
                 rc == 0 and out == "installed triggers/umair/mem_copy.py", f"{rc} {out}")
            # ── H: a cog org's triggers are its HOME's, never the code tree's (the pulse's ESTATE; S7b) ──────────────
            reg_d = Path(tempfile.mkdtemp(prefix="tnames-cog-"))
            try:
                homes = {}
                for o in ("fxh", "fxh2"):
                    h = reg_d / f"home-{o}"
                    (h / "triggers" / "seed").mkdir(parents=True)
                    (h / ".astryx").write_text("astryx home\n")
                    (h / ".env").write_text(f"ASTRYX_DSN={NODSN}\nASTRYX_ORG={o}\n")
                    homes[o] = h
                (homes["fxh"] / "triggers" / "seed" / "home_only.py").write_text(TRIG + DEF.format("zz_homeonly"))
                put("triggers/seed/tree_only.py", TRIG + DEF.format("zz_treeonly"))
                (reg_d / "cog.json").write_text(json.dumps({"orgs": {o: {"home": str(h), "db": f"fxtn_{o}"}
                                                                     for o, h in homes.items()}}))
                henv = {**{k: v for k, v in os.environ.items() if k != "ASTRYX_DSN"},
                        "ASTRYX_COG_REGISTRY": str(reg_d / "cog.json"), "ASTRYX_HOME": str(homes["fxh"])}
                rc, out, err = state("zz_homeonly", dsn=DSN, env=dict(henv))
                want("H1 a name only the org's HOME/triggers defines → installed, naming its file (the pulse's ESTATE)",
                     rc == 0 and out == "installed triggers/seed/home_only.py", f"rc={rc} {out} {err}")
                rc, out, err = state("zz_treeonly", dsn=DSN, env=dict(henv))
                want("H2 ...and one only the CODE tree's triggers/ defines is NOT the org's (absent)",
                     rc == 2 and out.startswith("absent"), f"rc={rc} {out} {err}")
                rc, out, err = state("zz_treeonly", dsn=DSN)
                want("H3 control: with no registry (one org) the tree IS the estate → installed", rc == 0
                     and out == "installed triggers/seed/tree_only.py", f"rc={rc} {out} {err}")
                rc, out, err = state("zz_homeonly", dsn=DSN, env={k: v for k, v in henv.items() if k != "ASTRYX_HOME"})
                want("H4 the registry and NO HOME carried: whose triggers is unknown → deferred (exit 3), never a crash",
                     rc == 3 and out.startswith("deferred") and "ASTRYX_HOME" in out, f"rc={rc} {out} {err}")
            finally:
                import shutil as _sh
                _sh.rmtree(reg_d, ignore_errors=True)
                (T / "triggers" / "seed" / "tree_only.py").unlink(missing_ok=True)
            # ── L: legacy rows ──────────────────────────────────────────────────────────────────────────────────────
            c.execute("INSERT INTO triggers (agent, name, schedule, kind, check_src, next_fire) VALUES "
                      "('ghost', 'zz_legacy', '* * * * *', 'python', 'triggers/ghost/gone.py::zz_legacy', now()), "
                      "('ghost', 'zz_hb', '* * * * *', 'heartbeat', NULL, now())")
            rc, out, _ = state("zz_legacy", dsn=DSN)
            want("L1 a python row with no file and no tombstone → DEFERRED (exit 3), naming the agent and both exits",
                 rc == 3 and "LEGACY" in out and "ghost" in out and "trigger action=retire name=zz_legacy" in out
                 and "./init.sh --reinstall zz_legacy" in out, f"{rc} {out}")
            put("triggers/ghost/.retired/zz_legacy", "retired by the trigger tool\n")
            rc, out, _ = state("zz_legacy", dsn=DSN)
            want("L1 ...its tombstone settles it: absent", rc == 2 and out.startswith("absent"), f"{rc} {out}")
            rc, out, _ = state("zz_hb", dsn=DSN)
            want("L2 a NON-python row is never legacy (a2 G3): absent", rc == 2 and out.startswith("absent"), f"{rc} {out}")
            # L3: the row read itself, IN THIS PROCESS on the stamped fixture (sqlguard credits the repo's own file; the
            # CLI above runs a tree copy): a python row → its agent; none → []; a heartbeat row is never returned
            import importlib.util
            _spec = importlib.util.spec_from_file_location(
                "trigger_names_rows", os.environ.get("TRIGGER_NAMES_SRC") or REPO / "src/astryx/core/trigger_names.py")
            _tn = importlib.util.module_from_spec(_spec)
            _spec.loader.exec_module(_tn)
            _was = os.environ.get("ASTRYX_DSN")  # org-home: fixture-bound: saved to restore after the test binds its fixture
            os.environ["ASTRYX_DSN"] = DSN
            try:
                one, none, hb = (_tn._python_rows(n, T) for n in ("zz_legacy", "zz_none", "zz_hb"))
            finally:
                os.environ.pop("ASTRYX_DSN", None) if _was is None else os.environ.update(ASTRYX_DSN=_was)
            want("L3 the python-row read: ≥1 row → its agent, 0 rows → [], a heartbeat row never (W: both counts)",
                 one == ["ghost"] and none == [] and hb == [], f"{one} {none} {hb}")
            # ── D: the table unreadable ────────────────────────────────────────────────────────────────────────────
            rc, out, _ = state("zz_none", dsn=NODSN)
            want("D1 the table unreadable → a would-be-absent name DEFERS", rc == 3 and "can't be read" in out,
                 f"{rc} {out}")
            rc, out, _ = state("zz_own", dsn=NODSN)
            want("D1 ...an installed one still reads installed", rc == 0, f"{rc} {out}")
            # ── E: no .env, no DSN ──────────────────────────────────────────────────────────────────────────────────
            bare = {k: v for k, v in os.environ.items() if k != "ASTRYX_DSN"}
            rc, out, err = state("zz_none", env=bare)
            want("E1 no .env and no ASTRYX_DSN: it answers (deferred), never a crash (a4 #49617)",
                 not (T / ".env").exists() and rc == 3 and out.startswith("deferred"), f"{rc} {out} {err}")
            # ── B: blind → deferred (a1 BC-1), one at a time ───────────────────────────────────────────────────────
            put("zzpkg/never_imported.py", "")
            for i, (label, body) in enumerate(BLIND.items()):
                f = put(f"triggers/blind/b{i}.py", body)
                rc, out, _ = state("zz_none", dsn=DSN)
                nrc, _n = names_cli(f)
                want(f"B {label} → BLIND: zz_none DEFERS naming the file and its exits, and `names` exits 3",
                     rc == 3 and f"triggers/blind/b{i}.py" in out and "fix or move that file" in out
                     and "./init.sh --reinstall zz_none" in out and nrc == 3, f"rc={rc} names_rc={nrc} {out[:160]}")
                f.unlink()
            rc, out, _ = state("zz_none", dsn=DSN)
            want("B control: with the blind file gone, zz_none is absent again", rc == 2, f"{rc} {out}")
            rc, out, _ = state("zz_b15", dsn=DSN)
            put("triggers/blind/b15.py", BLIND["b15 a file that doesn't parse"])
            rc, out, _ = state("zz_b15", dsn=DSN)
            want("B15 ...a file that doesn't parse still counts its own `def` names (F2): installed",
                 rc == 0 and "triggers/blind/b15.py" in out, f"{rc} {out}")
            (T / "triggers/blind/b15.py").unlink()
    # ── P: parity with discover() ──────────────────────────────────────────────────────────────────────────────
    bad = []
    for f in sorted((T / "triggers").glob("*/*.py")):
        nrc, mine = names_cli(f)
        theirs = discover(f)
        if nrc != 0 or mine != theirs:
            bad.append(f"{f.relative_to(T)}: model {sorted(mine or [])} rc={nrc}, discover {sorted(theirs or [])}")
    want(f"P1 names == discover for every fixture file ({len(list((T / 'triggers').glob('*/*.py')))})", not bad,
         "; ".join(bad[:4]))
    rc, mine = names_cli(T / "triggers/a_root/r.py")
    want("P3 repo_root(__file__) reads as the directory it is at runtime", rc == 0 and mine == {"zz_side"}, f"{rc} {mine}")
    from astryx.core import trigger_names as TN
    hidden = {f.stem: b for f in sorted((REPO / "src/astryx/pulse/shipped_triggers").glob("*.py")) if (b := TN.names(f).blind)}
    want("P4 every shipped trigger file reads whole: one that doesn't stops the installer for all of them", not hidden, str(hidden)[:400])
    live = sorted((ESTATE / "triggers").glob("*/*.py"))
    if live:
        import importlib.util
        spec = importlib.util.spec_from_file_location("tn_under_test", T / "src/astryx/core/trigger_names.py")
        tn = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tn)
        bad, blind = [], []
        for f in live:
            r = tn.names(f, REPO)
            if r.blind:
                blind.append(f"{f.relative_to(REPO)}: {r.blind[0]}")
                continue
            theirs = discover(f, REPO)
            if theirs is not None and r.names != theirs:
                bad.append(f"{f.relative_to(REPO)}: model {sorted(r.names)} discover {sorted(theirs)}")
        print(f"  ..  live corpus: {len(live)} files, {len(blind)} blind" + (f" ({'; '.join(blind[:3])})" if blind else ""))
        want(f"P2 names == discover over the LIVE corpus ({len(live)} files; blind ones defer, never mis-read)", not bad,
             "; ".join(bad[:4]))
    else:
        print("  ..  P2 not run: no live triggers/ here (the fixture parity P1 still ran)")
except FixtureUnavailable as e:
    print(f"SKIP: no fixture database ({e}). Nothing was verified here.")
    sys.exit(77)
finally:
    import shutil
    shutil.rmtree(T, ignore_errors=True)

if fails:
    print(f"FAIL: {len(fails)} arm(s)")
    sys.exit(1)
print("PASS: trigger names are the pulse's (closure, alias, submodule, sys.path idiom), retired per target, legacy and "
      "the unreadable defer, and the model matches discover()")
