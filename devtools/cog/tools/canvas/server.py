#!/usr/bin/env python3
"""astryx · canvas: paint the owner's canvases without a shell (agents have none).

The same write path as the engine's src/astryx/core/canvas.py (its publish, set_data, get_data and guide), as tools:
the page html goes in as an argument (or as a file in the org's folder), never through a command line. Who may write
is canvas.py's own rule (the canvas's agent, its crew, seed, painter).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ENGINE = Path(os.environ.get("ASTRYX_ENGINE", "/home/astryx/astryx"))
sys.path.insert(0, str(ENGINE / "src"))
sys.path.insert(0, str(ENGINE))
from astryx.core import canvas as cv  # noqa: E402

import psycopg  # noqa: E402

ORGH = Path(os.environ.get("ASTRYX_HOME", "")).resolve()
AGENT = os.environ.get("ASTRYX_AGENT", "")

mcp = FastMCP("canvas")

TOOL_NOTE = ("\n\nWITHOUT A SHELL (this org's agents): use the canvas tools, not the commands above. "
             "canvas_publish(id, html) = `canvas.py publish`; canvas_set(id, key, value_json) = `canvas.py set`; "
             "canvas_get(id, key) = `canvas.py get`; canvas_list() = `canvas.py list`. Write long pages to a file with "
             "the files tool first and pass `file` instead of `html`. There is no preview: publish, then ask the "
             "viewer, or read the canvas's thread for its page errors.")


def _conn():
    return psycopg.connect(cv.dsn(), autocommit=False)


def _who() -> str:
    return AGENT or "owner"


def _page(html: str, file: str) -> str:
    if html:
        return html
    if not file:
        raise cv.CanvasError("give the page as `html`, or as `file` (a path in the org's folder)")
    p = (ORGH / file).resolve()
    if not (p == ORGH or ORGH in p.parents) or p.name.startswith(".env"):
        raise cv.CanvasError(f"{file}: outside this org's folder")
    return p.read_text()


@mcp.tool()
def canvas_guide() -> str:
    """The canvas authoring contract (what a page may use, the `astryx` shim, live values). Read it once before
    painting."""
    return cv.GUIDE + TOOL_NOTE


@mcp.tool()
def canvas_list() -> str:
    """The org's canvases: id, version, agent, who it is for, tier, title."""
    with _conn() as c:
        rows = c.execute("SELECT id, title, agent, user_name, tier, version FROM canvases WHERE NOT archived "
                         "ORDER BY updated_at DESC").fetchall()
    return "\n".join(f"{r[0]:>4}  v{r[5]:<3} {r[2]:<12} {r[3]:<10} {r[4]:<8} {r[1]}" for r in rows) or "(no canvases)"


@mcp.tool()
def canvas_publish(id: str, html: str = "", file: str = "", note: str = "") -> str:
    """Publish a new version of canvas `id` (12, canvas-12 or cv:canvas-12): the page's BODY html, live on every open
    view at once. Give `html`, or `file` (a path in the org's folder written with the files tool)."""
    try:
        cid = cv.parse_id(id)
        with _conn() as c:
            v, notes = cv.publish(c, cid, _page(html, file), _who(), note or None)
            c.commit()
    except (cv.CanvasError, OSError) as e:
        return f"refused: {e}"
    return f"canvas {cid} → v{v} (live on every open view)" + "".join(f"\n  note: {x}" for x in notes)


@mcp.tool()
def canvas_set(id: str, key: str, value_json: str) -> str:
    """Set a live value on canvas `id`: the page reads it with astryx.data / astryx.on (see canvas_guide).
    `value_json` is JSON; a bare word is taken as a string."""
    try:
        val = json.loads(value_json)
    except json.JSONDecodeError:
        val = value_json
    try:
        cid = cv.parse_id(id)
        with _conn() as c:
            cv.set_data(c, cid, key, val, _who())
            c.commit()
    except cv.CanvasError as e:
        return f"refused: {e}"
    return f"canvas {cid} · {key} set"


@mcp.tool()
def canvas_get(id: str, key: str = "") -> str:
    """Read canvas `id`'s live values (all of them, or one `key`)."""
    try:
        with _conn() as c:
            return json.dumps(cv.get_data(c, cv.parse_id(id), key or None), indent=2)
    except cv.CanvasError as e:
        return f"refused: {e}"


if __name__ == "__main__":
    mcp.run()
