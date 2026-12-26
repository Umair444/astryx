"""A channel plugin that shares its contacts, for the oracles. Run: python server.py <socket> <chats.json>"""
import json
import socket
import sys
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("book", stateless_http=True, log_level="WARNING")
PAGE = 2                                            # it may give fewer than asked, with a cursor to the rest


@mcp.tool(name="astryx_contacts")
def contacts(query: str, lookup: bool = False) -> dict:
    return {"contacts": [{"id": "u-ann", "kind": "person", "number": None, "name": f"{query} {lookup}"}]}


@mcp.tool(name="astryx_chats")
def chats() -> dict:
    return json.loads(Path(sys.argv[2]).read_text())      # whatever the test wrote


def message(i) -> dict:
    return {"id": str(i), "at": None, "from_me": True, "sender": None, "sender_name": None, "text": "", "media": None}


@mcp.tool(name="astryx_history")
def history(chat: str, limit: int = 200, cursor: str = "") -> dict:
    if chat == "stuck":
        return {"messages": [message(0)], "cursor": "same"}
    start = int(cursor or 0)
    ids = list(range(5))[start:start + min(limit, PAGE)]
    end = start + len(ids)
    return {"messages": [message(i) for i in ids], "cursor": str(end) if end < 5 else None}


s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1])
# shared-on-purpose: a unix socket in the test's own temp folder, never a host port or registry
uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="warning")).run(sockets=[s])
