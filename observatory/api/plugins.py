"""astryx observatory · the company's PLUGINS (PLUGINS-PLAN.md phase 4): the marketplace, and what is installed.

    GET    /api/plugins                    {plugins: [installed, each with its setup state], home, policy}
    GET    /api/plugins/catalog            {plugins: [the catalog, each with installed / update / blocked], error?}
    POST   /api/plugins/install            {id, version?}: from the catalog; it arrives disabled
    POST   /api/plugins/sideload           {manifest}: an unverified container plugin, where the site allows those
    POST   /api/plugins/{id}/update        to the catalog's latest
    PUT    /api/plugins/{id}/settings      {values: {key: value}}: a secret's empty value keeps what is set
    POST   /api/plugins/{id}/enable        {on: true|false}
    PUT    /api/plugins/home               {id}: the channel the owner's un-threaded messages ring on ("" = web chat)
    DELETE /api/plugins/{id}?purge=1       uninstall (purge: its data too)
    GET    /api/plugins/{id}/setup         the plugin's own setup state (needs_config · pairing {qr|code|url} · ready)

WHO MAY: the company's owner only (main.privacy_gate's default for /api, and each handler judges again). What may be
installed is the site's policy (astryx.plugins.catalog): its super admin's, mirrored to every company. No response
carries a secret: a secret setting shows only as set and its last four characters (store.public).
"""
from __future__ import annotations

import asyncio
import sys

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from astryx.plugins import catalog as C, host as H, market, store

router = APIRouter()
_owner = lambda request: False          # noqa: E731 — main.is_owner; unbound = nobody (deny by default)


def bind(owner) -> None:
    global _owner
    _owner = owner


def _j(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={"cache-control": "no-store"})


def _no(status: int, why: str) -> JSONResponse:
    return _j({"error": why}, status)


async def _body(request: Request) -> dict:
    try:
        d = await request.json()
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


async def _run(fn, *a, **kw):
    """A market call (it fetches, unpacks, calls the root tool) off the loop; a refusal is a 400 in words."""
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except (C.Refused, store.Invalid) as e:
        return _no(400, str(e))
    except KeyError:
        return _no(404, "not installed")
    except Exception as e:  # noqa: BLE001 — never a bare 500 page: the reason to the journal, words to the owner
        print(f"plugins: {getattr(fn, '__name__', fn)} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return _no(500, "that failed on the server; its log says why")


@router.get("/api/plugins")
async def installed(request: Request):
    if not _owner(request):
        return _no(403, "the owner's")
    v = market.view()
    on = [p["id"] for p in v["plugins"] if p.get("enabled")]
    states = dict(zip(on, await asyncio.gather(*(H.setup_state(i) for i in on))))
    for p in v["plugins"]:
        p["state"] = states.get(p["id"], {"state": "disabled"}) if p.get("enabled") else {"state": "disabled"}
    return _j({**v, "policy": C.policy().view()})


@router.get("/api/plugins/catalog")
async def browse(request: Request):
    if not _owner(request):
        return _no(403, "the owner's")
    pol = C.policy()
    try:
        plugins = await asyncio.to_thread(C.fetch, pol, fresh=request.query_params.get("fresh") == "1")
    except C.Refused as e:
        return _j({"plugins": [], "error": str(e), "policy": pol.view()})
    except Exception as e:  # noqa: BLE001
        print(f"plugins: the catalog failed: {type(e).__name__}: {e}", file=sys.stderr)
        return _j({"plugins": [], "error": "the catalog could not be read", "policy": pol.view()})
    return _j({"plugins": market.catalog_view(pol, plugins), "policy": pol.view()})


@router.post("/api/plugins/install")
async def install(request: Request):
    if not _owner(request):
        return _no(403, "the owner's")
    j = await _body(request)
    pid, ver = j.get("id"), j.get("version") or ""
    if not market.valid_id(pid) or not isinstance(ver, str):
        return _no(400, "send {id, version?}")
    got = await _run(market.install, pid, ver)
    return got if isinstance(got, JSONResponse) else _j(store.public(got))


@router.post("/api/plugins/sideload")
async def sideload(request: Request):
    if not _owner(request):
        return _no(403, "the owner's")
    got = await _run(market.sideload, (await _body(request)).get("manifest"))
    return got if isinstance(got, JSONResponse) else _j(store.public(got))


@router.put("/api/plugins/home")
async def set_home(request: Request):
    if not _owner(request):
        return _no(403, "the owner's")
    pid = (await _body(request)).get("id", "")
    if pid != "" and not market.valid_id(pid):
        return _no(400, "send {id} (\"\" for the web chat)")
    got = await _run(store.set_home, pid)
    return got if isinstance(got, JSONResponse) else _j({"home": store.home()})


@router.post("/api/plugins/{pid}/update")
async def update(request: Request, pid: str):
    if not _owner(request) or not market.valid_id(pid):
        return _no(403, "the owner's")
    got = await _run(market.update, pid)
    return got if isinstance(got, JSONResponse) else _j(store.public(got))


@router.put("/api/plugins/{pid}/settings")
async def configure(request: Request, pid: str):
    if not _owner(request) or not market.valid_id(pid):
        return _no(403, "the owner's")
    values = (await _body(request)).get("values")
    if not isinstance(values, dict):
        return _no(400, "send {values: {key: value}}")
    got = await _run(store.configure, pid, values)
    if isinstance(got, JSONResponse):
        return got
    if got.get("enabled"):
        await H.configure(pid)                 # the running plugin takes its new settings
    return _j(store.public(got))


@router.post("/api/plugins/{pid}/enable")
async def enable(request: Request, pid: str):
    if not _owner(request) or not market.valid_id(pid):
        return _no(403, "the owner's")
    j = await _body(request)
    on = j.get("on")
    if not isinstance(on, bool):
        return _no(400, "send {on: true|false, accepted?: true}")
    got = await _run(market.enable, pid, on, accepted=j.get("accepted") is True)
    return got if isinstance(got, JSONResponse) else _j(store.public(got))


@router.delete("/api/plugins/{pid}")
async def remove(request: Request, pid: str):
    if not _owner(request) or not market.valid_id(pid):
        return _no(403, "the owner's")
    got = await _run(market.uninstall, pid, purge=request.query_params.get("purge") == "1")
    if isinstance(got, JSONResponse):
        return got
    return _j({"ok": True}) if got else _no(404, "not installed")


@router.get("/api/plugins/{pid}/setup")
async def setup(request: Request, pid: str):
    if not _owner(request) or not market.valid_id(pid):
        return _no(403, "the owner's")
    if store.get(pid) is None:
        return _no(404, "not installed")
    return _j(await H.setup_state(pid))
