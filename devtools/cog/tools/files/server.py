#!/usr/bin/env python3
"""astryx · files: an agent's hands on its org's folder, the same for every harness.

Agents have no harness built-ins (no shell, no Read/Write of Claude's or opencode's own): files are reached through this
server alone. It reads, creates and edits plain files, and lists and searches them. It never runs anything, and what it
writes is never executable.

Where: the org's HOME (ASTRYX_HOME; relative paths start there, as charters write them) and the agent's Claude auto-memory folder ($HOME/.claude/projects/*/memory). A path
is resolved (symlinks too) before it is checked, so a link out of the org leads nowhere. Never: `.env` (the org's
secrets), `.mcp.json` and `.claude/` settings (an agent's capabilities and login), `runtime.json` (the roster: the
staff tool's), and nothing is ever deleted.
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ORGH = Path(os.environ.get("ASTRYX_HOME", "")).resolve()
CLAUDE_PROJECTS = (Path(os.environ.get("HOME", "/nonexistent")) / ".claude" / "projects").resolve()
READ_MAX = 200_000
WRITE_MAX = 1_000_000
SECRET = {".env", ".mcp.json"}

mcp = FastMCP("files")


class Refused(Exception):
    pass


def _memory_dir(p: Path) -> bool:
    try:
        rel = p.relative_to(CLAUDE_PROJECTS)
    except ValueError:
        return False
    return len(rel.parts) >= 2 and rel.parts[1] == "memory"


def resolve(path: str, write: bool = False) -> Path:
    """An agent's path (relative = from the org's folder, as charters write them) to a checked absolute one, or Refused."""
    if not path:
        raise Refused("no path")
    raw = Path(os.path.expanduser(path))
    p = (raw if raw.is_absolute() else ORGH / raw).resolve()
    in_org = p == ORGH or ORGH in p.parents
    if not (in_org or _memory_dir(p)):
        raise Refused(f"{path}: outside this org's folder")
    parts = set(p.parts)
    if p.name in SECRET or p.name.startswith(".env"):
        raise Refused(f"{path}: the org's secrets are not readable here")
    if in_org and ".claude" in parts:
        raise Refused(f"{path}: an agent's settings are not reachable here")
    if write and in_org and p == ORGH / "runtime.json":
        raise Refused("runtime.json is the roster: hire and retire with the staff tool")
    return p


def _err(e: Exception) -> str:
    return f"refused: {e}" if isinstance(e, Refused) else f"error: {e}"


@mcp.tool()
def read_file(path: str, offset: int = 0, limit: int = 2000) -> str:
    """Read a text file in the org's folder (relative paths are from the org's folder: `local.md`, `memory/wiki/x.md`,
    your own home is `homes/<you>/`). Lines numbered from 1; `offset`
    skips that many lines, `limit` caps how many come back."""
    try:
        p = resolve(path)
        if p.is_dir():
            return f"{path} is a folder: use list_dir"
        lines = p.read_text(errors="replace").splitlines()
        out = [f"{i + 1}\t{line}" for i, line in enumerate(lines[offset:offset + limit], start=offset)]
        text = "\n".join(out)
        more = len(lines) - offset - limit
        return (text[:READ_MAX] + ("\n… (cut)" if len(text) > READ_MAX else "")
                + (f"\n… {more} more lines (offset={offset + limit})" if more > 0 else "")) or "(empty file)"
    except Exception as e:
        return _err(e)


@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Create a file, or replace one, with `content` (folders are made as needed). Plain files only: never executable."""
    try:
        p = resolve(path, write=True)
        if len(content.encode()) > WRITE_MAX:
            return f"refused: more than {WRITE_MAX} bytes"
        if p.is_dir():
            return f"refused: {path} is a folder"
        p.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        p.write_text(content)
        os.chmod(p, 0o664 if not existed else (p.stat().st_mode & 0o666))
        return f"{'replaced' if existed else 'created'} {p} ({len(content)} chars)"
    except Exception as e:
        return _err(e)


@mcp.tool()
def edit_file(path: str, old: str, new: str, replace_all: bool = False) -> str:
    """Replace the text `old` with `new` in a file. `old` must occur exactly once unless replace_all is true."""
    try:
        p = resolve(path, write=True)
        text = p.read_text()
        n = text.count(old)
        if not old or n == 0:
            return "refused: `old` not found"
        if n > 1 and not replace_all:
            return f"refused: `old` occurs {n} times; give more context or replace_all"
        p.write_text(text.replace(old, new) if replace_all else text.replace(old, new, 1))
        return f"edited {p} ({n if replace_all else 1} replacement{'s' if replace_all and n > 1 else ''})"
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_dir(path: str = ".") -> str:
    """List a folder: sub-folders end in /, files show their size."""
    try:
        p = resolve(path)
        rows = []
        for c in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name)):
            if c.name in SECRET or c.name.startswith(".env"):
                continue
            rows.append(f"{c.name}/" if c.is_dir() else f"{c.name}  {c.stat().st_size}")
        return "\n".join(rows) or "(empty)"
    except Exception as e:
        return _err(e)


def _walk(root: Path, limit: int = 20_000):
    n = 0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in {".git", "node_modules", ".claude", "__pycache__"}
                   and not (Path(d) / x).is_symlink()]
        for f in files:
            if f in SECRET or f.startswith(".env"):
                continue
            n += 1
            if n > limit:
                return
            yield Path(d) / f


@mcp.tool()
def find_files(pattern: str, path: str = ".") -> str:
    """Files under `path` whose path matches a glob (`*.md`, `memory/wiki/*.md`), at most 200."""
    try:
        root = resolve(path)
        hits = [str(f.relative_to(root)) for f in _walk(root)
                if fnmatch.fnmatch(str(f.relative_to(root)), pattern) or fnmatch.fnmatch(f.name, pattern)]
        return "\n".join(sorted(hits)[:200]) or "(none)"
    except Exception as e:
        return _err(e)


@mcp.tool()
def search_files(regex: str, path: str = ".", glob: str = "*") -> str:
    """Lines matching a regular expression in files under `path` (optionally only names matching `glob`), at most 200."""
    try:
        root, rx, out = resolve(path), re.compile(regex), []
        for f in _walk(root):
            if not fnmatch.fnmatch(f.name, glob):
                continue
            try:
                for i, line in enumerate(f.read_text(errors="strict").splitlines(), 1):
                    if rx.search(line):
                        out.append(f"{f.relative_to(root)}:{i}: {line[:300]}")
                        if len(out) >= 200:
                            return "\n".join(out) + "\n… (first 200)"
            except (UnicodeDecodeError, OSError):
                continue
        return "\n".join(out) or "(no match)"
    except Exception as e:
        return _err(e)


if __name__ == "__main__":
    mcp.run()
