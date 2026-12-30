#!/usr/bin/env python3
"""The shipped triggers: the watchers astryx brings, src/astryx/pulse/shipped_triggers/*.py. The pulse runs them itself,
under the seed, so a `git pull` is all an org needs to have a new one. decide() says which of them this org runs; the pulse
acts on it and doctor prints it.

THE ORG'S OWN ALWAYS WINS, judged again on every tick: a trigger file of any agent that defines a shipped name, or a name the
shipped one REPLACES (the same job under another name), stands it down; so does a tombstone (`trigger action=retire`) of any
agent. What can't be read defers: an org file that doesn't load may define any name, and a row with no file is somebody's.

A shipped file may say, as module constants:
  REPLACES = ("usage_poll",)       names of older triggers that do this job
  def here() -> bool               whether this org or host has what it watches; one that raises is "can't tell"
  # shipped-optional: <why>        not registered: its feature installs it

THE PRIMARY'S CHECKOUT IS THE DEPLOYED TREE: the pulse reads this folder where it runs, within a minute. Another branch checked
out there deploys its triggers; work on branches in worktrees.

    python -m astryx.pulse.shipped               each shipped name, what this org does with it, and why (nothing is changed)
"""
from __future__ import annotations
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
import json
import os
import re
import runpy
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from astryx.paths import repo_root

REPO = repo_root(__file__)
SEED = "seed"
# ASTRYX_SHIPPED_DIR: an oracle's own shipped folder; check.sh and estate.gate() pin it to none, so no test runs ours unasked
DIR = Path(os.environ.get("ASTRYX_SHIPPED_DIR") or REPO / "src/astryx/pulse/shipped_triggers")
OPTIONAL = re.compile(r"^# shipped-optional:", re.M)
FILE_S, ALL_S = 3, 20                                  # one file's time to say what it is; the whole folder's (the pulse ticks each minute)
ON, OWN, RETIRED, DEFERRED, NOT_HERE, BROKEN = "on", "org's own", "retired", "deferred", "not here", "broken"


class Slow(BaseException):
    """Past FILE_S. No Exception: a file's own `except Exception` must not swallow it."""


@dataclass
class File:
    """One shipped file, as it declares itself."""
    path: str                                          # as check_src names it
    triggers: list[dict] = field(default_factory=list)  # name, schedule, note
    replaces: list[str] = field(default_factory=list)
    here: bool = True
    error: str | None = None


@dataclass
class Org:
    """What this org has of its own. Each maps a trigger's name to where it is."""
    defined: dict[str, str]                            # by a trigger file, of any agent
    retired: dict[str, str]                            # by a tombstone, of any agent
    orphans: dict[str, str]                            # python rows no file defines and no tombstone explains
    unread: list[str]                                  # trigger files that didn't load


def decide(file: File, org: Org) -> dict[str, tuple[str, str]]:
    """PURE. {name: (answer, why)} for one shipped file. A file is one job: what the org has of any of its names, or of one it
    replaces, stands all of it down; only a tombstone for one of its own names is about that name alone."""
    names = [t["name"] for t in file.triggers]
    if file.error:
        return {n: (BROKEN, file.error) for n in names or [Path(file.path).stem]}
    job = [*names, *file.replaces]

    def whole() -> tuple[str, str] | None:
        for n in file.replaces:
            if n in org.retired:
                return RETIRED, f"it replaces {n}, retired in {org.retired[n]}"
        for n in job:
            if n in org.defined:
                return OWN, f"{n} in {org.defined[n]}"
        if not file.here:
            return NOT_HERE, "this org or host has nothing for it to watch"
        for n in job:
            if n in org.orphans:
                return DEFERRED, f"a row for {n} under {org.orphans[n]} has no file: retire it there, or restore its file"
        if org.unread:
            return DEFERRED, f"it may be defined in a file that doesn't load: {', '.join(org.unread[:3])}"
        return None

    answer = whole() or (ON, file.path)
    return {n: (RETIRED, org.retired[n]) if n in org.retired else answer for n in names}


def source(check_src: str, estate: Path) -> Path:
    """The file a python trigger's check_src names: a shipped one in the code tree, any other in the org's home."""
    file = check_src.split("::")[0]
    return (REPO if file.startswith("src/") else estate) / file


def declared() -> list[File] | str:
    """Every shipped file as it declares itself, read in one child process, where one that breaks or hangs does it alone; or why
    none could be read."""
    if not DIR.is_dir():
        return f"no folder {DIR}"
    try:
        r = subprocess.run([sys.executable, "-m", "astryx.pulse.shipped", "declared"], capture_output=True, text=True, timeout=ALL_S,
                           cwd=REPO, env={**os.environ, "PYTHONPATH": f"{REPO}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"})
    except subprocess.TimeoutExpired:
        return f"not read within {ALL_S} s"
    try:
        return [File(**f) for f in json.loads(r.stdout.splitlines()[-1])]
    except (IndexError, ValueError, TypeError):
        return r.stderr.strip()[-500:] or f"exit {r.returncode}"


def _declared() -> list[dict]:
    """declared()'s child."""
    import astryx

    def slow(*_):
        raise Slow(f"no answer within {FILE_S} s")
    signal.signal(signal.SIGALRM, slow)
    out = []
    for f in sorted(DIR.glob("*.py")):
        if f.name.startswith("_") or OPTIONAL.search(f.read_text(errors="replace")):
            continue
        got = {"path": str(f.relative_to(REPO)) if f.is_relative_to(REPO) else str(f)}
        astryx._registry.clear()
        signal.alarm(FILE_S)
        try:
            mod = runpy.run_path(str(f))
            got |= {"triggers": [{k: t[k] for k in ("name", "schedule", "note")} for t in astryx._registry],
                    "replaces": list(mod.get("REPLACES", ()))}
            got["here"] = bool(mod["here"]()) if "here" in mod else True
        except BaseException as e:                     # noqa: BLE001  one file's SystemExit is its own too
            got["error"] = f"{f.name} can't say what it is: {type(e).__name__}: {str(e)[:200]}"
        finally:
            signal.alarm(0)
        out.append(got)
    return out


def org(estate: Path, files: list[tuple[str, Path, list[dict] | str]], rows: list[tuple[str, str]]) -> Org:
    """`files`: (agent, file, what the pulse's discover() said). `rows`: (agent, name) of the python rows that aren't shipped."""
    defined, unread, by = {}, [], set()
    for agent, f, found in files:
        where = f"triggers/{agent}/{f.name}"
        if isinstance(found, str):
            unread.append(where)
            continue
        for t in found:
            defined.setdefault(t["name"], where)
            by.add((agent, t["name"]))
    tombs = {(p.parent.parent.name, p.name): f"triggers/{p.parent.parent.name}/.retired/{p.name}"
             for p in sorted((estate / "triggers").glob("*/.retired/*"))}
    return Org(defined, {n: w for (_a, n), w in tombs.items()},
               {n: a for a, n in rows if (a, n) not in by and (a, n) not in tombs}, unread)


def main() -> int:
    if sys.argv[1:] == ["declared"]:
        print(json.dumps(_declared()))                 # last: a file read may print
        return 0
    import psycopg
    from astryx.pulse import pulse
    pulse.PY = sys.executable
    with psycopg.connect(pulse._dsn(), autocommit=True) as conn:
        got = pulse.shipped_answers(conn, pulse.org_files())
    if isinstance(got, str):
        print(f"can't tell: the shipped triggers can't be read: {got}", file=sys.stderr)
        return 1
    for file, answers in got:
        for name, (answer, why) in answers.items():
            print(f"{name}\t{answer}\t{why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
