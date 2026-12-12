"""astryx · plugins · host: the observatory's client of the company's plugin host (astryx-channels).

The host serves its admin calls on loopback behind the host token (<plugins>/host.token, written by the host, 0600,
readable by the org's services). Every call answers None when the host is down or refuses: the caller shows "unknown",
never an error page."""
from __future__ import annotations

import os

import httpx

from . import store


def port() -> int:
    if os.environ.get("ASTRYX_CHANNELS_PORT"):
        return int(os.environ["ASTRYX_CHANNELS_PORT"])
    try:
        from astryx import orgs
        return int(orgs.port("astryx-channels") or 8486)
    except Exception:  # noqa: BLE001
        return 8486


def token() -> str:
    try:
        return (store.root() / "host.token").read_text().strip()
    except OSError:
        return ""


async def call(method: str, path: str, body: dict | None = None, timeout: float = 5) -> dict | None:
    tok = token()
    if not tok:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.request(method, f"http://127.0.0.1:{port()}{path}", json=body,
                                headers={"Authorization": f"Bearer {tok}"})
        d = r.json()
        return d if isinstance(d, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


async def setup_state(pid: str) -> dict:
    """The plugin's own setup state (needs_config · pairing {qr|code|url} · ready · error), or stopped / unknown."""
    return await call("GET", f"/v1/admin/{pid}/setup") or {"state": "unknown"}


async def configure(pid: str) -> dict:
    """Hand the running plugin its settings again (after the owner changed them)."""
    return await call("POST", f"/v1/admin/{pid}/configure", timeout=20) or {"ok": False, "error": "the host is not answering"}


async def health() -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            return (await c.get(f"http://127.0.0.1:{port()}/health")).json()
    except (httpx.HTTPError, ValueError):
        return None
