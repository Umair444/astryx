"""astryx · plugins · runtime: where an installed plugin's code lives and how it is started (docs/design/plugins.md §4).

    <plugins>/<id>/code/          its code: a git clone at a pinned commit, an unpacked package, or a sideloaded folder
    <plugins>/<id>/data/          its own storage (a container's only writable mount)
    <plugins>/<id>/run/plugin.sock   where a process plugin serves MCP;  <plugins>/<id>/data/plugin.sock for a container
    <plugins>/<id>/core/inbound.sock where core takes the plugin's inbound (a container: /astryx, read-only)

A hosted plugin (mcp.url) has none of these: nothing of its publisher's runs here.

Pure argv builders (clone_argv, build_argv, run_argv, process_env) say what to run; the few effects (fetch, build,
container_up/down) run them. Starting and keeping a process alive is systemd's job (or arun's on the cog), never a
loop here. A container: read-only, every capability dropped, no new privileges, memory/cpu/pids caps, one network
per org, its data folder its only writable mount, its token through an env file, never the command line. One org's
container never serves another org (#34's shared container is not taken: one container per linked org, metered)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from . import manifest as M, store

CONTAINER_MEMORY = "256m"
CONTAINER_CPUS = 0.5
PIDS = 256


def code_dir(pid: str, base: Path | None = None) -> Path:
    return (base or store.root()) / pid / "code"


def data_dir(pid: str, base: Path | None = None) -> Path:
    return (base or store.root()) / pid / "data"


def core_dir(pid: str, base: Path | None = None) -> Path:
    """Core's own folder for a plugin: where core serves its inbound socket. A container sees it read-only at /astryx
    (it can connect, never replace the socket), so a plugin can't break the host for every channel (abstractor-1 Y2)."""
    return (base or store.root()) / pid / "core"


def inbound_of(entry: dict, base: Path | None = None, container: bool = False) -> str:
    return "/astryx/inbound.sock" if container else str(core_dir(entry["id"], base) / "inbound.sock")


def sock_of(entry: dict, base: Path | None = None) -> Path | None:
    """Where a local plugin serves MCP; None for a hosted one."""
    rt = M.runtime(entry["manifest"])
    if rt == "hosted":
        return None
    b = base or store.root()
    return b / entry["id"] / ("data" if rt == "container" else "run") / "plugin.sock"


# ------------------------------------------------------------------------------------------------- pure argv builders
def clone_argv(git: str, commit: str, dst: Path) -> list[list[str]]:
    """Clone a plugin's repository and check out its pinned commit: never a branch, never a tag (they move)."""
    if not M.COMMIT.fullmatch(commit or "") or not M.HTTPS.fullmatch(git or ""):
        raise ValueError("a git source is an https URL and a 40-hex commit")
    return [["git", "clone", "--quiet", "--no-checkout", "--", git, str(dst)],
            ["git", "-C", str(dst), "checkout", "--quiet", "--detach", commit]]


def image_tag(entry: dict) -> str:
    """A container plugin's image: pulled by digest, or built here from its source at its commit."""
    m = M.normalize(entry["manifest"])
    c = m["mcp"]["container"]
    if c.get("digest"):
        head, _, last = c["image"].rpartition("/")
        return (head + "/" if head else "") + last.split(":")[0] + "@" + c["digest"]
    src = m.get("source") or {}
    return f"astryx-plugin-{m['id']}:{(src.get('commit') or 'local')[:12]}"


def build_argv(entry: dict, base: Path | None = None) -> list[str]:
    return ["docker", "build", "--quiet", "--tag", image_tag(entry), str(code_dir(entry["id"], base))]


def container_name(org: str, pid: str) -> str:
    return f"ax-{org}-{pid}"


def network_name(org: str) -> str:
    return f"ax-{org}-net"


def _walls(org: str, entry: dict, base: Path | None, uid: str, network: str) -> list[str]:
    """What every container of a plugin runs inside, whatever it was started for."""
    m = M.normalize(entry["manifest"])
    c, pid = m["mcp"]["container"], m["id"]
    return ["--label", f"astryx.org={org}", "--label", f"astryx.plugin={pid}", "--network", network,
            "--user", uid or f"{os.getuid()}:{os.getgid()}",
            "--read-only", "--tmpfs", "/tmp:rw,size=64m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", c.get("memory") or CONTAINER_MEMORY, "--cpus", str(c.get("cpus") or CONTAINER_CPUS),
            "--pids-limit", str(PIDS), "-v", f"{data_dir(pid, base)}:/data", "-v", f"{core_dir(pid, base)}:/astryx:ro"]


def run_argv(org: str, entry: dict, base: Path | None = None, uid: str = "", env_file: str = "ENV_FILE",
             review: bool = False) -> list[str]:
    """`docker run` for a container plugin, every wall in its flags. `review`: no network at all, so a plugin the owner
    hasn't accepted yet can only answer what tools it offers, never reach anything (it gets its network when he turns it
    on)."""
    return ["docker", "run", "-d", "--name", container_name(org, entry["id"]), "--restart", "unless-stopped",
            *_walls(org, entry, base, uid, "none" if review else network_name(org)), "--env-file", env_file, image_tag(entry)]


def login_name(org: str, pid: str) -> str:
    return container_name(org, pid) + "-login"


def login_argv(org: str, entry: dict, base: Path | None = None, uid: str = "") -> list[str]:
    """A `login: qr` plugin's sign-in: its image run once with the one argument `auth`, inside the same walls and with
    no token. It prints the code as text and exits 0 once the account is linked; the session stays in its /data."""
    return ["docker", "run", "--rm", "--name", login_name(org, entry["id"]),
            *_walls(org, entry, base, uid, network_name(org)), image_tag(entry), "auth"]


def env_of(entry: dict, base: Path | None = None, container: bool = False) -> dict:
    """A local plugin's whole environment, built from nothing: no DSN, no org .env, no key of the org's. Only its id,
    its token, its data folder and its socket."""
    b, pid = base or store.root(), entry["id"]
    if container:
        return {"ASTRYX_PLUGIN_ID": pid, "ASTRYX_PLUGIN_TOKEN": store.token_of(pid, b), "ASTRYX_PLUGIN_DATA": "/data",
                "ASTRYX_PLUGIN_SOCKET": "/data/plugin.sock", "ASTRYX_PLUGIN_INBOUND": inbound_of(entry, b, True)}
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(data_dir(pid, b)),
            "ASTRYX_PLUGIN_ID": pid, "ASTRYX_PLUGIN_TOKEN": store.token_of(pid, b),
            "ASTRYX_PLUGIN_DATA": str(data_dir(pid, b)), "ASTRYX_PLUGIN_SOCKET": str(sock_of(entry, b)),
            "ASTRYX_PLUGIN_INBOUND": inbound_of(entry, b)}


# ------------------------------------------------------------------------------------------------------------ effects
def command(argv: list[str]) -> list[str]:
    """argv as this host runs it (ASTRYX_DOCKER names another docker)."""
    return [os.environ.get("ASTRYX_DOCKER", "docker"), *argv[1:]] if argv[:1] == ["docker"] else argv


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(command(argv), capture_output=True, text=True, timeout=600, **kw)


def container_up(org: str, entry: dict, base: Path | None = None, review: bool = False) -> str:
    """Start (or replace) one org's container of a plugin (`review`: with no network, run_argv)."""
    import tempfile
    b = base or store.root()
    data_dir(entry["id"], b).mkdir(parents=True, exist_ok=True)
    core_dir(entry["id"], b).mkdir(parents=True, exist_ok=True)
    if _run(["docker", "network", "inspect", network_name(org)]).returncode != 0:
        _run(["docker", "network", "create", "--label", f"astryx.org={org}", network_name(org)], check=True)
    _run(["docker", "rm", "-f", container_name(org, entry["id"])])
    with tempfile.NamedTemporaryFile("w", prefix="axplug.", suffix=".list") as f:    # 0600 (mkstemp)
        f.write("".join(f"{k}={v}\n" for k, v in env_of(entry, b, container=True).items()))
        f.flush()
        return _run(run_argv(org, entry, b, env_file=f.name, review=review), check=True).stdout.strip()


def container_down(org: str, pid: str) -> None:
    _run(["docker", "rm", "-f", container_name(org, pid)])


def login_down(org: str, pid: str) -> None:
    """End a sign-in that is still running: killing the `docker run` that streams it leaves its container up."""
    _run(["docker", "rm", "-f", login_name(org, pid)])


def unpack(pid: str, src: Path, base: Path | None = None, limit: int = 64 * 1024 * 1024) -> Path:
    """Copy a plugin's files into its code folder (a sideload, or an unpacked package): regular files only, no link
    out of it, at most `limit` bytes. The old code is replaced whole."""
    dst = code_dir(pid, base)
    total, files = 0, []
    for p in sorted(Path(src).rglob("*")):
        if ".git" in p.relative_to(src).parts:
            continue
        if p.is_symlink():
            raise store.Invalid(f"{p.name}: a plugin carries no links")
        if p.is_file():
            total += p.stat().st_size
            if total > limit:
                raise store.Invalid("the plugin is larger than allowed")
            files.append(p)
    tmp = dst.with_name(".code.new")
    shutil.rmtree(tmp, ignore_errors=True)
    for p in files:
        out = tmp / p.relative_to(src)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(p, out)
    shutil.rmtree(dst, ignore_errors=True)
    tmp.rename(dst) if tmp.exists() else dst.mkdir(parents=True, exist_ok=True)
    return dst
