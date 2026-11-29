"""astryx as a client of arun, the agents runtime (github.com/Umair444/agents-runtime).

arun is its own standard; astryx reaches it only through the hub's MCP surface, with a client token (`arun client
<tenant> <name>`, kept in .env as ARUN_CLIENT_TOKEN, never printed). An agent runs on arun when its OWN runtime.json
entry says "runtime": "arun" (never through '*': moving an agent is one deliberate act per agent):

    "probe": {"runtime": "arun", "harness": "opencode", "model": "gpt-5.4-nano", "credential": "openai"}

harness/model/credential name the runtime's harness spec, model and credential row (not astryx's vault). spawn.sh
starts no tmux for such an agent; bridges/arun.py syncs its charter and carries its mail both ways.

    python src/astryx/core/arun.py on <agent>     exit 0 when the agent runs on arun, 1 otherwise
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astryx import paths  # noqa: E402

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def agents(runtime: dict | None = None) -> dict[str, dict]:
    """{name: entry} of every agent whose own runtime.json entry puts it on arun."""
    if runtime is None:
        try:
            runtime = json.loads((paths.estate(__file__) / "runtime.json").read_text())
        except (OSError, ValueError):
            return {}
    return {n: e for n, e in (runtime or {}).items()
            if n != "*" and NAME.match(n) and isinstance(e, dict) and e.get("runtime") == "arun"}


class HubError(RuntimeError):
    pass


class Hub:
    """The hub's MCP over streamable HTTP: one JSON-RPC POST per call."""

    def __init__(self, url: str, token: str, client=None):
        import httpx
        self.url, self.token, self.n = url, token, 0
        self.http = client or httpx.AsyncClient(timeout=60)

    async def tool(self, name: str, args: dict) -> dict:
        self.n += 1
        r = await self.http.post(self.url, headers={"Authorization": f"Bearer {self.token}"},
                                 json={"jsonrpc": "2.0", "id": self.n, "method": "tools/call",
                                       "params": {"name": name, "arguments": args}})
        if r.status_code != 200:
            raise HubError(f"{name}: http {r.status_code}")
        v = r.json()
        if "error" in v:
            raise HubError(f"{name}: {v['error'].get('message')}")
        res = v.get("result") or {}
        text = (res.get("content") or [{}])[0].get("text", "")
        if res.get("isError"):
            raise HubError(f"{name}: {text}")
        return res.get("structuredContent") or (json.loads(text) if text.startswith("{") else {})


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "on":
        sys.exit(0 if sys.argv[2] in agents() else 1)
    print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
    sys.exit(2)
