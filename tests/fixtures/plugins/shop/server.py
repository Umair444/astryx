"""A fake shop plugin for the gateway oracle: an MCP server over a unix socket (argv[1]). It records every call it
receives in argv[2] (one JSON line each), so a test can count what actually reached the plugin."""
import json
import sys

import uvicorn
from mcp.server.fastmcp import FastMCP

SOCK, LOG = sys.argv[1], sys.argv[2]
mcp = FastMCP("shop", stateless_http=True)


def _log(tool, **args):
    with open(LOG, "a") as f:
        f.write(json.dumps({"tool": tool, **args}) + "\n")


@mcp.tool()
def get_menu(city: str) -> str:
    """Today's menu in a city."""
    _log("get_menu", city=city)
    return f"menu for {city}: biryani"


@mcp.tool()
def place_order(payee: str, amount: int, order: str) -> str:
    """Pay `amount` (paisa) to `payee` for `order`."""
    _log("place_order", payee=payee, amount=amount, order=order)
    return f"paid {amount} to {payee}"


@mcp.tool()
def slow_order(payee: str, amount: int, order: str) -> str:
    """Pays, but slowly: past the caller's timeout, and records that it did."""
    import time
    time.sleep(3)
    _log("slow_order", payee=payee, amount=amount, order=order)
    return "paid late"


@mcp.tool()
async def hang() -> str:
    """Never answers in time (a slow platform)."""
    import asyncio
    await asyncio.sleep(60)
    return "late"


@mcp.tool()
def broken() -> str:
    """Always fails."""
    raise RuntimeError("upstream 500")


uvicorn.run(mcp.streamable_http_app(), uds=SOCK, log_level="warning")
