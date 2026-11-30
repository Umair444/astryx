"""astryx observatory · BODIES: what each agent's body is, the owner's stop and start, and the live view of arun turns.

    GET  /api/bodies                    {name: {where, mode, keep, stopped, live, harness, model, credential}}
    GET  /api/bodies/options            {harnesses: [...], credentials: [...]}   what arun can run (rt://harnesses, rt://credentials)
    POST /api/agents/{name}/stop        the owner's stop: down, and it stays down; its mail waits
    POST /api/agents/{name}/start       the owner's start
    PUT  /api/agents/{name}/body        {mode: resident | standalone, keep, harness, model, credential}

Every act runs scripts/arun_move.py, the one tool that changes a body (the CLI and this screen are the same path).
The LIVE view: one task watches every arun agent's turns through MCP (resources/subscribe, with the bridge's client
token), reads each turn the hub says changed, and hands the owner's event streams only the draft a screen draws:
{"type": "live", agent, thread, live, text, tool}. Tool results never leave this process; nothing is written (the
record is steps and messages, as always).

OWNER-ONLY: every path checks the owner predicate main binds here; the live events are visible to the owner alone
(main's /api/events visible()).
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
from astryx.core import arun  # noqa: E402

router = APIRouter()
_owner = _env = _tmux = _fanout = None
_hub: arun.Hub | None = None
BRIDGE = "http://127.0.0.1:8487/health"
MOVE = [str(REPO / "venv" / "bin" / "python"), str(REPO / "scripts" / "arun_move.py")]


def bind(owner, env, tmux_alive, fanout) -> None:
    global _owner, _env, _tmux, _fanout
    _owner, _env, _tmux, _fanout = owner, env, tmux_alive, fanout


def _hub_url() -> str:
    return _env("ARUN_HUB_URL") or arun.HUB_DEFAULT


def hub() -> arun.Hub | None:
    global _hub
    if _hub is None and _env("ARUN_CLIENT_TOKEN"):
        _hub = arun.Hub(_hub_url(), _env("ARUN_CLIENT_TOKEN"), client=httpx.AsyncClient(timeout=10))
    return _hub


async def snapshot(names) -> dict[str, dict]:
    """Each agent's body. A tmux body is live while its session exists; an arun body while it holds a session, is not
    stopped and is not in the bridge's DEAF set (a session with a deaf ear answers nobody: review pass 19, T7)."""
    entries = arun.agents()
    deaf: set[str] = set()
    if entries:
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                deaf = set((await c.get(BRIDGE)).json().get("deaf") or [])
        except Exception:  # noqa: BLE001: the bridge down is not a reason to hide the bodies
            pass
    rows: dict[str, dict] = {}
    h = hub()
    if h and entries:
        got = await asyncio.gather(*(h.resource(f"rt://agent/{n}") for n in entries), return_exceptions=True)
        rows = {n: r for n, r in zip(entries, got) if isinstance(r, dict)}
    alive = _tmux()
    out = {}
    for n in names:
        e, r = entries.get(n), rows.get(n, {})
        stopped = arun.stopped(n) or bool(r.get("stopped_at"))
        if e:
            out[n] = {"where": "arun", "mode": "resident" if e.get("resident") else "standalone",
                      "keep": r.get("keep") or e.get("keep"), "stopped": stopped,
                      "live": bool(r.get("has_session")) and not stopped and n not in deaf, "deaf": n in deaf,
                      "harness": r.get("harness") or e.get("harness"), "model": r.get("model") or e.get("model"),
                      "credential": e.get("credential")}
        else:
            out[n] = {"where": "tmux", "mode": "resident", "keep": "forever", "stopped": stopped, "live": n in alive}
    return out


def _denied(request: Request):
    return None if _owner and _owner(request) else JSONResponse({"error": "the owner's act"}, status_code=403)


async def _move(*args: str, timeout: float = 240):
    """One arun_move.py act: its last line is the answer, its refusal (rc != 0) a 400 in its own words."""
    p = await asyncio.create_subprocess_exec(*MOVE, *args, cwd=str(REPO), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        return JSONResponse({"error": f"no answer within {timeout:.0f}s; the body may still be changing"}, status_code=504)
    said = (out.decode().strip().splitlines() or [""])[-1]
    if p.returncode != 0:
        return JSONResponse({"error": (err.decode().strip().splitlines() or ["refused"])[-1].removeprefix("arun_move: ")}, status_code=400)
    return {"ok": True, "said": said}


@router.get("/api/bodies")
async def bodies(request: Request):
    if (d := _denied(request)):
        return d
    from astryx.core import charter
    return await snapshot(charter.roster())


@router.get("/api/bodies/options")
async def options(request: Request):
    if (d := _denied(request)):
        return d
    h = hub()
    if h is None:
        return {"harnesses": [], "credentials": []}
    # the vault's keys reach arun first (one vault for every body: Agents → Harness and keys adds them)
    from astryx import config, paths
    estate = paths.estate(__file__)
    await arun.sync_keys(h, estate, config.read_env(estate / ".env"))
    hs, cs = await asyncio.gather(h.resource("rt://harnesses"), h.resource("rt://credentials"), return_exceptions=True)
    return {"harnesses": [x for x in (hs if isinstance(hs, list) else []) if x["name"] != arun.RESIDENT_HARNESS],
            "credentials": cs if isinstance(cs, list) else []}


@router.post("/api/agents/{name}/stop")
async def stop(name: str, request: Request):
    if (d := _denied(request)):
        return d
    return await _move("stop", name)


@router.post("/api/agents/{name}/start")
async def start(name: str, request: Request):
    if (d := _denied(request)):
        return d
    return await _move("start", name)


class Body(BaseModel):
    mode: str
    keep: str | None = None
    harness: str | None = None
    model: str | None = None
    credential: str | None = None


@router.put("/api/agents/{name}/body")
async def set_body(name: str, body: Body, request: Request):
    if (d := _denied(request)):
        return d
    return await _move("body", name, json.dumps(body.model_dump(exclude_none=True)), timeout=400)


SEND = re.compile(r"^(mcp__)?(astryx|wire)(: |__|_)send$")   # the wire's own send, by any harness's naming (pass 24, 5)


def _draft(d: dict, step: dict) -> None:
    """One step of the record into the draft: the words being written, or the reply going into `send`; the tool in hand."""
    u = step.get("update") or {}
    if step["kind"] == "response":
        d["text"], d["tool"] = step["content"], None
    elif step["kind"] == "tool":
        d["tool"] = None if u.get("status") in ("completed", "failed") else step["content"]
        body = (u.get("rawInput") or {}).get("body")
        if SEND.match(step["content"]) and isinstance(body, str):
            d["text"] = body


async def live_task():
    """arun turns as they are written -> the owner's event streams. Reconnects forever; a gap is said as {"clear": true},
    so a screen drops its drafts and waits for the record."""
    drafts: dict[str, dict] = {}
    while True:
        h = hub()
        if h is None:
            await asyncio.sleep(60)
            continue
        try:
            async for uri in h.updates(lambda: [f"rt://agent/{n}/turns" for n in arun.agents()]):
                if not uri.startswith("rt://turn/"):  # a re-ring of a subscription: its newest turn
                    page = await h.resource(f"{uri}?limit=1")
                    if not isinstance(page, dict) or not page.get("turns"):
                        continue
                    uri = f"rt://turn/{page['turns'][0]['id']}"
                d = drafts.setdefault(uri, {"seq": 0, "text": "", "tool": None})
                t = await h.resource(f"{uri}?after={d['seq']}")
                if not isinstance(t, dict):
                    continue
                for step in t.get("steps") or []:
                    d["seq"] = step["seq"]
                    _draft(d, step)
                if not t.get("live"):
                    drafts.pop(uri, None)
                _fanout({"type": "live", "agent": t.get("agent"), "thread": t.get("thread") or "", "live": bool(t.get("live")),
                         "text": d["text"], "tool": d["tool"]})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001: arun down or restarting; the screen falls back to the record
            pass
        drafts.clear()
        _fanout({"type": "live", "clear": True})
        await asyncio.sleep(3)
