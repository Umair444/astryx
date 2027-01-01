#!/usr/bin/env python3
"""The sqlguard ledger: the org's KNOWN SQL-observation debt, machine-written (goal 4243, T3 + R4 + a3's C3).

    venv/bin/python -m astryx.security.sqlguard.ledger seed <trace_dir>     # ONE-TIME seed, from a clean run's report
    venv/bin/python -m astryx.security.sqlguard.ledger admit <trace_dir> <site> '<reason>'   # the ONLY growth path
    venv/bin/python -m astryx.security.sqlguard.ledger baseline <trace_dir>   # ONCE: freeze what was never exercised at this commit
    venv/bin/python -m astryx.security.sqlguard.ledger shrink <trace_dir>   # settle R-STALE: drop, or re-key a moved site

Every site below RESPONSIVE in the seed run becomes a row: its debt rung (judge.RUNGS)
or NOT-SEARCHED-AT-SEED, which is recorded, clocked, and never hidden. The header stamps what the seed was
generated FROM:
  commit        the committed tree's sha (a clean worktree, C3)
  estate_hash   sha256 over the sorted (path, sha256(content)) of the gitignored estate COPIED into that worktree
                (triggers/ sensors/ agents/ memory/ local.md). The estate isn't in git, so this is the only thing
                that lets anyone audit the seed against its inputs later (a3 #22254).
  counts        per rung.
  (the header is evidence.stamp(), report.json's own shape, plan-11908 D1: + covering_sha, env hashes, the seal)
admit and shrink act only on a report.json stamped at THIS tree's tuple (commit, estate, env); otherwise NOT SEARCHED.
B1 turns the rules on:
- RED on a NEW site below RESPONSIVE; RED on a listed row whose site has since climbed (forces shrink).
- The generator only ever SHRINKS; growth needs `--admit <site> <reason>`.
Graded DETECTION: a same-uid actor can hand-edit this file.
"""
import datetime
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from astryx.security.sqlguard import evidence, judge
from astryx.security.sqlguard import privacy
from astryx.security.sqlguard.privacy import ledger_key, text_key
from astryx.security.sqlguard.touched import fingerprint

REPO = judge.REPO
LEDGER = REPO / "src" / "astryx" / "security" / "sqlguard" / "ledger.json"
# The estate is DERIVED from git (everything gitignored that the real tree holds), never hand-listed. My first
# seed hand-listed it and missed bridges/geoloc.py, mcp/geoloc/, harness/ and more (the glob-domain trap, in my
# own tooling). Only BULK NON-CODE is excluded, declared here. Anything it misses reads as a loud R-NEW in the
# real tree, never a silent absorption.
# .claude/worktrees/ holds OTHER checkouts of this repo (subagent worktrees, ignored via .git/info/exclude so they stay
# out of git status), which made them "estate": merge_check and branch_check linked every one into their trees, and
# every walker then read other branches' code as this tree's (steward #53465: 85 R-NEW; seed #53468; forge #53471).
# Other checkouts are never estate.
ESTATE_EXCLUDE = ("venv/", ".venv/", "homes/", "node_modules/", "backups/", "media/", "observatory/web/dist/",
                  ".env", ".claude/worktrees/")


def estate_paths(source_root: Path = REPO) -> list:
    """Gitignored paths in the SOURCE tree (the real one: a worktree's git sees none of them)."""
    # -z: git never QUOTES a path then (core.quotePath writes a non-ASCII name as "P/\\303\\274.log", which is no
    # real path, and once its parent is dropped below nothing else covers it: a2 #54105, measured)
    out = subprocess.run(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
                         cwd=source_root, capture_output=True, text=True).stdout.split("\0")
    out = [p for p in out if p]
    # git lists a directory holding ONLY ignored content as an entry of its own AND each ignored child under it
    # (measured: `.claude/` beside `.claude/worktrees/`). The parent is redundant, and keeping it re-admits every
    # excluded child at once (a fresh install's .claude/ holds only worktrees). So an entry that is a strict prefix of
    # another listed entry is dropped BEFORE the exclusions; a directory that is itself ignored (venv/) is listed
    # alone and stays.
    out = [p for p in out if not (p.endswith("/") and any(q != p and q.startswith(p) for q in out))]
    return sorted(p for p in out if "__pycache__" not in p and not p.endswith(".pyc")
                  and not any(p == e or p.startswith(e) or f"/{e}" in f"/{p}" for e in ESTATE_EXCLUDE))


def estate_hash(root: Path = REPO, source_root: Path = None) -> dict:
    files = []
    for name in estate_paths(source_root or root):
        p = root / name
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files += [f for f in p.rglob("*") if f.is_file() and "__pycache__" not in f.parts
                      and not f.name.endswith(".pyc")]
    h, code, n_code = hashlib.sha256(), hashlib.sha256(), 0
    for f in sorted(files, key=lambda x: str(x.relative_to(root))):
        rel = f.relative_to(root)
        line = f"{rel}\0{hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode()
        h.update(line)
        if _inventoried(rel):
            code.update(line)
            n_code += 1
    # estate_code_hash: only the estate files the INVENTORY reads, the grade's estate inputs. The whole-estate hash moves
    # with every runner log and store row (a3 R-1 #62830: 13 files in 30 min of a stand-down), so it's informational.
    return {"estate_hash": h.hexdigest(), "estate_files": len(files),
            "estate_code_hash": code.hexdigest(), "estate_code_files": n_code}


def _inventoried(rel: Path) -> bool:
    """inventory._py_files' predicate on one estate path, without walking: a .py outside SKIP_DIRS and EXCLUDED_ROOTS.
    Differs from the walk in two ways (a3 N-5 #62836): estate_hash's rglob doesn't follow a symlinked dir, which the
    inventory's os.walk(followlinks=True) does (0 under the estate, measured 10-24), and it doesn't prune nested
    checkouts, which only makes the hash stricter."""
    from astryx.security.sqlguard import inventory
    return (rel.suffix == ".py" and not (set(rel.parts[:-1]) & inventory.SKIP_DIRS)
            and rel.parts[0] not in inventory.EXCLUDED_ROOTS)


def seed(trace_dir: str) -> dict:
    rep = judge.judge(trace_dir)
    if rep["run_not_searched"]:
        raise SystemExit(f"refusing to seed from a run that is NOT SEARCHED: {rep['run_not_searched']}")
    rows = {}
    for key, s in rep["sites"].items():
        if s["rung"] != "RESPONSIVE":
            rung = "NOT-SEARCHED-AT-SEED" if s["rung"] == "NOT SEARCHED" else s["rung"]
            rows[ledger_key(key)] = {"debt": rung, "reason": "seed", "tk": text_key(key)}     # P1: a gitignored origin → a digest
    if privacy.ERRORS:                       # a3 D-P, FIRST: the rows above are the keys it couldn't classify
        raise SystemExit(f"refusing to write the ledger: privacy classification failed "
                         f"({len(privacy.ERRORS)}): {privacy.ERRORS[:3]}")
    if "seal" not in rep:                    # never a header with no seal: that is the unsealed grade D2 refuses
        raise SystemExit("refusing to seed: NOT SEARCHED: report carries no seal")
    st = evidence.stamp(REPO, sl=rep["seal"])            # the ONE stamp (plan-11908 D1), the report's own shape
    st["covering_sha"] = rep.get("covering_sha")
    header = {**st, "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
              "run": (Path(trace_dir) / "run_id").read_text().strip() if (Path(trace_dir) / "run_id").exists() else "",
              "sites_total": len(rep["sites"]), "debt_rows": len(rows), "counts": rep["counts"],
              "untraced_children": rep["untraced_children"]}
    # EX1/EX2: the extractors DERIVED from this run are listed, each with its gates, a reason, an observable TRIP
    # and a listed-since date (the clock). The econ oracles wait on plan-4227 (seed #22133), and the rest migrate
    # in B1.
    today = datetime.date.today().isoformat()
    extractors = {f: {"gates": gs, "listed_since": today,
                      "reason": "seed: builds an UNSTAMPED fixture; migrate to src/astryx/security/sqlguard/fixture.py",
                      # P2: a MACHINE-CHECKABLE trip that enforce.py evaluates, never prose. The econ oracles
                      # wait on goal 4227 (seed #22133); the rest migrate within this guard's own goal.
                      "trip": {"goal": 4227 if "econ" in f else 4243, "state": "done"}}
                  for f, gs in sorted(rep["extractors"].items())}
    header["extractors_listed"] = len(extractors)
    doc = {"header": header, "covering": {ledger_key(k): v for k, v in rep["covering"].items() if v}, "rows": rows,
           "extractors": extractors}
    if privacy.ERRORS:                       # a3 D-P: never write while the privacy authority couldn't answer
        raise SystemExit(f"refusing to write the ledger: privacy classification failed "
                         f"({len(privacy.ERRORS)}): {privacy.ERRORS[:3]}")
    LEDGER.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return header


def _report(trace_dir: str) -> dict:
    """The run's report.json, only if it was judged at THIS tuple (plan-11908 D1): the same commit, estate and env as
    this process. Otherwise the grades it carries are about another tree, and acting on them is NOT SEARCHED."""
    rep = json.loads((Path(trace_dir) / "report.json").read_text())
    diff = evidence.compare(rep.get("stamp"), evidence.stamp(REPO))
    if diff:
        raise SystemExit("refusing: NOT SEARCHED: " + "; ".join(diff))
    return rep


def _write(path: Path, doc: dict, trace_dir: str, rep: dict) -> None:
    """The ledger after a change, naming the run it was settled by (the header's own commit and run are the baseline's)."""
    run = Path(trace_dir) / "run_id"
    doc.setdefault("header", {}).update(debt_rows=len(doc["rows"]), settled={
        "commit": (rep.get("stamp") or {}).get("commit"), "run": run.read_text().strip() if run.exists() else ""})
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")


def admit(trace_dir: str, site: str, reason: str, path: Path = None) -> str:
    """The ONLY growth path (R4). `site` is the handle an R-NEW line prints: a sha256 digest for a gitignored
    origin, else `path::qualname :: text`. The site must exist in THIS run's report (report.json, written by
    enforce) and be below RESPONSIVE, so a typo or an already-healthy site can't be admitted. The reason is
    stored with the date and printed on every enforce run until the row shrinks."""
    path = path or LEDGER
    reason = (reason or "").strip()
    if not reason or reason == "seed":
        raise SystemExit("refusing: an admit needs a real reason (it is printed every run)")
    rep = _report(trace_dir)
    hits = [k for k in rep["sites"] if site in (k, ledger_key(k), privacy.label(k))]
    if privacy.ERRORS:
        raise SystemExit(f"refusing: privacy classification failed ({len(privacy.ERRORS)})")
    if len(hits) != 1:
        raise SystemExit(f"refusing: {len(hits)} sites match {site!r} in {trace_dir}/report.json (need exactly 1)")
    key = hits[0]
    rung = rep["sites"][key]["rung"]
    if rung == "RESPONSIVE":
        raise SystemExit("refusing: that site is RESPONSIVE, so there is no debt to admit")
    doc = json.loads(path.read_text())
    lk = ledger_key(key)
    fn, row = fingerprint(key), doc["rows"].get(lk)
    if row and row.get("fn") in (None, fn) and not judge.fell(row["debt"], rung):
        raise SystemExit("refusing: already listed")            # its function changed (R-TOUCHED) or it fell (R-FELL): admitted anew
    doc["rows"][lk] = {"debt": "NOT-SEARCHED-AT-ADMIT" if rung == "NOT SEARCHED" else rung, "reason": reason,
                       "admitted": datetime.date.today().isoformat(), "tk": text_key(key), "fn": fn}
    if rep.get("covering", {}).get(key):
        doc.setdefault("covering", {})[lk] = rep["covering"][key]
    _write(path, doc, trace_dir, rep)
    return lk


def baseline(trace_dir: str, path: Path = None) -> int:
    """ONCE: list every site this run saw below RESPONSIVE, as the debt of this commit, and give every row its function's
    digest. From then on a row only leaves (shrink), and a new one is `admit`'s, with a reason: a second baseline would be
    a way to take in new debt unseen, so it is refused (abstractor-1 80625 (a)). A NOT SEARCHED site is not listed: nobody
    looked, and its own clock (R-CLOCK) says so. Returns the rows added."""
    path = path or LEDGER
    was = json.loads(path.read_text())["header"].get("baseline")
    if was:
        raise SystemExit(f"refusing: the baseline is {was['commit'][:10]} ({was['date']}); a new site is admitted, with a reason")
    shrink(trace_dir, path)                       # its own refusals first: a run at this tuple, searched, privacy answered
    rep, doc = _report(trace_dir), json.loads(path.read_text())
    rows, n = doc["rows"], 0
    for key, s in rep["sites"].items():
        lk = ledger_key(key)
        if lk not in rows and s["rung"] not in ("RESPONSIVE", "NOT SEARCHED"):
            rows[lk] = {"debt": s["rung"], "reason": "seed", "tk": text_key(key)}
            if rep.get("covering", {}).get(key):
                doc.setdefault("covering", {})[lk] = rep["covering"][key]
            n += 1
        if lk in rows:
            rows[lk]["fn"] = fingerprint(key)
    if privacy.ERRORS:
        raise SystemExit(f"refusing: privacy classification failed ({len(privacy.ERRORS)})")
    run = Path(trace_dir) / "run_id"              # the whole header is this run's: one ledger, one provenance (a1 81091)
    doc["header"] = {k: v for k, v in doc["header"].items() if k == "extractors_listed"} | {
        **rep["stamp"], "covering_sha": rep.get("covering_sha"), "run": run.read_text().strip() if run.exists() else "",
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"), "sites_total": len(rep["sites"]),
        "counts": rep.get("counts"), "untraced_children": rep.get("untraced_children"), "debt_rows": len(rows),
        "baseline": {"commit": rep["stamp"]["commit"], "rows": len(rows), "date": datetime.date.today().isoformat()}}
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return n


def shrink(trace_dir: str, path: Path = None) -> tuple:
    """Settle enforce's R-STALE set against a run's report. A row whose site climbed to RESPONSIVE is dropped.
    A row whose key is absent is MOVED when exactly one unledgered live site has its text_key (same file, same
    SQL: a rename re-keyed it), keeping its debt, reason and dates (a3 #22780); otherwise it is dropped. Rows
    whose site is live get their tk anew, so each can be followed next time.
    Never grows the debt. Refuses a run-level NOT SEARCHED run (with triggers/ absent every gitignored site would
    read as vanished) and privacy errors. Returns (removed, moved), shown hashed for gitignored origin."""
    path = path or LEDGER
    rep = _report(trace_dir)
    if privacy.ERRORS:
        raise SystemExit(f"refusing: privacy classification failed ({len(privacy.ERRORS)})")
    if rep.get("run_not_searched"):
        raise SystemExit(f"refusing: the run was NOT SEARCHED at run level {rep['run_not_searched']}, so absence "
                         f"there proves nothing")
    doc = json.loads(path.read_text())
    rows, cov = doc["rows"], doc.setdefault("covering", {})
    live = {ledger_key(k): k for k in rep["sites"]}
    by_tk = {}
    for lk, k in live.items():
        by_tk.setdefault(text_key(k), []).append(lk)
        if lk in rows:
            rows[lk]["tk"] = text_key(k)                 # a stale one can't follow the row through a rename
    show = lambda lk: lk if lk.startswith("sha256:") else privacy.label(lk)
    removed, moved = [], []
    for lk in list(rows):
        if lk in live:
            s = rep["sites"][live[lk]]
            if s["rung"] == "RESPONSIVE" and not s.get("live_only"):     # a live-only climb isn't reproducible
                del rows[lk]
                cov.pop(lk, None)
                removed.append(show(lk))
            continue
        tk = rows[lk].get("tk") or (None if lk.startswith("sha256:") else text_key(lk))
        cands = [c for c in by_tk.get(tk, []) if c not in rows] if tk else []
        row = rows.pop(lk)
        old_cov = cov.pop(lk, None)
        if len(cands) == 1 and rep["sites"][live[cands[0]]]["rung"] != "RESPONSIVE":
            new = cands[0]
            rows[new] = {**row, "tk": tk}
            if rep.get("covering", {}).get(live[new]) or old_cov:
                cov[new] = rep.get("covering", {}).get(live[new]) or old_cov
            moved.append(f"{show(lk)} -> {show(new)}")
        else:
            removed.append(show(lk))
    _write(path, doc, trace_dir, rep)
    return removed, moved


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "seed":
        print(json.dumps(seed(sys.argv[2]), indent=1))
    elif len(sys.argv) == 3 and sys.argv[1] == "shrink":
        gone, moved = shrink(sys.argv[2])
        print(f"shrank {len(gone)} row(s), re-keyed {len(moved)}" + "".join(f"\n  - {g}" for g in gone)
              + "".join(f"\n  ~ {m}" for m in moved))
    elif len(sys.argv) == 3 and sys.argv[1] == "baseline":
        print(f"baseline: {baseline(sys.argv[2])} site(s) listed")
    elif len(sys.argv) == 5 and sys.argv[1] == "admit":
        print(f"admitted {admit(sys.argv[2], sys.argv[3], sys.argv[4])}")
    else:
        print(__doc__.strip().splitlines()[2])
        sys.exit(2)
