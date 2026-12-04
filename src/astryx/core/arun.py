"""astryx as a client of arun, the agents runtime (github.com/Umair444/agents-runtime).

arun is its own standard; astryx reaches it only through the hub's MCP surface, with a client token (`arun client
<tenant> <name>`, kept in .env as ARUN_CLIENT_TOKEN, never printed). An agent runs on arun when its OWN runtime.json
entry says "runtime": "arun" (never through '*': moving an agent is one deliberate act per agent):

    "probe": {"runtime": "arun", "harness": "opencode", "model": "gpt-5.4-nano", "credential": "openai"}

harness/model/credential name the runtime's harness spec, model and credential row (not astryx's vault). spawn.sh
starts no tmux for such an agent; bridges/arun.py syncs its charter and carries its mail both ways.

    python src/astryx/core/arun.py on <agent>        exit 0 when the agent runs on arun, 1 otherwise
    python src/astryx/core/arun.py resident <agent>  exit 0 when it is a RESIDENT on arun ("resident": true)
    python src/astryx/core/arun.py ear <.mcp.json>   mark a home's astryx server as an arun ear (spawn.sh)
    python src/astryx/core/arun.py stopped <agent>   exit 0 when the owner holds its body down (spawn.sh refuses it)

An entry may also carry "stopped": true (the owner's stop, honoured by spawn.sh for a tmux body and by the bridge for
an arun one) and, for a standalone, "keep": "turn" | "<seconds>" | "default". scripts/arun_move.py edits entries.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astryx import paths  # noqa: E402

NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HUB_DEFAULT = "http://127.0.0.1:8471/mcp"
RESIDENT_HARNESS = "claude-resident"
RESIDENT_TURN_S = 4 * 3600          # a resident's real turns run past 15 min (review R2: p99 20 min, max < 1 h)
# a resident whose charter names no Model: runs on the org's ASTRYX_DEFAULT_MODEL (a cog sets it in each org's .env from
# its super admin's setting, cogsettings), else this. arun's harness must offer it, or the agent never warms.
DEFAULT_MODEL = "opus"
# how long an idle resident keeps its process: "forever" (a tmux body's way, the default), "default" (arun's
# ARUN_KEEP_IDLE_S) or seconds. A cog sets ASTRYX_RESIDENT_KEEP in each org's .env from its super admin's setting
# (cogsettings ASTRYX_AGENT_SLEEP_MIN): a resting agent has no process, and its next message wakes it on its session.
RESIDENT_KEEP = re.compile(r"^(forever|default|[1-9][0-9]{1,6})$")

# what arun holds as a resident's charter: the real one is CLAUDE.md in its home, read by the harness itself
POINTER = ("You are {name}, a resident of this astryx org. Your charter, the org's law and your methods are CLAUDE.md in "
           "your working directory, as always. Your mail arrives as <channel source=\"astryx\" ...> tags exactly as before; "
           "act on them with your astryx tools and reply with the astryx `send` tool (to = the tag's from, thread = its "
           "thread). Never reply to telemetry (kind=\"step\").")


def resident_args(name: str, charter_path: Path, entry: dict) -> dict:
    """The hub `agent` arguments for a resident on arun: its home is its workspace, its own pool (one process, as a
    tmux body was), kept for ASTRYX_RESIDENT_KEEP (forever unless a cog says otherwise), the charter's Model: line. The session is never touched here: arun_move.py adopts it."""
    from astryx import config
    model = config.get("ASTRYX_DEFAULT_MODEL", "") or DEFAULT_MODEL
    keep = config.get("ASTRYX_RESIDENT_KEEP", "") or "forever"
    keep = keep if RESIDENT_KEEP.match(keep) else "forever"
    for line in charter_path.read_text().splitlines():
        if line.startswith("Model:"):
            model = line.split(":", 1)[1].strip() or model
            break
    return {"name": name, "charter": POINTER.format(name=name), "harness": entry.get("harness") or RESIDENT_HARNESS,
            "model": entry.get("model") or model, "keep": keep, "pool": name, "max_turn_s": RESIDENT_TURN_S,
            # its record is astryx's (messages, steps, turns, its transcript); arun keeps no second copy of its words,
            # which may carry tier content the door released to it alone (review pass 18, S3)
            "retain": "none",
            "workspace": str(paths.estate(__file__) / "homes" / name)}


# a standalone's keep when its entry names none: arun's default window (ARUN_KEEP_IDLE_S)
STANDALONE_KEEP = "default"


def standalone_args(name: str, charter_path: Path, entry: dict) -> dict:
    """The hub `agent` arguments for a STANDALONE agent: its whole charter is its prompt, the body its entry names, kept
    warm for the entry's `keep` ('turn' | '<seconds>' | 'default'). Every field a resident sets is set back to the
    standalone's own, so a resident turned standalone carries nothing of its home along."""
    args = {"name": name, "charter": charter_path.read_text(), "keep": str(entry.get("keep") or STANDALONE_KEEP),
            "pool": entry.get("pool") or "shared", "workspace": "", "retain": "all"}
    args.update({k: entry[k] for k in ("harness", "model", "credential") if entry.get(k)})
    return args


def body_args(name: str, charter_path: Path, entry: dict) -> dict:
    """What the hub is told about one entry. A stopped entry is put stopped; an entry that is not stopped never
    un-stops the runtime's row (a stop from either side holds until an explicit start: review pass 19, T7)."""
    args = resident_args(name, charter_path, entry) if entry.get("resident") is True else standalone_args(name, charter_path, entry)
    # the Agents tab names a harness by its catalog id (cli_adapters.json); the runtime knows it by its own name there
    from astryx.core import cli_adapters
    row = cli_adapters.load().get(args.get("harness") or "")
    if row and row.get("arun"):
        args["harness"] = row["arun"]
    if entry.get("stopped"):
        args["stop"] = True
    # threads: how many of its chats it works on at once, each its own conversation (arun 1.7); 1 = one for all of them
    args["threads"] = int(entry.get("threads") or 1)
    return args


def stopped(name: str, runtime: dict | None = None) -> bool:
    """Is this agent's body held down by the owner? An entry may say so for a tmux body too (it then has no runtime)."""
    if runtime is None:
        try:
            runtime = json.loads((paths.estate(__file__) / "runtime.json").read_text())
        except (OSError, ValueError):
            runtime = {}
    e = (runtime or {}).get(name)
    return isinstance(e, dict) and e.get("stopped") is True


def down(name: str, row: dict | None, runtime: dict | None = None) -> bool:
    """Held down: by the owner's runtime.json flag, or by the runtime's own stop (`row` is rt://agent/<name>)."""
    return stopped(name, runtime) or bool((row or {}).get("stopped_at"))


# arun's two credential kinds are the catalog's two wire formats; a key that speaks both is two credentials
KINDS = ("anthropic", "openai")


def key_credentials(estate: Path, env: dict) -> list[dict]:
    """The vault's API keys as arun credentials (the hub `credential` tool's arguments), so ONE vault serves every
    body: an arun agent's `credential` names a vault key exactly as a tmux agent's does. Each format a key speaks is a
    credential: the key's own name for its first (anthropic before openai), `<name>:openai` for the second. A login is
    not a credential (a harness runs on its vendor's login with none). The secret is read from .env and only ever
    handed to the hub, never returned to a screen or a log."""
    from astryx.core import catalog, vault
    cat, out = catalog.providers(), []
    for name, e in vault.load(estate).items():
        if e.get("kind") != "key" or e.get("provider") not in cat:
            continue
        secret = env.get(vault.PREFIX + vault.slug(name), "")
        p = cat[e["provider"]]
        spoken = catalog.spoken(p, e)
        kinds = [k for k in KINDS if k in spoken]
        for i, k in enumerate(kinds):
            url = catalog.endpoint(e["provider"], e, k).rstrip("/")
            if not secret or not url:
                continue
            # arun's gateway appends /v1/<path> to a provider's ROOT: an OpenAI-format endpoint names its /v1 itself,
            # and one under another path (z.ai's /api/paas/v4) is not one arun can reach
            if k == "openai":
                from urllib.parse import urlsplit
                tail = urlsplit(url).path
                if tail.endswith("/v1"):
                    url = url.removesuffix("/v1")
                elif tail not in ("", "/"):
                    continue
            # a key's daily cap is set on each of its credentials (arun caps per credential: a key spoken in two
            # formats can spend up to twice it in a day; said here, and on the vault's cap note)
            args = {"name": name if i == 0 else f"{name}:{k}", "kind": k, "secret": secret, "base_url": url}
            if e.get("cap_tokens_day"):
                args["daily_token_cap"] = int(e["cap_tokens_day"])
            out.append(args)
    return out


async def sync_keys(hub: "Hub", estate: Path, env: dict) -> list[str]:
    """arun's credentials of this client = the vault's keys, both ways: every key is put (a repeat replaces the secret,
    so a rotation reaches arun the next time this runs), and every credential of OURS the vault no longer yields is
    retired (a key deleted from the vault, or a format it stopped speaking, never stays spendable: review pass 23, X1).
    The vault is this client's only source of credentials; an operator's shared key is not ours and is left alone.
    Returns the credential names put. A key the hub refuses never stops the rest, but anything left undone (a refused
    put or retire, credentials or vault unreadable) raises HubError at the end, so a caller never records this pass as
    synced and tries again (review pass 26, R1)."""
    names, undone = [], []
    for args in key_credentials(estate, env):
        try:
            await hub.tool("credential", args)
            names.append(args["name"])
        except HubError:
            undone.append(args["name"])
    gone = await _gone(hub, estate)
    for name in gone or []:
        try:
            await hub.tool("credential", {"name": name, "retire": True})
        except HubError:
            undone.append(name)
    if undone or gone is None:
        raise HubError(f"keys not fully synced: {len(undone)} refused" + (", credentials unreadable" if gone is None else ""))
    return names


async def _gone(hub: "Hub", estate: Path) -> list[str] | None:
    """Our credentials whose vault key is GONE, or whose format its provider no longer speaks. Never one merely skipped
    this time (a secret missing from the env this process read). A provider the catalog dropped drops its keys, as a tmux
    agent's fall back to the login. None when the vault file
    or the hub's credentials can't be read: a bad read retires nothing, and is not a finished sync (pass 23, pass 26)."""
    from astryx.core import catalog, vault
    try:
        json.loads(vault.path(estate).read_text())
    except FileNotFoundError:
        pass                                      # no vault is an empty one: every key of ours has left it
    except (OSError, ValueError):
        return None
    entries, cat = vault.load(estate), catalog.providers()
    held = await hub.resource("rt://credentials")
    if not isinstance(held, list):
        return None
    out = []
    for c in held:
        if not c.get("mine"):
            continue
        base, _, fmt = c["name"].rpartition(":") if c["name"].rsplit(":", 1)[-1] in KINDS else (c["name"], "", "")
        e = entries.get(base)
        if e is None:
            out.append(c["name"])                 # the key left the vault
            continue
        p = cat.get(e.get("provider"))
        if p is not None and fmt and fmt not in catalog.spoken(p, e):
            out.append(c["name"])                 # the provider no longer speaks this format
    return out


def agents(runtime: dict | None = None) -> dict[str, dict]:
    """{name: entry} of every agent whose own runtime.json entry puts it on arun."""
    if runtime is None:
        try:
            runtime = json.loads((paths.estate(__file__) / "runtime.json").read_text())
        except (OSError, ValueError):
            return {}
    return {n: e for n, e in (runtime or {}).items()
            if n != "*" and NAME.match(n) and isinstance(e, dict) and e.get("runtime") == "arun"}


def awake(runtime: dict | None = None) -> set[str]:
    """The agents on arun that are up: every arun entry the owner hasn't stopped. arun gives a body only for a turn
    (and keeps a resident's warm a while after), so 'up' means a message reaches it, not that a process exists now.
    The presence counters (observatory, canvas) add these to the tmux sessions, which an arun agent never has."""
    if runtime is None:
        try:
            runtime = json.loads((paths.estate(__file__) / "runtime.json").read_text())
        except (OSError, ValueError):
            return set()
    return {n for n in agents(runtime) if not stopped(n, runtime)}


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

    async def resource(self, uri: str) -> dict | list | None:
        """resources/read -> the resource's JSON (None when the hub has no such resource)."""
        self.n += 1
        r = await self.http.post(self.url, headers={"Authorization": f"Bearer {self.token}"},
                                 json={"jsonrpc": "2.0", "id": self.n, "method": "resources/read", "params": {"uri": uri}})
        v = r.json() if r.status_code == 200 else {}
        if "error" in v or "result" not in v:
            return None
        text = (v["result"].get("contents") or [{}])[0].get("text", "")
        return json.loads(text) if text[:1] in ("{", "[") else None


def mark_ear(mcp_json: Path) -> None:
    """The home's astryx server becomes an arun ear holding the one-body lock (review R4): atomically rewritten."""
    d = json.loads(mcp_json.read_text())
    srv = d["mcpServers"]["astryx"]
    srv["env"] = {**(srv.get("env") or {}), "ASTRYX_EAR": "arun", "ASTRYX_ONE_BODY": "1"}
    tmp = mcp_json.with_name(mcp_json.name + ".arun")
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    tmp.chmod(mcp_json.stat().st_mode & 0o777)
    tmp.replace(mcp_json)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "on":
        sys.exit(0 if sys.argv[2] in agents() else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "resident":
        sys.exit(0 if agents().get(sys.argv[2], {}).get("resident") is True else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "stopped":
        sys.exit(0 if stopped(sys.argv[2]) else 1)
    if len(sys.argv) == 3 and sys.argv[1] == "ear":
        mark_ear(Path(sys.argv[2]))
        sys.exit(0)
    print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
    sys.exit(2)
