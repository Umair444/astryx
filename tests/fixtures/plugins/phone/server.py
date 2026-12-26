"""A `login: qr` plugin for the oracles: it answers core's sign_in with whatever the test wrote in <data>/answer.json, and
notes each `start`. Run: python server.py <socket> <data>"""
import json
import socket
import sys
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP

sock, data = Path(sys.argv[1]), Path(sys.argv[2])
mcp = FastMCP("phone", stateless_http=True, log_level="WARNING")


@mcp.tool()
def hello() -> str:
    """Says hello."""
    return "hello"


@mcp.tool(name="astryx_sign_in")
def sign_in(start: bool = False) -> dict:
    """Core's."""
    if start:
        with (data / "started").open("a") as f:
            f.write("x")
    return json.loads((data / "answer.json").read_text())


s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(str(sock))
# shared-on-purpose: a unix socket in the test's own temp folder, never a host port or registry
uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="warning")).run(sockets=[s])
