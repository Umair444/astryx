#!/usr/bin/env python3
"""Every gitignored INPUT is captured by the backup — the class, not the instance.

THE DEFECT THIS EXISTS FOR, THREE TIMES NOW. `backups/*.state.tgz` carries the state that
lives in no repo and cannot be regenerated. It was created because the pg_dump captured
the triggers TABLE while its rows pointed at FILES in no repo. Then `agents/` turned out
to be missing the same way (2026-08-14). Then `nucleus/runners.conf` (2026-08-20), and
behind it `local.md` — THE ORG'S LAW — and `.env`, which holds the Ed25519 federation
identity that peers have already introduced themselves to and which therefore cannot be
regenerated at all. Each time the fix was to add one more name to a hand-kept list, and
each time the list was the thing that went stale.

So this gate does not check the list. It DERIVES what should be captured from a different
authority — `git status --ignored`, the same rules that decide what is absent from the
repo in the first place — and subtracts a manifest of the genuinely REGENERABLE. Whatever
remains is authored state, and it must be captured.

POLARITY, and it is the whole design: membership in REGENERABLE grants EXEMPTION, so
forgetting to add a member means the path is ACCUSED, not silently trusted. A manifest of
what-to-capture would have exactly the failure mode that produced all three instances —
forget, and the gate stays green while the file stays uncopied. Omission must be the safe
direction, and it only is when the manifest excuses rather than covers.

INDEPENDENCE: the actual capture set comes from `backup.sh --list-state`, i.e. we ASK the
emitter, never re-parse it. A verifier that read the file list out of backup.sh's source
would prove only that the script agrees with itself.

Exit 0 pass · 1 fail · 77 the gate could not run.
"""
import os
import tempfile
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


import sys as _sys  # noqa: E402
_sys.path.insert(0, str(REPO / "tests"))
from org_estate import astryx_call  # noqa: E402


def _astryx(mod, fn, *args):   # astryx.<mod>.<fn>(*args) from THIS tree, side-effect free (tests/org_estate.py)
    return astryx_call(REPO, mod, fn, *args)


ESTATE = _astryx("paths", "estate", __file__)   # the org's estate: this tree on one org, its HOME on several (S3a)
sys.path.insert(0, str(REPO))
from astryx.paths import Checkouts  # noqa: E402
FAIL, SKIP = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"\n        {detail}" if detail and not cond else ""))
    if not cond:
        FAIL.append(name)


def skip(name, why):
    print(f"  SKIP  {name}  — {why}")
    SKIP.append(f"{name} ({why})")


# ── the REGENERABLE manifest: membership grants EXEMPTION, so omission accuses ────────
# Every entry states what regenerates it. If you cannot name the producer, it is not
# regenerable and it belongs in the backup instead of here.
REGENERABLE = {
    "venv/":                          "pip install -r requirements.txt",
    "channel/node_modules/":          "npm install",
    "dist/":                          "python devtools/build_plugin.py (the plugin) / python -m build (the wheel)",
    "observatory/web/node_modules/":  "npm install",
    "observatory/web/dist/":          "npm run build (deploy.sh web)",
    "observatory/web/tsconfig.tsbuildinfo": "tsc build artifact",
    "canvas/web/node_modules/":       "npm install (init.sh _act_obs)",
    "canvas/web/dist/":               "npm run build in canvas/web (init.sh _act_obs; includes the vendored kit)",
    "canvas/web/tsconfig.tsbuildinfo": "tsc build artifact",
    "mcp/phone/upstream/node_modules/": "npm ci --ignore-scripts from the tracked package-lock.json "
                                        "(scripts/android_setup.sh install)",
    "mcp/manifest.local.json":       "mcp/scan.py writes it from the org's own servers",
    ".env.lock":                      "config.py makes this empty lock file when it writes .env",
    "units/":                         "init.sh units() regenerates from runners.conf",
    "backups/":                       "the artifact itself — capturing it would recurse",
    "homes/":                         "spawn.sh regenerates .mcp.json/settings.json; "
                                      "transcripts are large and deliberately excluded",
    "media/":                         "re-fetchable from the source chats",
    "harness/corpus/":                "test fixtures, reproducible",
    "harness/results/":               "test output",
    "var/":                           "derived runtime state (tokenwatch highwater, usage cache)",
    "harness/cell/canary/step.py":    "copied from hooks/step.py by harness/cell/build.sh",
    ".astryx":                        "an EMPTY marker file (paths.find_marker's rung, plan-11324 S3f): `touch "
                                      "<checkout>/.astryx` recreates it (devtools/cog_add_org.md:42, :114); in a cog, "
                                      "init.sh doctor and deploy.sh refuse loudly without it (seed #61381)",
}


def is_regenerable(path: str) -> bool:
    if "__pycache__" in path or path.endswith((".pyc", ".tsbuildinfo")):
        return True
    for r in REGENERABLE:
        rr = r.rstrip("/")
        if path == rr or path.startswith(rr + "/"):
            return True
    return False


def covered_by(path: str, captured: set) -> bool:
    """Captured as itself or under a captured ancestor — `agents/forge/` is covered by
    `agents`, which is how the directory captures have always worked."""
    p = path.rstrip("/")
    while p:
        if p in captured:
            return True
        p = p.rsplit("/", 1)[0] if "/" in p else ""
    return False


def holds_nothing(d: Path) -> bool:
    """Empty folders all the way down: no file, no link. A folder that can't be read is not known to be empty, so it isn't
    (rglob skips one without a word: a1 80669)."""
    def unread(e):
        raise e
    try:
        return not any(files or any(os.path.islink(os.path.join(at, x)) for x in dirs)
                       for at, dirs, files in os.walk(d, onerror=unread))
    except OSError:
        return False


def uncovered(path: str, captured: set, others) -> list[str]:
    """What of an ignored path the backup misses. git names a whole ignored folder (infra/) where the backup may take one
    file of it: such a folder is judged by what is in it, never waved through."""
    p = path.rstrip("/")
    if covered_by(p, captured) or is_regenerable(path) or others(p):
        return []
    d = REPO / p
    if d.is_dir() and holds_nothing(d):
        return []
    if d.is_dir() and any(c.startswith(p + "/") for c in captured):
        return [x for c in sorted(d.iterdir())
                for x in uncovered(f"{p}/{c.name}" + ("/" if c.is_dir() else ""), captured, others)]
    return [path]


def main():
    print("backup captures every gitignored INPUT (goal: the class, not the instance)\n")

    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "empty" / "a" / "b").mkdir(parents=True)
        (t / "locked" / "a").mkdir(parents=True)
        (t / "locked" / "a" / "f").write_text("x")
        (t / "locked" / "a").chmod(0)
        (t / "link").mkdir()
        (t / "link" / "l").symlink_to(t / "empty")
        got = {n: holds_nothing(t / n) for n in ("empty", "locked", "link")}
        (t / "locked" / "a").chmod(0o700)
    check("only a folder read to the bottom and holding no file or link counts as empty (one it can't read doesn't)",
          got == {"empty": True, "locked": False, "link": False}, str(got))

    # -z: core.quotePath would otherwise QUOTE a non-ASCII name ("P/\\303\\274.log"), which is no real path (a2 #54105)
    r = subprocess.run(["git", "status", "--ignored", "--porcelain", "-z"],
                       cwd=REPO, capture_output=True, text=True)
    if r.returncode != 0:
        skip("derive ignored paths from git", "git status failed")
        return verdict()
    ignored = [e[3:] for e in r.stdout.split("\0") if e.startswith("!! ")]
    if not ignored:
        skip("derive ignored paths from git", "no ignored paths reported")
        return verdict()

    r2 = subprocess.run(["bash", str(REPO / "scripts" / "backup.sh"), "--list-state"],
                        cwd=REPO, capture_output=True, text=True)
    if r2.returncode != 0:
        skip("ask backup.sh what it captures", f"--list-state exited {r2.returncode}")
        return verdict()
    captured = {l.strip().rstrip("/") for l in r2.stdout.splitlines() if l.strip()}
    print(f"  backup.sh --list-state declares {len(captured)} path(s)")
    print(f"  git reports {len(ignored)} ignored path(s) present\n")

    # another checkout of THIS repo, or a dir holding only such (.claude/worktrees/), is git's own: regenerable by
    # construction, whatever its path (seed #53453). The shared predicate decides; no path is listed for it here.
    co = Checkouts(REPO)
    worktrees = [p for p in ignored if co.holds_only_others(REPO / p.rstrip("/"))]
    if worktrees:
        print(f"  REGENERABLE (another checkout of this repo, git's own): {worktrees}")
    inputs = [p for p in ignored if not is_regenerable(p) and p not in worktrees]
    others = lambda p: co.holds_only_others(REPO / p)            # noqa: E731
    uncaptured = sorted(x for p in inputs for x in uncovered(p, captured, others))
    check("every gitignored INPUT is in backup.sh's capture set",
          not uncaptured,
          "UNCAPTURED — authored state that no repo and no backup holds:\n        "
          + "\n        ".join(uncaptured)
          + "\n        Add it to backup.sh, or add it to REGENERABLE here NAMING what"
            " regenerates it.")

    # the instances this gate was built from — pinned by name so a future refactor that
    # drops them shows up as these lines rather than as a silent set difference
    for f in ("local.md", ".env", "nucleus/runners.conf"):
        if (REPO / f).exists():
            check(f"pinned: {f} is captured", covered_by(f, captured))

    # ── the backup FOLLOWS THE SECRET (plan-5497, a2 #27944) ───────────────────────────
    # S1c moves the DB password out of .env into ~/.pgpass, OUTSIDE the repo, so the git-derived
    # population above can't see it. Moving a copy must not silently drop the only backed-up
    # one, so the expected set comes from the holder manifest's `backup` flag, not from here.
    import json
    manifest = json.loads((REPO / "src" / "astryx" / "data" / "secret_holders.json").read_text())
    must = [h["path"] for h in manifest["holders"] if h.get("backup")]
    check("the holder manifest names what a restore needs (backup:true is non-empty)",
          bool(must), "no holder is flagged backup:true: the arm below would be vacuous")
    must_rel = []
    for p in must:
        rel = p[2:] if p.startswith("~/") else p
        if ((Path.home() / rel) if p.startswith("~/") else (REPO / p)).exists():
            must_rel.append(rel)
            check(f"the backup follows the secret: {p} is captured", covered_by(rel, captured))

    # ── and does the REAL artifact carry them? ───────────────────────────────────────
    # The list is a promise; the tarball is the thing a restore actually opens. Only red
    # on an artifact NEWER than backup.sh — an older one legitimately predates the fix,
    # and failing on that would be accusing the past.
    arts = sorted(REPO.glob("backups/*.state.tgz"), key=lambda p: p.stat().st_mtime)
    if not arts:
        skip("the newest real artifact carries the inputs", "no .state.tgz on disk")
    elif arts[-1].stat().st_mtime < (REPO / "scripts" / "backup.sh").stat().st_mtime:
        skip("the newest real artifact carries the inputs",
             f"{arts[-1].name} predates backup.sh — not yet re-run")
    else:
        try:
            with tarfile.open(arts[-1]) as t:
                names = set(t.getnames())
        except Exception as e:
            skip("the newest real artifact carries the inputs", f"unreadable: {type(e).__name__}")
            return verdict()
        missing = sorted({x for p in inputs for x in uncovered(p, names, others)} | {p for p in must_rel if not covered_by(p, names)})
        check(f"the newest artifact ({arts[-1].name}) carries every input",
              not missing, "missing from the tarball: " + ", ".join(missing))

    # ── AGENT MEMORY, COUNT-MATCHED, DENOMINATOR FROM THE ROSTER ────────────────────
    # Agent memory lives OUTSIDE the repo, so the git-derived population above is
    # structurally blind to it however correct that gate is — the third instance of the
    # one-disk defect, and the first that the previous fix could never have caught.
    #
    # THE DENOMINATOR COMES FROM THE ROSTER, NOT FROM THE CAPTURE GLOB. A gate whose
    # denominator is the same glob whose failure it exists to catch cannot tell
    # nothing-found from everything-found — it would read a glob that matched zero
    # directories as a clean pass. The roster is the substrate that knows which agents
    # exist; the glob is the thing being measured.
    home = Path.home()
    try:
        sys.path.insert(0, str(REPO))
        from astryx.core import charter
        roster = charter.roster()
    except Exception as e:                                   # noqa: BLE001
        skip("agent memory is captured", f"roster unavailable ({type(e).__name__})")
        roster = None

    if roster is not None and arts:
        newest = arts[-1]
        try:
            with tarfile.open(newest) as t:
                names = set(t.getnames())
        except Exception as e:                               # noqa: BLE001
            skip("agent memory is captured", f"tarball unreadable ({type(e).__name__})")
        else:
            proj = home / ".claude" / "projects"
            # roster-derived candidates: the repo-root project plus one per resident
            cands = [proj / "-home-umair-astryx"] + \
                    [proj / f"-home-umair-astryx-homes-{a}" for a in roster]
            existing = [c / "memory" for c in cands if (c / "memory").is_dir()]
            check("the roster-derived memory set is NON-EMPTY (a glob matching nothing "
                  "must not read as a pass)", bool(existing), "no memory dir found at all")
            for d in existing:
                rel = str(d.relative_to(home))
                on_disk = [f for f in d.rglob("*") if f.is_file()]
                if not on_disk:
                    # EMPTY IS A LEGAL, DISTINCT STATE. A gate that can never go green on a
                    # legitimately empty directory is a gate somebody disables.
                    print(f"  EMPTY {rel} — 0 files on disk, nothing to capture (legal)")
                    continue
                # COVERAGE, GUARDED BY THE SNAPSHOT CLOCK — not equal counts. The tarball is
                # a point-in-time snapshot; agent memory is written at ALL hours. A file whose
                # mtime is NEWER than the artifact legitimately postdates the snapshot and
                # cannot be in it (the next backup carries it) — counting it as a gap accuses
                # the FUTURE, the exact mirror of the "accusing the past" guard on the artifact
                # check above, and left this gate red for the whole window after every write.
                # An equal-count test also mis-fires the other way: an edited-since file bumps
                # its mtime past the snapshot while its captured old version still sits in the
                # tarball. So the real question is coverage: every file that EXISTED WHEN THE
                # BACKUP RAN (mtime <= snapshot) must be in the tarball — matched by its EXACT
                # full path, never a prefix, so the container-vs-content trap the old count
                # guarded against cannot return. Created-since, edited-since and deleted-since
                # are all correctly ignored; only a snapshot-era file truly dropped reds.
                snap = newest.stat().st_mtime
                dropped = sorted(
                    str(f.relative_to(home)) for f in on_disk
                    if f.stat().st_mtime <= snap and str(f.relative_to(home)) not in names)
                check(f"agent memory captured in full: {rel}",
                      not dropped,
                      f"{len(dropped)} snapshot-era file(s) missing from the tarball: "
                      + ", ".join(dropped[:5]) + (" …" if len(dropped) > 5 else ""))

    roles_arm()
    return verdict()


# ── the CLUSTER'S roles: an input no file glob can see (a1 #45221, seed #45224) ─────────────────────────────────
# A per-database dump carries GRANTs but not the ROLES they name; backup.sh writes astryx-<ts>.roles.sql (globals,
# no passwords) beside each dump. The authority for "which roles must it carry" is the DUMP's OWN grants, read
# from its ACL entries, never a list kept here: every role a GRANT in the newest dump names must be CREATEd in its
# paired roles file. A newest dump older than roles capture has no file: NOT RUN, never a pass.
def roles_arm():
    import re
    import tempfile
    dumps = sorted((ESTATE / "backups").glob("astryx-*.dump"), key=lambda p: p.stat().st_mtime)
    if not dumps:
        skip("the newest dump's roles file carries every role its grants name", "no dump on disk")
        return
    newest = dumps[-1]
    rf = newest.with_suffix(".roles.sql")
    if not rf.exists():
        skip("the newest dump's roles file carries every role its grants name",
             f"{newest.name} predates roles capture (backup.sh writes one from its next run)")
        return
    text = rf.read_text()
    check(f"{rf.name} carries no password material (--no-role-passwords)",
          not re.search(r"PASSWORD '|SCRAM-SHA-256|md5[0-9a-f]{32}", text))
    created = set(re.findall(r'^CREATE ROLE "?([^";]+)"?;$', text, re.M))
    try:
        lst = subprocess.run(["pg_restore", "-l", str(newest)], capture_output=True, text=True, timeout=120)
        with tempfile.NamedTemporaryFile("w", suffix=".list") as tl:
            tl.write("\n".join(ln for ln in lst.stdout.splitlines() if " ACL " in ln) + "\n")
            tl.flush()
            acl = subprocess.run(["pg_restore", "-L", tl.name, "-f", "-", str(newest)], capture_output=True,
                                 text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        skip("the newest dump's roles file carries every role its grants name", f"pg_restore: {type(e).__name__}")
        return
    named = set(re.findall(r'^GRANT .* TO "?([A-Za-z_][\w$]*)"?', acl.stdout, re.M)) - {"PUBLIC"}
    check(f"every role the newest dump's GRANTs name is in {rf.name} ({len(named)} named, {len(created)} created)",
          bool(named) and named <= created, f"absent from the roles file: {len(named - created)} role(s)")


def verdict():
    print()
    if FAIL:
        print(f"FAILED ({len(FAIL)}): " + "; ".join(FAIL))
        return 1
    if SKIP:
        print(f"NOT RUN ({len(SKIP)}): " + "; ".join(SKIP))
        print("a gate that observed nothing is not a pass — exit 77")
        return 77
    print("every gitignored input is captured, and the newest artifact proves it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
