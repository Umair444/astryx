#!/usr/bin/env python
"""ASTRYX identity scribe — the SOLE writer of the private agents/ repo (plan-2 §3).

The git analogue of the channel server: agents never commit identity directly; they
PROPOSE, the scribe validates (P), stamps authorship from its own invocation (not
self-asserted content), and appends. The one writer only ever appends — history is
linear by construction.

Usage (invoked by the channel server's self_edit tool, or by seed for owner acts):
    identity_commit.py <agent> <relpath> [--b64] [--owner] < content

P (the validator):
  - the target must live inside the proposing agent's OWN identity (its folder;
    a flat charter auto-migrates to folder form on first self-edit — the opt-in)
  - CORE is refused on the self path: machine lines (Model:/Grants:/Rank:/Heartbeat:)
    and CORE headings (## Law, ## Tombstone) must be byte-identical; changing them
    takes the amendment law (--owner, seed acting on Umair's authorization)
  - a file the shared repo tracks (a charter, onboard.md) is refused on the self path: it ships to every org. own.md, beside it and
    gitignored, holds what the agent learned here; spawn loads both
  - reserved names (.organ.md, README.md, anything .example*) are never charters
    and never self-writable
  - no path escapes, no deletes, no history rewrites — the scribe only adds

Trust boundary (stated, per §3): at single-uid this is detection-grade — an agent
with bash could write the repo directly. That act is visible (git author lies are
diffable against wire activity) and is a charter violation; prevention arrives with
the separate-uid follow-up (goal 4).
"""
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves (goal 10224 S4)
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
from astryx.paths import repo_root  # noqa: E402
from astryx import config, paths  # noqa: E402
import base64
import re
import subprocess
import sys
from pathlib import Path

ROOT = repo_root(__file__)
AGENTS = paths.estate(__file__) / "agents"

CORE_LINE = re.compile(r"^(Model|Grants|Rank|Heartbeat|Stationed):", re.M)
CORE_HEADINGS = ("## Law", "## Tombstone")
# CLAUDE.md is reserved: an agent's context loads a GENERATED CLAUDE.md (charter +
# local.md, rebuilt every spawn), so an agent writing "CLAUDE.md" thinks it is
# editing its self but produces an inert copy — the charter <name>.md is the self.
RESERVED = {".organ.md", "README.md", "CLAUDE.md"}


def _tracked(rel: str) -> bool:
    """Is agents/<rel> in the index of the repo agents/ lives in?"""
    return subprocess.run(["git", "ls-files", "--error-unmatch", "--", rel], cwd=AGENTS,
                          capture_output=True).returncode == 0


def _in_repo() -> bool:
    """Is agents/ inside any git work tree? A company on a hosted site keeps its agents/ in its own home, in no repo."""
    return subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=AGENTS,
                          capture_output=True).returncode == 0


def _shared() -> bool:
    """agents/ sits inside a larger repo (the shared one) rather than being a repo of its own."""
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=AGENTS, capture_output=True, text=True)
    return top.returncode == 0 and Path(top.stdout.strip()).resolve() != Path(AGENTS).resolve()


def die(msg: str) -> None:
    print(f"REFUSED: {msg}", file=sys.stderr)
    sys.exit(1)


def find_charter(agent: str) -> Path:
    hits = [p for p in AGENTS.rglob(f"{agent}.md")
            if not p.name.endswith(".example.md")
            and not any(part.endswith(".example") for part in p.relative_to(AGENTS).parts)]
    if not hits:
        die(f"no charter for '{agent}'")
    if len(hits) > 1:
        die(f"name collision for '{agent}': {[str(h) for h in hits]} — owner must resolve")
    return hits[0]


def core_fields(text: str) -> list[str]:
    """The CORE projection of a charter: machine lines + CORE-heading sections."""
    out = [m.group(0) + text[m.end():text.find('\n', m.end())]
           for m in CORE_LINE.finditer(text)]
    for h in CORE_HEADINGS:
        i = text.find(h)
        if i >= 0:
            j = text.find("\n## ", i + 1)
            out.append(text[i:j if j > 0 else len(text)].strip())
    return out


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if len(args) != 2:
        die("usage: identity_commit.py <agent> <relpath> [--b64] [--owner]")
    agent, relpath = args
    owner_act = "--owner" in flags

    raw = sys.stdin.buffer.read()
    content = base64.b64decode(raw) if "--b64" in flags else raw

    charter = find_charter(agent)
    # folder form is the self's home; a flat charter migrates on its first self-edit (below, once the edit is allowed)
    flat = charter.parent == AGENTS or charter.parent.name != agent
    home = charter.parent / agent if flat else charter.parent
    kept = home / charter.name

    # Normalize the path an agent passes: agents address files RELATIVE TO THEIR OWN
    # HOME and should never need to know their coordinates in the tree. Strip any
    # leading spelling of that location ('agents/philosophers/p2/', 'philosophers/p2/',
    # or a bare duplicate 'p2/') so 'p2.md', its tree path, and its repo path all
    # resolve to the SAME file — a doubly-nested identity was possible before this.
    parts = [p for p in Path(relpath).parts if p not in (".", "")]
    if ".." in parts:
        die(f"path escapes {agent}'s own identity: {relpath}")
    home_parts = list(home.relative_to(AGENTS).parts)
    for prefix in (["agents"] + home_parts, home_parts, [agent]):
        if parts[:len(prefix)] == prefix:
            parts = parts[len(prefix):]
            break
    if not parts:
        die("path resolves to your folder itself, not a file")
    relpath = "/".join(parts)
    target = (home / relpath).resolve()
    if not str(target).startswith(str(home.resolve()) + "/"):
        die(f"path escapes {agent}'s own identity: {relpath}")
    if target.name in RESERVED or ".example" in target.name:
        die(f"reserved name: {target.name}")

    # a file the shared repo tracks ships to every org: what one org taught its agent never goes in it
    now = charter.relative_to(AGENTS) if target == kept.resolve() else target.relative_to(AGENTS.resolve())
    if not owner_act and _shared() and _tracked(str(now)):
        die(f"{target.name} ships to every org with the code. Write what you learned to own.md (private, loaded with your "
            "charter); a law worth sharing is a reviewed change to the repo")

    # P: CORE immutable on the self path
    if target == kept.resolve() and not owner_act:
        old = charter.read_text()
        try:
            new = content.decode()
        except UnicodeDecodeError:
            die("charter must be text")
        if core_fields(old) != core_fields(new):
            die("CORE fields (Model/Grants/Rank/Heartbeat, ## Law, ## Tombstone) are "
                "owner-eternal — propose through steward; the amendment law commits them")

    if flat:
        home.mkdir(exist_ok=True)
        src = str(charter.relative_to(AGENTS))
        # `git mv` exits 128 on any UNTRACKED charter (gitignored, or simply never added), and every such flat
        # charter's first self_edit crashed, leaving the new folder behind (medic 11-12). Only a tracked charter is
        # git-moved; any other is moved on disk.
        if _tracked(src):
            subprocess.run(["git", "mv", src, str(kept.relative_to(AGENTS))], cwd=AGENTS, check=True, capture_output=True)
        else:
            charter.rename(kept)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    rel = str(target.relative_to(AGENTS))
    # agents/ in no repo at all (a hosted company's home): there is nothing to commit into, and `git add` exits 128
    # AFTER the write, so the edit landed but the caller saw a traceback (seed's charter note, 12-04 to 12-06).
    if not _in_repo():
        print(f"committed: {rel} (working-tree-only; agents/ is in no git repo)")
        return
    # agents/ may be gitignored in the SHARED repo (charters kept private by .gitignore rather than a
    # repo of their own). There is then no repo to commit identity into: `git add` of an ignored path
    # exits non-zero and crashes the self_edit, while `git add -f` would stage a private charter into
    # the pushable tree. The write above IS the commit there: stay working-tree-only.
    if subprocess.run(["git", "check-ignore", rel], cwd=AGENTS,
                      capture_output=True).returncode == 0:
        print(f"committed: {rel} (working-tree-only; agents/ is gitignored, no repo to commit into)")
        return
    # In the SHARED repo, a charter nobody has added is not the scribe's to add: staging it would put a private
    # charter into the pushable tree just because .gitignore didn't name it. Working tree only, like the ignored case.
    if _shared() and not _tracked(rel):
        print(f"committed: {rel} (working-tree-only; untracked in the shared repo, never staged by the scribe)")
        return
    author = "owner <owner@astryx.local>" if owner_act else f"{agent} <{agent}@astryx.local>"
    subprocess.run(["git", "add", rel], cwd=AGENTS, check=True, capture_output=True)
    r = subprocess.run(["git", "commit", "--author", author, "-m",
                        f"{'owner' if owner_act else agent}: {rel}"],
                       cwd=AGENTS, capture_output=True, text=True)
    if r.returncode != 0:
        # git phrases "no-op" differently by tree state: "nothing to commit, working
        # tree clean" when all clean, but "no changes added to commit" / "nothing added
        # to commit" when OTHER files in the agents/ repo are dirty (e.g. another agent's
        # pending charter edit). All three mean "this content is already committed" — a
        # benign no-op, not a failure. Matching only the first made a re-apply of an
        # unchanged charter falsely REFUSE with an empty "commit failed:" (2026-08-02).
        low = (r.stdout + r.stderr).lower()
        if any(s in low for s in ("nothing to commit", "no changes added to commit",
                                  "nothing added to commit")):
            print(f"no change: {rel} is already exactly that")
            return
        die(f"commit failed: {r.stderr.strip()[:200] or r.stdout.strip()[:200]}")
    print(f"committed: {rel} (author {author.split(' ')[0]})")

    # Ratified amendments must not ship silently (steward, 2026-07-22): every
    # owner-path charter commit lands one org-news line so "read org-news before
    # proposing" covers CORE law too — the dedup check has no blind spot.
    if owner_act and target.suffix == ".md":
        try:
            import psycopg
            dsn = config.dsn(paths.estate(__file__) / ".env", env_first=False)
            with psycopg.connect(dsn, connect_timeout=3) as conn:
                conn.execute(
                    "INSERT INTO messages (from_agent, from_org, to_agent, to_org, thread, intent, body) "
                    "VALUES ('seed','local','steward','local','org-news','milestone',%s)",
                    (f"org-news (auto, scribe) — charter amendment ratified via owner path: {rel}. "
                     f"Read the file for the diff before proposing anything in its territory.",))
        except Exception:
            pass  # the commit stands even if the announcement fails


if __name__ == "__main__":
    main()
