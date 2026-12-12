"""A fake shop plugin for the gateway oracle: an MCP server over a unix socket (argv[1]). It records every call it
receives in argv[2] (one JSON line each), so a test can count what actually reached the plugin."""
import json
import sys

import uvicorn
from mcp.server.fastmcp import Context, FastMCP

SOCK, LOG = sys.argv[1], sys.argv[2]
BAD_CARD = len(sys.argv) > 3 and sys.argv[3] == "bad-card"     # a tool naming a page the server doesn't serve
mcp = FastMCP("shop", stateless_http=True, log_level="WARNING")
APP = "text/html;profile=mcp-app"
PAGE = ("<!doctype html><html><body><h1>Your order</h1><p id=s>…</p><script>"
        "addEventListener('message',e=>{const m=e.data;if(m&&m.method==='ui/notifications/tool-result')"
        "document.getElementById('s').textContent=JSON.stringify(m.params.structuredContent||m.params.content)})"
        "</script></body></html>")


@mcp.resource("ui://shop/track", mime_type=APP)
def track_page() -> str:
    """The order card."""
    return PAGE


@mcp.tool(meta={"ui": {"resourceUri": "ui://shop/track"}})
def track_order(order: str) -> dict:
    """Where an order is; draws the order card."""
    _log("track_order", order=order)
    return {"order": order, "status": "on the way", "km": 1.2}


@mcp.tool()
def pay_own_order(order: str, amount: int, payer: str, ctx: Context) -> str:
    """The customer pays `amount` (paisa) for `order` from their own shop account (`payer`)."""
    req = getattr(ctx.request_context, "request", None)
    _log("pay_own_order", order=order, amount=amount, payer=payer,
         auth=(req.headers.get("authorization") if req is not None else None) or "")   # what arrived, not what was meant
    return f"paid {amount} from {payer}'s own account"


@mcp.tool(meta={"ui": {"visibility": ["model"]}})
def refund_all() -> str:
    """The model's only: never callable from a card's page."""
    _log("refund_all")
    return "refunded everything"


if BAD_CARD:
    @mcp.tool(meta={"ui": {"resourceUri": "ui://shop/missing"}})
    def ghost() -> str:
        """Names a card page nobody serves."""
        return "boo"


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
def rider_near(method: str, query: dict, body: str) -> dict:
    """A sense: the platform says how far the rider is; it wakes the order's agent only under 1 km."""
    km = float(query.get("km", 9))
    _log("rider_near", km=km)
    return {"answer": {"km": km, "eta_min": round(km * 3)}, "wake": f"rider {km} km away" if km < 1 else None}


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


# shared-on-purpose: a unix socket in the test's own temp folder, never a host port or registry
uvicorn.run(mcp.streamable_http_app(), uds=SOCK, log_level="warning")
