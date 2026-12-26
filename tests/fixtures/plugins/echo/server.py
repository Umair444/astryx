#!/usr/bin/env python3
"""Echo: the fake channel plugin (tests only). An MCP server on $ASTRYX_PLUGIN_SOCKET answering core's fixed channel
calls (astryx.plugins.channel), each appended to $ASTRYX_PLUGIN_DATA/calls.jsonl so a test reads what core sent. A
chat named "u-broken" fails every call (a platform that is down). Inbound is the test's: it posts to
$ASTRYX_PLUGIN_DATA/inbound.sock with $ASTRYX_PLUGIN_TOKEN, as the plugin's own listener would."""
import itertools
import json
import os

import uvicorn
from mcp.server.fastmcp import FastMCP

DATA = os.environ["ASTRYX_PLUGIN_DATA"]
mcp = FastMCP("echo", stateless_http=True, log_level="WARNING")
ids = itertools.count(100)


def _log(tool: str, **args) -> dict:
    if args.get("chat") == "u-broken":
        raise RuntimeError("platform down")
    with open(os.path.join(DATA, "calls.jsonl"), "a") as f:
        f.write(json.dumps({"tool": tool, **args}) + "\n")
    return {"message_id": f"m{next(ids)}"}


@mcp.tool()
def send(chat: str, text: str = "", file: dict | None = None) -> dict:
    """Send text, or one file ({name, data: base64}), to a chat."""
    return _log("send", chat=chat, text=text, file=(file or {}).get("name"))


@mcp.tool()
def edit(chat: str, message_id: str, text: str) -> dict:
    """Replace a message's text."""
    return _log("edit", chat=chat, message_id=message_id, text=text)


@mcp.tool()
def unsend(chat: str, message_id: str) -> dict:
    """Delete a message."""
    return _log("unsend", chat=chat, message_id=message_id)


@mcp.tool()
def typing(chat: str) -> dict:
    """Show that someone is typing."""
    return _log("typing", chat=chat)


@mcp.tool()
def react(chat: str, message_id: str, emoji: str) -> dict:
    """React to a message."""
    return _log("react", chat=chat, message_id=message_id, emoji=emoji)


@mcp.tool()
def poll(chat: str, question: str, options: list[str], multi: int = 1) -> dict:
    """Post a native poll."""
    out = _log("poll", chat=chat, question=question, options=options, multi=multi)
    return {**out, "poll_id": "p" + out["message_id"]}


@mcp.tool(name="astryx_contacts")
def contacts(query: str, lookup: bool = False) -> dict:
    """Core's. `lookup` also asks the platform about a number: it knows no account for it."""
    known = [{"id": "u-ann", "kind": "person", "number": "15550001", "name": "Ann"},
             {"id": "880000000000077@" + "lid", "kind": "person", "number": "+15550002", "name": "Bo"}]
    asked = {"id": f"u-{query}", "kind": "person", "number": query, "name": f"+{query}", "registered": False}
    return {"contacts": [c for c in known if any(query.lower() in (c[k] or "").lower() for k in ("id", "number", "name"))]
            + [asked] * lookup}


@mcp.tool(name="astryx_history")
def history(chat: str, limit: int = 200, cursor: str = "") -> dict:
    """Core's."""
    return {"messages": [], "cursor": None}


@mcp.tool(name="astryx_chats")
def chats() -> dict:
    """Core's."""
    return {"chats": [{"id": i, "kind": k, "name": i, "last": None} for i, k in (("u-ann", "person"), ("g-shut", "group"), ("x", "other"))]}


if __name__ == "__main__":
    # shared-on-purpose: a unix socket in the test's own temp folder, never a host port or registry
    uvicorn.run(mcp.streamable_http_app(), uds=os.environ["ASTRYX_PLUGIN_SOCKET"], log_level="warning")
