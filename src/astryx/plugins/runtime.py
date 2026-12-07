"""astryx · plugins · runtime: where a plugin runs, and how it is started.

Every plugin speaks the contract over unix sockets, whichever runtime it has, so neither side needs a network port:

  core -> plugin   the plugin serves on its socket:   process   <plugins>/<id>/run/plugin.sock
                                                      container <plugins>/<id>/data/plugin.sock  (/data/plugin.sock inside)
  plugin -> core   the host serves on <plugins>/.core/core.sock  (/run/astryx/core.sock inside a container)

  process    started by the host (bridges/plugin_host.py) in the plugin's code folder, with an environment built from
             nothing: no DSN, no org .env, no key of the org's reaches it, only its token, its data folder, its
             socket and core's. A memory cap (RLIMIT_AS), its own session, restarted with a backoff.
  container  started by the root tool on a cog (`astryx-org plugin up <key> <id>`), or by docker_argv() here on a
             single-org host whose user may run docker: the image pinned by digest, read-only, every capability
             dropped, no new privileges, memory/cpu/pids caps, one network per company, its data folder and core's
             socket folder its only mounts.
  shared     a container plugin whose manifest says runtime.shared: ONE container for every company on the machine
             (`ax-shared-<id>`), for a channel whose cost per company is small next to a container each. Each
             company is a TENANT FOLDER, <shared>/<id>/tenants/<key>/: `token` (it exists = the company has the
             plugin on), `plugin.sock` (the plugin serves that company's contract there), `core.sock` (the
             company's host serves /v1/inbound there), `purge` (a marker: forget this company). The folder is the
             company's user's and the plugin's group's, so no company reaches another's. The plugin keeps its
             data in <shared>/<id>/data, which is its alone. Shared plugins are catalog-verified only.

An entry's `endpoint` (an http:// or unix: URL) overrides the socket (oracles, or a plugin run by hand)."""
from __future__ import annotations

import os
import resource
import shutil
import subprocess
from pathlib import Path

from . import manifest as M, store

PROCESS_MEMORY = "512m"
CONTAINER_MEMORY = "256m"
CONTAINER_CPUS = 0.5
PIDS = 256
SHARED_ROOT = "/var/lib/astryx/plugins-shared"     # devtools/cog/astryx-org's SHARED
SHARED_USER = "64741:64741"                        # a shared plugin's own user in a cog: no company's, no login


def core_dir(base: Path | None = None) -> Path:
    return (base or store.root()) / ".core"


def core_sock(base: Path | None = None) -> Path:
    return core_dir(base) / "core.sock"


def code_dir(pid: str, base: Path | None = None) -> Path:
    return (base or store.root()) / pid / "code"


def data_dir(pid: str, base: Path | None = None) -> Path:
    return (base or store.root()) / pid / "data"


def is_shared(entry: dict) -> bool:
    rt = entry["manifest"].get("runtime") or {}
    return rt.get("type") == "container" and rt.get("shared") is True


def shared_root(base: Path | None = None) -> Path:
    """Where SHARED plugins live: one place for the machine in a cog, else under the estate's plugins."""
    if os.environ.get("ASTRYX_PLUGINS_SHARED"):
        return Path(os.environ["ASTRYX_PLUGINS_SHARED"])
    if base is None:
        from astryx import orgs
        if orgs.cog() is not None:
            return Path(SHARED_ROOT)
    return (base or store.root()) / ".shared"


def tenant_key() -> str:
    from astryx import orgs
    return orgs.name() or "org"


def tenant_dir(pid: str, base: Path | None = None, key: str = "") -> Path:
    """This company's folder in a shared plugin: its token, the plugin's socket for it, and core's."""
    return shared_root(base) / pid / "tenants" / (key or tenant_key())


def shared_core_sock(entry: dict, base: Path | None = None) -> Path:
    return tenant_dir(entry["id"], base) / "core.sock"


def sock_of(entry: dict, base: Path | None = None) -> Path:
    if is_shared(entry):
        return tenant_dir(entry["id"], base) / "plugin.sock"
    b = base or store.root()
    kind = (entry["manifest"].get("runtime") or {}).get("type")
    return b / entry["id"] / ("data" if kind == "container" else "run") / "plugin.sock"


def endpoint_of(entry: dict, base: Path | None = None) -> str:
    """Where core reaches the plugin: the entry's own endpoint, else its runtime's socket."""
    return entry.get("endpoint") or f"unix:{sock_of(entry, base)}"


def inbound_of(entry: dict, base: Path | None = None) -> str:
    """Where the plugin reaches core, as the plugin sees it."""
    if (entry["manifest"].get("runtime") or {}).get("type") == "container":
        return "unix:/run/astryx/core.sock"
    return f"unix:{core_sock(base)}"


def _bytes(mem: str) -> int:
    return int(mem[:-1]) * (1024 ** 2 if mem.endswith("m") else 1024 ** 3)


def process_env(entry: dict, base: Path | None = None) -> dict:
    """The process plugin's whole environment: built from nothing, so nothing of the org's leaks into it."""
    b = base or store.root()
    pid = entry["id"]
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(data_dir(pid, b)),
            "ASTRYX_PLUGIN_ID": pid, "ASTRYX_PLUGIN_TOKEN": store.token_of(pid, b),
            "ASTRYX_PLUGIN_DATA": str(data_dir(pid, b)), "ASTRYX_PLUGIN_SOCKET": str(sock_of(entry, b)),
            "ASTRYX_INBOUND": inbound_of(entry, b)}


def start_process(entry: dict, base: Path | None = None, log=None) -> subprocess.Popen:
    """Start a process plugin in its code folder (the host supervises it)."""
    b = base or store.root()
    rt = entry["manifest"]["runtime"]
    code = code_dir(entry["id"], b)
    if not code.is_dir():
        raise FileNotFoundError(f"{entry['id']}: no code folder ({code})")
    sock = sock_of(entry, b)
    sock.parent.mkdir(parents=True, exist_ok=True)
    data_dir(entry["id"], b).mkdir(parents=True, exist_ok=True)
    sock.unlink(missing_ok=True)
    cap = _bytes(rt.get("memory") or PROCESS_MEMORY)

    def limits():                                  # runs in the child, before exec
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    argv = list(rt["command"])
    if argv[0] in ("python3", "python"):            # the engine's interpreter: a plugin's deps come with it
        import sys
        argv[0] = sys.executable
    return subprocess.Popen(argv, cwd=code, env=process_env(entry, b), stdin=subprocess.DEVNULL,
                            stdout=log or subprocess.DEVNULL, stderr=subprocess.STDOUT if log else subprocess.DEVNULL,
                            preexec_fn=limits, start_new_session=True, close_fds=True)


# ---------------------------------------------------------------------- containers
def container_name(key: str, pid: str) -> str:
    return f"ax-{key}-{pid}"


def network_name(key: str) -> str:
    return f"ax-{key}-net"


def docker_argv(key: str, entry: dict, base: Path | None = None, uid: str = "",
                env_file: str = "ENV_FILE") -> list[str]:
    """`docker run` for a container plugin (the root tool builds the same; tests/test_plugins.py compares them).
    The token goes in through --env-file (a 0600 file of docker_env()), never on the command line."""
    m = entry["manifest"]
    errs = M.validate(m)
    if errs or m["runtime"]["type"] != "container":
        raise store.Invalid("; ".join(errs) or "not a container plugin")
    b = base or store.root()
    rt, pid = m["runtime"], m["id"]
    return ["docker", "run", "-d", "--name", container_name(key, pid),
            "--label", f"astryx.org={key}", "--label", f"astryx.plugin={pid}",
            "--restart", "unless-stopped", "--network", network_name(key),
            "--user", uid or f"{os.getuid()}:{os.getgid()}",
            "--read-only", "--tmpfs", "/tmp:rw,size=64m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", rt.get("memory") or CONTAINER_MEMORY, "--cpus", str(rt.get("cpus") or CONTAINER_CPUS),
            "--pids-limit", str(PIDS),
            "-v", f"{data_dir(pid, b)}:/data", "-v", f"{core_dir(b)}:/run/astryx",
            "--env-file", env_file, f"{image_name(rt['image'])}@{rt['digest']}"]


def image_name(image: str) -> str:
    """The image without its tag (a registry's :port stays): it runs by digest only."""
    head, _, last = image.rpartition("/")
    return (head + "/" if head else "") + last.split(":")[0]


def docker_env(entry: dict, base: Path | None = None) -> str:
    b = base or store.root()
    return "".join(f"{k}={v}\n" for k, v in {
        "ASTRYX_PLUGIN_ID": entry["id"], "ASTRYX_PLUGIN_TOKEN": store.token_of(entry["id"], b),
        "ASTRYX_PLUGIN_DATA": "/data", "ASTRYX_PLUGIN_SOCKET": "/data/plugin.sock",
        "ASTRYX_INBOUND": "unix:/run/astryx/core.sock"}.items())


def _docker(*argv, check=True) -> subprocess.CompletedProcess:
    return subprocess.run([os.environ.get("ASTRYX_DOCKER", "docker"), *argv], capture_output=True, text=True,
                          timeout=300, check=check)


def shared_name(pid: str) -> str:
    return f"ax-shared-{pid}"


def shared_argv(entry: dict, base: Path | None = None, uid: str = "") -> list[str]:
    """`docker run` for a SHARED plugin's one container (the root tool builds the same). No secret is in it: each
    company's token is a file in its tenant folder."""
    m = entry["manifest"]
    errs = M.validate(m)
    if errs or not is_shared(entry):
        raise store.Invalid("; ".join(errs) or "not a shared plugin")
    rt, pid = m["runtime"], m["id"]
    root = shared_root(base) / pid
    return ["docker", "run", "-d", "--name", shared_name(pid),
            "--label", "astryx.shared=1", "--label", f"astryx.plugin={pid}", "--label", f"astryx.version={m['version']}",
            "--restart", "unless-stopped", "--network", "ax-shared-net",
            "--user", uid or f"{os.getuid()}:{os.getgid()}",
            "--read-only", "--tmpfs", "/tmp:rw,size=64m", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", rt.get("memory") or CONTAINER_MEMORY, "--cpus", str(rt.get("cpus") or CONTAINER_CPUS),
            "--pids-limit", str(PIDS),
            "-v", f"{root / 'data'}:/data", "-v", f"{root / 'tenants'}:/tenants",
            "-e", f"ASTRYX_PLUGIN_ID={pid}", "-e", "ASTRYX_PLUGIN_DATA=/data", "-e", "ASTRYX_TENANTS=/tenants",
            f"{image_name(rt['image'])}@{rt['digest']}"]


def _newer(a: str, b: str) -> bool:
    from . import catalog
    return catalog.newer(a, b)


def shared_up(key: str, entry: dict, base: Path | None = None) -> None:
    """Single-org host: this company joins the shared container (its tenant folder and token), which is started if
    it isn't running and replaced only by a NEWER version (a company still on the old manifest never takes
    everyone back to it)."""
    pid = entry["id"]
    root = shared_root(base) / pid
    td = tenant_dir(pid, base, key)
    (root / "data").mkdir(parents=True, exist_ok=True)
    td.mkdir(parents=True, exist_ok=True)
    (td / "purge").unlink(missing_ok=True)
    tok = td / "token"
    tok.touch(mode=0o600)
    tok.write_text(store.token_of(pid, base or store.root()))
    got = _docker("inspect", "-f", '{{if .State.Running}}{{index .Config.Labels "astryx.version"}}{{end}}',
                  shared_name(pid), check=False)
    have = got.stdout.strip() if got.returncode == 0 else ""
    if have and not _newer(str(entry["manifest"]["version"]), have):
        return
    if _docker("network", "inspect", "ax-shared-net", check=False).returncode != 0:
        _docker("network", "create", "--label", "astryx.shared=1", "ax-shared-net")
    _docker("rm", "-f", shared_name(pid), check=False)
    _docker(*shared_argv(entry, base)[1:])


def shared_down(key: str, pid: str, base: Path | None = None, purge: bool = False) -> None:
    """This company leaves the shared container (its token goes; with `purge` the plugin forgets its session too).
    The container stops when no company is left on it."""
    root = shared_root(base) / pid
    td = root / "tenants" / key
    if not td.is_dir():
        return
    (td / "token").unlink(missing_ok=True)
    if purge:
        (td / "purge").touch()
    if not any(root.glob("tenants/*/token")) and not purge:
        _docker("rm", "-f", shared_name(pid), check=False)


def container_up(key: str, entry: dict, base: Path | None = None) -> str:
    """Single-org host: start (or replace) the container. A cog uses the root tool (cog_life.plugin_up)."""
    if is_shared(entry):
        shared_up(key, entry, base)
        return shared_name(entry["id"])
    b = base or store.root()
    data_dir(entry["id"], b).mkdir(parents=True, exist_ok=True)
    core_dir(b).mkdir(parents=True, exist_ok=True)
    if _docker("network", "inspect", network_name(key), check=False).returncode != 0:
        _docker("network", "create", "--label", f"astryx.org={key}", network_name(key))
    _docker("rm", "-f", container_name(key, entry["id"]), check=False)
    import tempfile
    with tempfile.NamedTemporaryFile("w", prefix="axplug.", suffix=".list") as f:    # 0600 (mkstemp)
        f.write(docker_env(entry, b))
        f.flush()
        return _docker(*docker_argv(key, entry, b, env_file=f.name)[1:]).stdout.strip()


def container_down(key: str, pid: str, base: Path | None = None, purge: bool = False) -> None:
    _docker("rm", "-f", container_name(key, pid), check=False)
    shared_down(key, pid, base, purge)             # nothing, unless it was a shared plugin's tenant


def unpack(pid: str, src: Path, base: Path | None = None, limit: int = 64 * 1024 * 1024) -> Path:
    """Copy a plugin's files into its code folder (a sideload or an unpacked package): regular files only, no link
    out of it, at most `limit` bytes. The old code is replaced whole."""
    b = base or store.root()
    dst = code_dir(pid, b)
    total = 0
    files = []
    for p in sorted(Path(src).rglob("*")):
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
        shutil.copy(p, out)                        # the mode too: a plugin's own executable stays one
    shutil.rmtree(dst, ignore_errors=True)
    tmp.rename(dst) if tmp.exists() else dst.mkdir(parents=True, exist_ok=True)
    return dst
