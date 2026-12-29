#!/usr/bin/env python3
"""Oracle for plan-11324 S3a, THE ORG IS ITS HOME (design #58435 items 1-7; a1 BC-S1 #58437/#58439; a2 BC-S2
#58452/#58453/#58454; a3 BC-S3 #58597/#58598), on a TWO-org fixture registry and an ESTATE-FREE checkout
(tests/org_home_fixture.py). Every child runs from the fixture checkout's code, with a clean environment.

  H1 ABSENCE FAILS CLOSED: from cwd=/ and from the checkout, ASTRYX_HOME unset: config.dsn(), `bash -c 'source .env'`
     and a home.mjs read all exit non-zero, and open no connection.
  H2 THE RUNGS: the env rung binds B; the marker rung binds B from a non-git cwd; an UNregistered ASTRYX_HOME is
     refused; the checkout rung is never taken.
  H3 CORRECTION 2 (the disagreeing pair): ASTRYX_HOME=B with ASTRYX_DSN = A's database → non-zero, refused before
     any connection, in config.dsn(), in home.mjs, AND in a private resolver's replacement (pulse's import-time DSN:
     BC-S1(2)'s arm); a file-only one (econ._dsn) never consults the environment and binds B's own database. The same
     pair with a FIXTURE DSN connects (a real fixture database).
  H4 CORRECTION 1: (ii) an org whose database is the superuser's NAME is refused; (iii) with ASTRYX_DSN unset and
     PGHOST+PGUSER set, `psql ""` reaches no registry org's database; (i) the built environment holds no PG* name.
  H5 THE LAW IS THE ORG'S (BC-S2 arm a): spawn.sh --render for an org-B agent writes a CLAUDE.md whose law section
     is byte-equal to HOME-B/local.md, and the render FAILS when B has no local.md (A's law is never a fallback).
  H6 UNITS (BC-S3(2)): the units B renders run through the builder, carry ASTRYX_HOME=B, no PassEnvironment, no
     ImportEnvironment, no PG*, and no EnvironmentFile but B's own .env.
  H7 A MALFORMED REGISTRY FAILS, never reads as absent: config.dsn exits 1 (not a LookupError skip), home.mjs throws,
     spawn refuses, and the guards' predicate exits 2 even when judging it CRASHES (never 1, which reads one org).
  H11 A CHECK IS ITS ORG'S FILE: pulse_run, started from the checkout, runs the file under the org's HOME.
  H8 ONE ORG: with no registry (and with a ONE-entry registry) orgs.multi is false and the resolver is the old one.
     One org that isn't the primary is a cog, never the checkout.
  H9 BACKUP IS THE ORG'S (BC-S2 arm b): scripts/backup.sh run for org A (pg_dump/pg_dumpall/pg_isready are PATH
     shims: no real dump) dumps A's DSN into HOME-A/backups and rotates ONLY A's: B's dumps are untouched (names,
     sizes, mtimes), and the checkout gets no backups/. Positive control: A's own old dumps WERE rotated. Its
     turns retention runs with the code tree's astryx from HOME-A's cwd (seed #61553: it was skipped)
  H10 RESTORE-VERIFY IS THE ORG'S (plan-10224 add-org-parity, seed #61511): scripts/restore_verify.sh for org A (psql
     and pg_restore are logging PATH shims, docker absent: the drill reads NOT RUN) connects ONLY to A's database and
     its scratch, named for A's (<A's db>_restorecheck, which it CREATEs and DROPs), never B's, never the primary's
     fixed astryx_restorecheck; it reads A's newest dump and stamps HOME-A/backups/.last-restore-ok
Seams: org_home_fixture.SEAMS (a mutant subject copied over its file in the checkout): ORG_HOME_CONFIG_SRC,
ORG_HOME_PATHS_SRC, ORG_HOME_ORGS_SRC, ORG_HOME_MJS_SRC, ORG_HOME_SPAWN_SRC, ORG_HOME_INIT_SRC, ORG_HOME_BACKUP_SRC,
ORG_HOME_RESTORE_SRC (H10).
Exit 0 · 1 · 77 (no DB / no git).
"""
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import time
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "src"))
from org_home_fixture import FixtureUnavailable, OrgHomes  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        fails.append(name)
        if detail:
            print(f"        {detail}")


def py(fx, code, env, cwd):
    """`code` under the fixture checkout's interpreter and src/, as a separate process."""
    return subprocess.run([str(fx.co / "venv" / "bin" / "python"), "-B", "-c",
                           f"import sys; sys.path.insert(0, {str(fx.co / 'src')!r})\n" + code],
                          env=env, cwd=cwd, capture_output=True, text=True, timeout=60)


def node(fx, code, env, cwd):
    return subprocess.run(["node", "--input-type=module", "-e", code], env=env, cwd=cwd, capture_output=True,
                          text=True, timeout=60)


DSN_PROBE = "from astryx import config\nprint('DSN-OF', config.dsn())"
HOME_PROBE = "from astryx import paths\nh, why = paths.resolve_home()\nprint('HOME', h, why)"


def arms(fx):
    co, A, B = fx.co, fx.home["a"], fx.home["b"]
    homemjs = (co / "channel" / "home.mjs").as_uri()
    mjs_read = f"const m = await import({homemjs!r}); console.log('DSN-OF', m.dsn())"

    print("H1 ABSENCE FAILS CLOSED (ASTRYX_HOME unset):")
    for where, cwd in (("cwd=/", "/"), ("cwd=the estate-free checkout", str(co))):
        env = fx.env()
        r = py(fx, DSN_PROBE, env, cwd)
        check(f"[{where}] config.dsn() exits non-zero (no HOME), never a checkout DSN",
              r.returncode != 0 and "DSN-OF" not in r.stdout and "NoHome" in r.stderr, (r.stdout + r.stderr)[-300:])
        r = subprocess.run(["bash", "-c", "source .env"], env=env, cwd=cwd, capture_output=True, text=True)
        check(f"[{where}] `bash -c 'source .env'` exits non-zero (the checkout carries no .env)", r.returncode != 0)
        r = node(fx, mjs_read, env, cwd)
        check(f"[{where}] a home.mjs read throws", r.returncode != 0 and "DSN-OF" not in r.stdout
              and "registered HOME" in r.stderr, (r.stdout + r.stderr)[-300:])

    print("\nH2 THE RUNGS:")
    r = py(fx, HOME_PROBE, fx.env(ASTRYX_HOME=str(B)), "/")
    check("the env rung binds B (a registered HOME, whatever checkout runs the code)",
          r.stdout.strip() == f"HOME {B} env", (r.stdout + r.stderr)[-300:])
    r = py(fx, DSN_PROBE, fx.env(ASTRYX_HOME=str(B)), "/")
    check("...and config.dsn() reads B's .env", r.stdout.strip() == f"DSN-OF {fx.dsn['b']}", (r.stdout + r.stderr)[-300:])
    sub = B / "work" / "deeper"
    sub.mkdir(parents=True)
    r = py(fx, HOME_PROBE, fx.env(), str(sub))
    check("the marker rung binds B from a non-git cwd under it", r.stdout.strip() == f"HOME {B} marker",
          (r.stdout + r.stderr)[-300:])
    stray = fx.t / "stray"
    stray.mkdir()
    (stray / ".astryx").write_text("astryx home\n")
    r = py(fx, HOME_PROBE, fx.env(ASTRYX_HOME=str(stray)), str(stray))
    check("an UNregistered ASTRYX_HOME (and its marker) is refused", r.returncode != 0 and "NoHome" in r.stderr,
          (r.stdout + r.stderr)[-300:])
    r = py(fx, HOME_PROBE, fx.env(ASTRYX_HOME=str(co)), str(co))
    check("ASTRYX_HOME = the checkout itself is refused (the checkout rung never serves a cog of several orgs)",
          r.returncode != 0 and "NoHome" in r.stderr, (r.stdout + r.stderr)[-300:])

    print("\nH3 CORRECTION 2 (an environment DSN that disagrees with the HOME):")
    bad = fx.env(ASTRYX_HOME=str(B), ASTRYX_DSN=fx.dsn["a"])
    r = py(fx, DSN_PROBE, bad, "/")
    check("ASTRYX_HOME=B + A's DSN: config.dsn() exits non-zero with ForeignDSN, no DSN handed out",
          r.returncode != 0 and "ForeignDSN" in r.stderr and "DSN-OF" not in r.stdout, (r.stdout + r.stderr)[-300:])
    r = node(fx, mjs_read, bad, "/")
    check("...home.mjs refuses the same pair", r.returncode != 0 and "correction 2" in r.stderr,
          (r.stdout + r.stderr)[-300:])
    # pulse reads its DSN when used, never at import (a4154b8: a tree with no DSN must still import it), so the refusal
    # is at first use; the bare import succeeding under the same pair keeps the probe below from passing vacuously.
    r = py(fx, "import astryx.pulse.pulse\nprint('IMPORTED')", bad, "/")
    check("...pulse.py still IMPORTS under the pair (its DSN is read when used, not at import)",
          r.returncode == 0 and "IMPORTED" in r.stdout, (r.stdout + r.stderr)[-400:])
    r = py(fx, "import astryx.pulse.pulse as p\nprint('DSN-OF', p.DSN)", bad, "/")
    check("...pulse.py's DSN (a1's private resolver, now routed) refuses it at first use",
          r.returncode != 0 and "ForeignDSN" in r.stderr and "DSN-OF" not in r.stdout, (r.stdout + r.stderr)[-400:])
    r = py(fx, "from astryx.econ import econ\nprint('DSN-OF', econ._dsn())", bad, "/")
    # econ never read the environment (main: the checkout's .env only) and still doesn't (env_first=False): A's DSN in
    # its environment is never consulted, so the pair can't disagree. Its census site was the CHECKOUT read; routed, it
    # binds the HOME's own database (the estate-free checkout has no .env: a checkout read fails here)
    check("...econ._dsn (a file-only census site) binds HOME-B's database, never the environment's A",
          r.returncode == 0 and f"DSN-OF {fx.dsn['b']}" in r.stdout and fx.db["a"] not in r.stdout,
          (r.stdout + r.stderr)[-400:])
    from astryx.security.sqlguard.fixture import fixture_db
    with fixture_db() as f:
        code = DSN_PROBE + "\nimport psycopg\nwith psycopg.connect(config.dsn(), connect_timeout=5) as c:\n" \
               "    print('DB', c.execute('select current_database()').fetchone()[0])"
        r = py(fx, code, fx.env(ASTRYX_HOME=str(B), ASTRYX_DSN=f["dsn"]), "/")
        check("positive control: ASTRYX_HOME=B + a FIXTURE DSN connects (the oracles' binding still works)",
              r.returncode == 0 and "DB astryx_fx_" in r.stdout, (r.stdout + r.stderr)[-300:])

    print("\nH4 CORRECTION 1 (libpq's own fallbacks):")
    with OrgHomes(user_db_for="b") as fx2:
        r = py(fx2, DSN_PROBE, fx2.env(ASTRYX_HOME=str(fx2.home["b"])), "/")
        check("(ii) an org whose registry database is the superuser's NAME is refused",
              r.returncode != 0 and "correction 1" in r.stderr, (r.stdout + r.stderr)[-300:])
        r = py(fx2, DSN_PROBE, fx2.env(ASTRYX_HOME=str(fx2.home["a"])), "/")
        check("...for EVERY org on that registry (the default database is the whole host's)",
              r.returncode != 0 and "correction 1" in r.stderr, (r.stdout + r.stderr)[-300:])
    pg = {"PGHOST": fx.parts.get("host", "127.0.0.1"), "PGUSER": fx.parts["user"]}
    if fx.parts.get("port"):
        pg["PGPORT"] = str(fx.parts["port"])
    r = subprocess.run(["psql", "", "-w", "-tAc", "select current_database()"], env=fx.env(ASTRYX_HOME=str(B), **pg),
                       cwd="/", capture_output=True, text=True, timeout=30)
    reached = r.stdout.strip()
    check("(iii) ASTRYX_DSN unset, PGHOST+PGUSER set: `psql \"\"` reaches no registry org's database",
          reached not in (fx.db["a"], fx.db["b"]), reached or r.stderr[-200:])
    check("...positive control: what it reached (if anything) is libpq's user-named default, which (ii) forbids",
          reached in ("", fx.parts["user"]), reached)
    r = py(fx, "from astryx import orgenv\nfrom pathlib import Path\nimport os\n"
               f"e = orgenv.build(dict(os.environ), Path({str(B)!r}), 'fx-agent')\n"
               "print('NAMES', sorted(e))", fx.env(**pg, PGDATABASE="astryx", PGSERVICE="x", ASTRYX_HOME=str(B)), "/")
    names = r.stdout.split("NAMES", 1)[-1]
    check("(i) the built environment holds no PG* name, though PGHOST/PGUSER/PGDATABASE/PGSERVICE were inherited",
          r.returncode == 0 and "PG" not in names and "'ASTRYX_HOME'" in names, (r.stdout + r.stderr)[-300:])

    print("\nH5 THE LAW IS THE ORG'S (spawn.sh --render, an org-B agent):")
    spawn = co / "scripts" / "spawn.sh"
    (B / "agents" / "fxorgb-agent.md").write_text("# fxorgb-agent\nA fixture resident of fixture org b.\n")
    out = fx.t / "render-b"
    r = subprocess.run(["bash", str(spawn), "--render", "fxorgb-agent", str(out)], env=fx.env(ASTRYX_HOME=str(B)),
                       cwd="/", capture_output=True, text=True, timeout=120)
    md = (out / "CLAUDE.md").read_bytes() if (out / "CLAUDE.md").is_file() else b""
    law = md.split(b"## The law (local.md)\n", 1)[-1] if b"## The law (local.md)\n" in md else None
    check("the render succeeds for B's agent, found in B's agents/ (the checkout has none)", r.returncode == 0,
          (r.stdout + r.stderr)[-400:])
    check("its law section is byte-equal to HOME-B/local.md", law == (B / "local.md").read_bytes(), repr(law)[:200])
    mcp = json.loads((out / ".mcp.json").read_text()) if (out / ".mcp.json").is_file() else {}
    st = json.loads((out / ".claude" / "settings.json").read_text()) if (out / ".claude/settings.json").is_file() else {}
    check("its channel server and settings carry ASTRYX_HOME = B, never the checkout",
          mcp.get("mcpServers", {}).get("astryx", {}).get("env", {}).get("ASTRYX_HOME") == str(B)
          and st.get("env", {}).get("ASTRYX_HOME") == str(B), f"{mcp.get('mcpServers', {}).get('astryx')}")
    (A / "agents" / "fxorga-agent.md").write_text("# fxorga-agent\n")
    (A / "local.md").unlink()
    r = subprocess.run(["bash", str(spawn), "--render", "fxorga-agent", str(fx.t / "render-a")],
                       env=fx.env(ASTRYX_HOME=str(A)), cwd="/", capture_output=True, text=True, timeout=120)
    check("an org with NO local.md fails its render (never another org's law as a fallback)",
          r.returncode != 0 and not (fx.t / "render-a" / ".mcp.json").exists(), (r.stdout + r.stderr)[-300:])
    r = subprocess.run(["bash", str(spawn), "--render", "fxorgb-agent", str(fx.t / "render-x")],
                       env=fx.env(ASTRYX_HOME=str(A)), cwd="/", capture_output=True, text=True, timeout=120)
    check("org A cannot render org B's agent (the roster is the HOME's)", r.returncode != 0, (r.stdout + r.stderr)[-300:])

    print("\nH6 UNITS (init.sh units() for org B):")
    import re
    block = re.search(r"^units\(\) \{.*?^\}$", (co / "init.sh").read_text(), re.S | re.M).group(0)
    (co / "units_fx.sh").write_text("die() { echo \"$*\" >&2; exit 1; }\n_docker_host_ip() { echo 172.17.0.1; }\n"
                                    + block + "\nUNITS_DIR=units_fx_out units\n")
    r = subprocess.run(["bash", "-euo", "pipefail", "units_fx.sh"], env=fx.env(ASTRYX_HOME=str(B)), cwd=co,
                       capture_output=True, text=True, timeout=60)
    units = {p.name: p.read_text() for p in (co / "units_fx_out").glob("*")} if (co / "units_fx_out").is_dir() else {}
    svc = {n: u for n, u in units.items() if n.endswith(".service")}
    check("units() renders for B (rc 0, its own pulse and residents: S3b's @<org> files)", r.returncode == 0
          and {f"astryx-pulse@{fx.org['b']}.service", f"astryx-residents@{fx.org['b']}.service"} <= set(svc),
          f"rc {r.returncode} {sorted(units)} {r.stderr[-300:]}")
    exe = [ln for u in svc.values() for ln in u.splitlines() if ln.startswith("ExecStart=")]
    check("every ExecStart runs through the builder (orgenv exec --home B)",
          exe and all(f"src/astryx/orgenv.py exec --home {B} -- " in ln for ln in exe), "\n".join(exe)[:400])
    check("every unit carries ASTRYX_HOME=B and none the checkout",
          all(f"Environment=ASTRYX_HOME={B}\n" in u for u in svc.values())
          and not any(f"ASTRYX_HOME={co}\n" in u for u in svc.values()))
    flat = "\n".join(units.values())
    check("no PassEnvironment, no ImportEnvironment, no PG* anywhere",
          not re.search(r"^(PassEnvironment|ImportEnvironment)=|\bPG[A-Z]+=", flat, re.M))
    envfiles = re.findall(r"^EnvironmentFile=-?(.*)$", flat, re.M)
    check("the only EnvironmentFile a unit may name is B's own .env", all(e == f"{B}/.env" for e in envfiles),
          str(envfiles))

    print("\nH7 A MALFORMED REGISTRY FAILS (never read as absent):")
    good = fx.reg.read_text()
    fx.reg.write_text("{not json")
    try:
        r = py(fx, DSN_PROBE, fx.env(ASTRYX_HOME=str(B), ASTRYX_DSN=fx.dsn["b"]), "/")
        check("config.dsn() exits non-zero with RegistryError (a RuntimeError: never an oracle's LookupError skip)",
              r.returncode != 0 and "RegistryError" in r.stderr, (r.stdout + r.stderr)[-300:])
        r = node(fx, mjs_read, fx.env(ASTRYX_HOME=str(B)), "/")
        check("home.mjs throws on it", r.returncode != 0 and "malformed" in r.stderr, (r.stdout + r.stderr)[-200:])
        r = subprocess.run(["bash", str(spawn), "--render", "fxorgb-agent", str(fx.t / "render-m")],
                           env=fx.env(ASTRYX_HOME=str(B)), cwd="/", capture_output=True, text=True, timeout=60)
        check("spawn.sh refuses on it", r.returncode != 0 and not (fx.t / "render-m").exists(),
              (r.stdout + r.stderr)[-200:])
        # a registry the parser can't even finish (nested past python's recursion limit: RecursionError, not a
        # ValueError). Python's own crash exit is 1, which every shell guard reads as "one org": it must say 2.
        fx.reg.write_text('{"orgs": ' + "[" * 100000)
        r = subprocess.run([str(co / "venv" / "bin" / "python"), "-B", str(co / "src" / "astryx" / "orgs.py"), "multi"],
                           env=fx.env(), cwd="/", capture_output=True, text=True, timeout=60)
        check("the guards' predicate (orgs.py multi) REFUSES (2) a registry it can't judge, never 1 (= one org)",
              r.returncode == 2, f"rc {r.returncode} {r.stderr[-200:]}")
    finally:
        fx.reg.write_text(good)

    print("\nH11 A CHECK IS ITS ORG'S FILE:")
    for home, word in ((co, "the checkout's"), (B, "B's")):
        (home / "triggers" / "seed").mkdir(parents=True, exist_ok=True)
        (home / "triggers" / "seed" / "fxhelp.py").write_text(f"WORD = {word!r}\n")
        (home / "triggers" / "seed" / "fxboth.py").write_text("from triggers.seed.fxhelp import WORD\ndef fxboth(ctx):\n    return WORD\n")
    (B / "triggers" / "seed" / "fxonly.py").write_text("def fxonly(ctx):\n    return 'only in B'\n")
    (co / "triggers" / "seed" / "fxprimary.py").write_text("WORD = 1\n")
    (B / "triggers" / "seed" / "fxlacks.py").write_text("def fxlacks(ctx):\n    try:\n        from triggers.seed import fxprimary\n"
                                                        "    except ImportError:\n        return 'none'\n    return fxprimary.__file__\n")
    said = {}
    for n in ("fxboth", "fxonly", "fxlacks"):
        r = subprocess.run([str(co / "venv" / "bin" / "python"), str(co / "src" / "astryx" / "pulse" / "pulse_run.py"),
                            f"triggers/seed/{n}.py", n], input='{"state": {}}', cwd=co, capture_output=True, text=True, timeout=60,
                           env=fx.env(ASTRYX_HOME=str(B)))
        said[n] = json.loads(r.stdout)["fire"] if r.returncode == 0 else r.stderr[-200:]
    check("org B's pulse runs B's file and B's helper where the checkout has one of the same name, and one only B has",
          (said["fxboth"], said["fxonly"]) == ("B's", "only in B"), str(said))
    check("a helper only the checkout has is no helper of B's: ImportError, never the primary's file", said["fxlacks"] == "none", str(said))
    shutil.rmtree(co / "triggers", ignore_errors=True)

    print("\nH8 ONE ORG:")
    one = fx.t / "one.json"
    one.write_text(json.dumps({"orgs": {"fxa": {"home": str(co), "db": fx.db["a"], "primary": True}}}))   # the checkout's own
    for label, regpath in (("no registry file", fx.t / "absent.json"), ("a ONE-entry registry", one)):
        r = py(fx, "from astryx import orgs\nprint('MULTI', orgs.multi())\n" + HOME_PROBE,
               fx.env(ASTRYX_COG_REGISTRY=str(regpath)), str(co))
        check(f"[{label}] multi is false and the checkout rung serves, as before",
              "MULTI False" in r.stdout and f"HOME {co} checkout" in r.stdout, (r.stdout + r.stderr)[-300:])
    one.write_text(json.dumps({"orgs": {"fxb": {"home": str(B), "db": fx.db["b"]}}}))       # a cog of equals, its first org
    r = py(fx, "from astryx import orgs\nprint('MULTI', orgs.multi())\n" + HOME_PROBE,
           fx.env(ASTRYX_COG_REGISTRY=str(one)), str(co))
    check("but one org that is NOT the primary is a cog: the checkout never serves as its home",
          "MULTI True" in r.stdout and f"HOME {co} checkout" not in r.stdout, (r.stdout + r.stderr)[-300:])


    print("\nH9 BACKUP IS THE ORG'S (scripts/backup.sh for org A, KEEP=3):")
    shim = fx.t / "pgshim"
    shim.mkdir()
    rec = fx.t / "pg_dump.dsn"
    for name, body in (("pg_isready", "exit 0"),
                       ("pg_dump", f'printf "%s" "$2" > {str(rec)!r}; printf "PGDMP fixture"'),
                       ("pg_dumpall", "echo 'CREATE ROLE fxorg_role;'")):
        # each stand-in answers --version with a version, so backup.sh's host_pg_ok keeps the host shim (medic #66296)
        (shim / name).write_text(f'#!/bin/sh\n[ "$1" = --version ] && {{ echo "{name} (PostgreSQL) 99"; exit 0; }}\n{body}\n')
        (shim / name).chmod(0o755)
    olds = {}
    for o in ("a", "b"):
        bk = fx.home[o] / "backups"
        bk.mkdir()
        for i in range(6):
            for ext in ("dump", "state.tgz", "roles.sql"):
                f = bk / f"astryx-20200101T0000{i:02d}.{ext}"
                f.write_text(f"old {o} {i}\n")
                os.utime(f, (1577836800 + i, 1577836800 + i))
        olds[o] = {f.name: (f.stat().st_size, f.stat().st_mtime_ns) for f in bk.iterdir()}
    # A has a plugin: running (its database open, with a row still in the -wal), accepted, with something it can fetch again
    (A / "local.md").write_text("# the law of fixture org a\n")           # H5 took it away; an org without one is INCOMPLETE
    pl = A / "plugins"
    (pl / "zzfx" / "data" / "cache").mkdir(parents=True)
    (pl / "zzfx" / "data" / "cache" / "big").write_text("x" * 2_000_000)
    entry = {"id": "zzfx", "version": "1.0.0", "enabled": True, "accepted": {"pin": "p"}, "manifest": {"id": "zzfx"}}
    (pl / "installed.json").write_text(json.dumps({"plugins": [entry], "home": ""}))
    (pl / "zzfx" / "secrets.json").write_text('{"token": "fx-token"}')
    pdb = sqlite3.connect(pl / "zzfx" / "data" / "store.db", isolation_level=None)
    pdb.execute("PRAGMA journal_mode=WAL")
    pdb.execute("CREATE TABLE m (t)")
    pdb.execute("INSERT INTO m VALUES ('kept')")
    userhome = fx.t / "userhome"          # the backup tars $HOME's agent memory: never the real user's, here
    userhome.mkdir()
    r = subprocess.run(["bash", str(co / "scripts" / "backup.sh"), "3"], cwd="/", capture_output=True, text=True,
                       timeout=300, env=fx.env(ASTRYX_HOME=str(A), HOME=str(userhome), BACKUP_DB_WAIT_S="0",
                                               PATH=f"{shim}:{os.environ.get('PATH', '/usr/bin:/bin')}"))
    check("backup.sh for A exits 0", r.returncode == 0, (r.stdout + r.stderr)[-400:])
    check("its turns retention RAN with the code tree's astryx (from HOME-A's cwd, never \"No module named 'astryx'\": "
          "a non-primary org silently skipped retention, seed #61553): the module itself ran (its fixture database is "
          "never created, so it may fail INSIDE turns_retention.py, never before it)", "No module named" not in
          r.stdout + r.stderr and ("turns retention failed" not in r.stdout + r.stderr
                                   or "astryx/core/turns_retention.py" in r.stdout + r.stderr),
          "\n".join(ln for ln in (r.stdout + r.stderr).splitlines() if "retention" in ln or "No module" in ln)[-400:])
    check("it dumped A's database (the DSN it handed pg_dump is HOME-A's)",
          rec.is_file() and rec.read_text() == fx.dsn["a"], "differs" if rec.is_file() else "pg_dump never ran")
    bka = fx.home["a"] / "backups"
    dumps = sorted(bka.glob("astryx-*.dump"))
    check("A's new dump is in HOME-A/backups (and is the pg_dump archive)",
          any(not f.name.startswith("astryx-2020") and f.read_text().startswith("PGDMP") for f in dumps),
          str([f.name for f in dumps]))
    check("positive control: A's OWN old dumps were rotated (3 of each kind kept)",
          all(len(list(bka.glob(f"astryx-*.{ext}"))) == 3 for ext in ("dump", "state.tgz", "roles.sql")),
          str(sorted(f.name for f in bka.iterdir())))
    bkb = fx.home["b"] / "backups"
    now_b = {f.name: (f.stat().st_size, f.stat().st_mtime_ns) for f in bkb.iterdir()}
    check("B's dumps are untouched (every name, size and mtime)", now_b == olds["b"],
          f"{len(now_b)} vs {len(olds['b'])}")
    check("the checkout gets no backups/ (it holds no org's state)", not (co / "backups").exists())
    art = next(f for f in bka.glob("astryx-*.state.tgz") if not f.name.startswith("astryx-2020"))
    check("what it wrote is 0600, and it leaves no staging folder", not [f.name for f in bka.iterdir()
          if not f.name.startswith("astryx-2020") and (f.stat().st_mode & 0o077 or f.name.startswith(".stage"))],
          str(sorted(f.name for f in bka.iterdir())))
    check("the stamp says OK, and the output that it is on this disk only", (bka / ".last-backup").read_text().startswith("OK ")
          and "THIS DISK ONLY" in r.stdout, r.stdout[-300:])
    check("the plugin's cache is left out aloud", "zzfx: data/cache not kept (2 MB" in r.stdout, r.stdout[-400:])
    with tarfile.open(art) as t:
        names = set(t.getnames())
        t.extract("plugins/zzfx/data/store.db", fx.t / "back", filter="data")
        kept = json.load(t.extractfile("plugins/installed.json"))["plugins"][0]
    check("A's plugin rides in the state artifact: its entry, secrets and data", {"plugins/installed.json", "plugins/zzfx/secrets.json",
          "plugins/zzfx/data/store.db"} <= names and not [n for n in names if "cache" in n or n.endswith("-wal")], str(sorted(names)))
    back = sqlite3.connect(fx.t / "back" / "plugins" / "zzfx" / "data" / "store.db")
    held = back.execute("SELECT name FROM sqlite_master").fetchall() and back.execute("SELECT t FROM m").fetchall()
    check("...the row its running database still held in the -wal is in the copy", held == [("kept",)], str(held))
    check("...and the copy carries no acceptance: restored, it has no network until the owner accepts it", "accepted" not in kept, str(kept))

    def run():
        time.sleep(1.1)                   # the artifacts are named by the second
        return subprocess.run(["bash", str(co / "scripts" / "backup.sh"), "9"], cwd="/", capture_output=True, text=True,
                              timeout=300, env=fx.env(ASTRYX_HOME=str(A), HOME=str(userhome), BACKUP_DB_WAIT_S="0",
                                                      PATH=f"{shim}:{os.environ.get('PATH', '/usr/bin:/bin')}"))   # own-env: the fixture's own (its registry), as every fx.env here
    (A / "local.md").rename(A / "local.md.off")
    (pl / "zzfx" / "data" / "torn.db").write_bytes(b"SQLite format 3\0" + b"\1" * 5000)
    n = len(list(bka.glob("astryx-*.dump")))
    r = run()
    said = (bka / ".last-backup").read_text()
    check("a source every org has is gone, and a plugin's file can't be read: INCOMPLETE, naming both, non-zero; the rest is "
          "still published", r.returncode == 3 and said.startswith("INCOMPLETE ") and "local.md" in said
          and "plugins/zzfx/data/torn.db" in said and len(list(bka.glob("astryx-*.dump"))) == n + 1, f"rc {r.returncode} {said}")
    (A / "local.md.off").rename(A / "local.md")
    (shim / "pg_dump").rename(shim / "pg_dump.off")
    (shim / "pg_dump").write_text('#!/bin/sh\n[ "$1" = --version ] && { echo "pg_dump (PostgreSQL) 99"; exit 0; }\nexit 1\n')
    (shim / "pg_dump").chmod(0o755)
    r = run()
    check("a run that dies on the way leaves RUNNING, never the verdict before it", r.returncode not in (0, 3)
          and (bka / ".last-backup").read_text().startswith("RUNNING "), f"rc {r.returncode} {(bka / '.last-backup').read_text()}")
    (shim / "pg_dump.off").rename(shim / "pg_dump")
    (pl / "zzfx" / "data" / "torn.db").unlink()
    run()
    pdb.close()

    print("\nH10 RESTORE-VERIFY IS THE ORG'S (scripts/restore_verify.sh for org A)")
    rlog = fx.t / "pg.calls"
    for name, body in (("psql", f'printf "%s\\n" "$*" >> {str(rlog)!r}; case "$*" in *count*) echo 5 ;; esac; exit 0'),
                       ("pg_restore", f'printf "pg_restore %s\\n" "$*" >> {str(rlog)!r}; '
                                     'case "$*" in --version) echo "pg_restore (PostgreSQL) 99.0" ;; esac; exit 0'),
                       ("docker", "exit 1")):
        (shim / name).write_text(f"#!/bin/sh\n{body}\n")
        (shim / name).chmod(0o755)
    r = subprocess.run(["bash", str(co / "scripts" / "restore_verify.sh")], cwd="/", capture_output=True, text=True,
                       timeout=300, env=fx.env(ASTRYX_HOME=str(A), HOME=str(userhome),
                                               PATH=f"{shim}:{os.environ.get('PATH', '/usr/bin:/bin')}"))
    calls = rlog.read_text().splitlines() if rlog.is_file() else []
    da, db_ = fx.db["a"], fx.db["b"]
    scratch = f"{da}_restorecheck"
    targets = {w.rsplit("/", 1)[1] for c in calls for w in c.split() if w.startswith("postgresql://")}
    check("it connects ONLY to A's database and A's scratch", bool(calls) and targets == {da, scratch},
          f"{sorted(targets)} rc {r.returncode} {(r.stdout + r.stderr)[-300:]}")
    check("...the scratch is named for A's database: CREATEd and DROPped as <A's db>_restorecheck",
          any(f"CREATE DATABASE {scratch}" in c for c in calls) and any(f"DROP DATABASE IF EXISTS {scratch}" in c
                                                                         for c in calls), "\n".join(calls[:4]))
    check("...never B's database, never the fixed astryx_restorecheck",
          not any(db_ in c or "astryx_restorecheck" in c for c in calls), "\n".join(calls[:6]))
    check("...it restored A's newest dump, and stamped HOME-A/backups/.last-restore-ok",
          any(c.startswith("pg_restore") and str(fx.home["a"] / "backups") in c for c in calls)
          and (fx.home["a"] / "backups" / ".last-restore-ok").is_file()
          and not (fx.home["b"] / "backups" / ".last-restore-ok").exists(), "\n".join(c for c in calls
                                                                                    if c.startswith("pg_restore")))

def main():
    try:
        with OrgHomes() as fx:
            arms(fx)
    except FixtureUnavailable as e:
        print(f"SKIP (77): {e}")
        return 77
    return 1 if fails else 0


if __name__ == "__main__":
    rc = main()
    print()
    if rc == 1:
        print(f"FAILED ({len(fails)}): " + "; ".join(fails))
    elif rc == 0:
        print("org home: a cog of several orgs binds each process to ITS org's HOME, database and law, and refuses the rest")
    sys.exit(rc)
