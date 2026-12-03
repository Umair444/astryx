#!/usr/bin/env python3
"""astryx · staff: hire and retire the org's agents without a shell (agents have none).

hire writes the charter into the agents/ tree, puts the agent in runtime.json as a resident on arun, and renders its
home with the engine's own scripts/spawn.sh. The org's watcher (astryx-arun-sync@<org>.path) sees runtime.json change
and restarts the org's arun bridge, which puts the new agent to the runtime: it is at its desk within a minute.
retire marks an agent stopped (its charter and records stay; hire the same name to bring it back).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ORGH = Path(os.environ.get("ASTRYX_HOME", "")).resolve()
ENGINE = Path(os.environ.get("ASTRYX_ENGINE", "/home/astryx/astryx"))
NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
RESERVED = {"seed", "owner", "astryx", "local", "all"}

mcp = FastMCP("staff")


def _roster() -> dict:
    try:
        return json.loads((ORGH / "runtime.json").read_text())
    except (OSError, ValueError):
        return {}


def _save(r: dict) -> None:
    # written in place (not renamed over), so the file keeps its permissions and the watcher sees the write
    with open(ORGH / "runtime.json", "w") as f:
        f.write(json.dumps(r, indent=1) + "\n")


def _charter(name: str) -> Path | None:
    hits = list((ORGH / "agents").rglob(f"{name}.md"))
    return hits[0] if hits else None


@mcp.tool()
def staff() -> str:
    """The org's agents: name, where the charter is, and whether each is working or retired."""
    r, rows = _roster(), []
    for p in sorted((ORGH / "agents").rglob("*.md")):
        if p.name in {"onboard.md"} or ".example" in p.name:
            continue
        e = r.get(p.stem) or {}
        state = "retired" if e.get("stopped") else "working" if e.get("runtime") == "arun" else "no body"
        rows.append(f"{p.stem}  {state}  {p.relative_to(ORGH)}")
    return "\n".join(rows) or "(nobody)"


@mcp.tool()
def hire(name: str, charter: str, team: str = "") -> str:
    """Bring a new agent into the org. `name`: lowercase, letters/digits/hyphens (its identity on the wire).
    `charter`: its whole charter in markdown (a personality with duties; optional machine lines such as
    `Heartbeat: <cron>`, `Grants: <servers>`, `Rank: <n>`). `team`: a composite folder under agents/ to put it in.
    Re-hiring a retired name brings it back with the new charter."""
    if not NAME.fullmatch(name) or name in RESERVED:
        return "refused: name must be 2-31 chars of a-z, 0-9, '-', starting with a letter (and not a reserved name)"
    if team and not NAME.fullmatch(team):
        return "refused: bad team name"
    if not charter.strip():
        return "refused: empty charter"
    r = _roster()
    old = _charter(name)
    if old and not (r.get(name) or {}).get("stopped"):
        return f"refused: {name} already works here ({old.relative_to(ORGH)})"
    path = old or (ORGH / "agents" / team / f"{name}.md" if team else ORGH / "agents" / f"{name}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(charter.rstrip() + "\n")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "ASTRYX_HOME": str(ORGH)}
    try:
        run = subprocess.run([str(ENGINE / "scripts" / "spawn.sh"), name], cwd=ENGINE, env=env, capture_output=True,
                             text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return f"error: rendering {name}'s home timed out; its charter is at {path.relative_to(ORGH)}"
    if run.returncode != 0:
        return f"error: {name}'s home did not render: {(run.stderr or run.stdout)[-800:]}"
    r[name] = {"runtime": "arun", "resident": True}
    _save(r)
    return f"hired {name} ({path.relative_to(ORGH)}); at its desk within a minute"


@mcp.tool()
def retire(name: str) -> str:
    """Stop an agent for good: it takes no more mail or heartbeats. Its charter and records stay."""
    if name == "seed":
        return "refused: the seed is the org"
    r = _roster()
    if name not in r:
        return f"refused: no agent {name}"
    r[name]["stopped"] = True
    _save(r)
    return f"retired {name}"


if __name__ == "__main__":
    mcp.run()
