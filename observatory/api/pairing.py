"""observatory · pairing: a login command's output (a QR code as text), streamed to the owner while they scan it.

One stream for every account linked by QR: WhatsApp's bridge (main.py) and a plugin's own login (plugins.py)."""
from __future__ import annotations

import asyncio
import time

from fastapi import Request
from fastapi.responses import StreamingResponse

LIMIT_S = 180
_closing: set[asyncio.Task] = set()                 # a loop holds its tasks weakly


def stream(request: Request, argv, before=None, after=None, said=None) -> StreamingResponse:
    """Run `argv` and stream its lines until it ends, the viewer leaves, or LIMIT_S. `before()` and `after()` are
    blocking and bracket the run; `said(returncode)` is a last line in our own words (returncode None: we stopped it)."""
    async def lines():
        p = rc = opening = None
        loop = asyncio.get_running_loop()

        async def close():
            if opening:                            # a viewer who left early doesn't stop its thread: wait for it
                await asyncio.gather(opening, return_exceptions=True)
            await asyncio.to_thread(after)
        try:
            if before:
                opening = loop.create_task(asyncio.to_thread(before))
                await asyncio.shield(opening)
            p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            deadline = time.monotonic() + LIMIT_S
            while time.monotonic() < deadline and not await request.is_disconnected():
                try:
                    ln = await asyncio.wait_for(p.stdout.readline(), timeout=2)
                except asyncio.TimeoutError:
                    continue
                if not ln:
                    rc = await p.wait()
                    break
                yield ln
            if said:
                yield f"\n\n{said(rc)}\n".encode()
        finally:
            if p is not None and p.returncode is None:
                p.kill()
            if after:                              # its own task: a viewer who leaves cancels every await in here
                t = loop.create_task(close())
                _closing.add(t)
                t.add_done_callback(_closing.discard)
    return StreamingResponse(lines(), media_type="text/plain; charset=utf-8", headers={"cache-control": "no-store"})
