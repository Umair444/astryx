"""astryx · plugins · market: install, update, enable and remove a company's plugins, from the catalog or a sideload.

Every path ends in the store (astryx.plugins.store), which the plugin host watches: an install or an enable rewrites
installed.json, and the host restarts with the new channel table and starts a process plugin itself. A CONTAINER
plugin is started by whoever may run docker here (a Runner):

  in a cog      the root tool, `sudo -n astryx-org plugin up|down|host <key> <id>`, which reads the manifest from the
                company's own installed.json and judges it again (devtools/cog/astryx-org plugin_container)
  one-org host  astryx.plugins.runtime.container_up / container_down, as this user

What may be installed is catalog.judge's: the site's allow list, verified or not, the resource caps. The same judge
runs on an update and on an enable (a policy tightened after an install stops what it no longer allows from starting).
Functions here are synchronous (they fetch, unpack and call the root tool); the API runs them in a thread.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from . import catalog as C, manifest as M, runtime, store

ROOT_TOOL = "/usr/local/sbin/astryx-org"


class Runner:
    """Starts and stops container plugins, and makes sure the company's plugin host runs."""

    def host(self) -> None: ...

    def up(self, entry: dict) -> None: ...

    def down(self, pid: str) -> None: ...


class CogRunner(Runner):
    def __init__(self, key: str):
        self.key = key

    def _tool(self, *args: str) -> None:
        r = subprocess.run(["sudo", "-n", ROOT_TOOL, "plugin", *args], capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise C.Refused((r.stderr or r.stdout or "the root tool refused").strip().splitlines()[-1][:300])

    def host(self) -> None:
        self._tool("host", self.key)

    def up(self, entry: dict) -> None:
        self._tool("up", self.key, entry["id"])

    def down(self, pid: str) -> None:
        self._tool("down", self.key, pid)


class LocalRunner(Runner):
    def __init__(self, key: str, base: Path | None = None):
        self.key, self.base = key, base

    def up(self, entry: dict) -> None:
        try:
            runtime.container_up(self.key, entry, self.base)
        except (subprocess.CalledProcessError, OSError) as e:
            raise C.Refused(f"docker refused: {(getattr(e, 'stderr', '') or str(e)).strip()[:300]}")

    def down(self, pid: str) -> None:
        runtime.container_down(self.key, pid)


def runner() -> Runner:
    from astryx import orgs
    key = orgs.name()
    if orgs.cog() is not None and key:
        return CogRunner(key)
    return LocalRunner(key or "org")


def _is_container(entry: dict) -> bool:
    return (entry["manifest"].get("runtime") or {}).get("type") == "container"


def _verified(entry: dict) -> bool:
    return entry.get("verified") is True


def _put_code(pid: str, pkg: dict | None, base: Path | None) -> None:
    """A process plugin's code into its code folder (fetched, checked against its sha256, unpacked)."""
    if pkg is None:
        return
    data = C.package(pkg)
    with tempfile.TemporaryDirectory(prefix="axplug.") as td:
        top = C.extract(data, Path(td))
        runtime.unpack(pid, top, base)


def _record(m: dict, *, source: str, verified: bool, base: Path | None) -> dict:
    """The store's install, then what only the market knows: where it came from, and whether it was verified."""
    store.install(m, source=source, base=base)
    return store._update(m["id"], base, lambda e: e.update(verified=verified, source=source))


def install(pid: str, version: str = "", *, pol: C.Policy | None = None, plugins: list | None = None,
            base: Path | None = None, run: Runner | None = None) -> dict:
    """Install `pid` from the catalog (its latest, or `version`). It arrives disabled: its settings come first, then
    the owner enables it. An install of what is there already is an update to that version."""
    pol = pol or C.policy()
    plugins = plugins if plugins is not None else C.fetch(pol)
    p, v = C.find(plugins, pid, version)
    why = C.judge(v["manifest"], p["verified"], pol)
    if why:
        raise C.Refused(f"{pid}: {why}")
    run = run or runner()
    first = not store.read(base)
    if first:
        run.host()                     # a company's first plugin: its astryx-channels unit (made once, in a cog)
    old = store.get(pid, base)
    _put_code(pid, v["package"], base)
    entry = _record(v["manifest"], source="catalog", verified=p["verified"], base=base)
    if old and old.get("enabled") and _is_container(entry):
        run.up(entry)                  # an update of a running container: the new image
    return entry


def sideload(m: dict, *, pol: C.Policy | None = None, base: Path | None = None, run: Runner | None = None) -> dict:
    """Install a manifest the owner brings (not from the catalog): unverified, so only where the site allows
    unverified plugins, and never a process plugin (no code arrives with it)."""
    pol = pol or C.policy()
    if not isinstance(m, dict):
        raise C.Refused("send the plugin's astryx-plugin.json")
    why = C.judge(m, False, pol)
    if why:
        raise C.Refused(f"{m.get('id', 'the plugin')}: {why}")
    old = store.get(m["id"], base)
    if old and old.get("source") == "catalog":
        raise C.Refused(f"{m['id']}: installed from the catalog; uninstall it first")
    run = run or runner()
    if not store.read(base):
        run.host()
    entry = _record(m, source="sideload", verified=False, base=base)
    if old and old.get("enabled") and _is_container(entry):
        run.up(entry)
    return entry


def updates(plugins: list[dict], base: Path | None = None) -> dict[str, str]:
    """{id: the catalog's newer version} for each installed plugin it has one for."""
    out = {}
    for e in store.read(base):
        p = next((p for p in plugins if p["id"] == e["id"]), None)
        if p and e.get("source") == "catalog" and C.newer(p["latest"], str(e.get("version", ""))):
            out[e["id"]] = p["latest"]
    return out


def update(pid: str, **kw) -> dict:
    e = store.get(pid, kw.get("base"))
    if e is None:
        raise C.Refused(f"{pid}: not installed")
    if e.get("source") != "catalog":
        raise C.Refused(f"{pid}: a sideload is updated by sideloading its new manifest")
    return install(pid, **kw)


def enable(pid: str, on: bool, *, pol: C.Policy | None = None, base: Path | None = None,
           run: Runner | None = None) -> dict:
    """Turn a plugin on (judged again against today's policy, and only once its required settings are set) or off.
    A container is started or stopped here; a process plugin by the host, which sees installed.json change."""
    e = store.get(pid, base)
    if e is None:
        raise C.Refused(f"{pid}: not installed")
    run = run or runner()
    if on:
        why = C.judge(e["manifest"], _verified(e), pol or C.policy())
        if why:
            raise C.Refused(f"{pid}: {why}")
        miss = store.missing(e, base)
        if miss:
            raise C.Refused(f"{pid}: set {', '.join(miss)} first")
        if (e["manifest"].get("runtime") or {}).get("type") == "process" and not runtime.code_dir(pid, base).is_dir():
            raise C.Refused(f"{pid}: its code is missing; install it again")
        e = store.set_enabled(pid, True, base)
        if _is_container(e):
            try:
                run.up(e)
            except C.Refused:
                store.set_enabled(pid, False, base)
                raise
        return e
    e = store.set_enabled(pid, False, base)
    if _is_container(e):
        run.down(pid)
    return e


def uninstall(pid: str, *, purge: bool = False, base: Path | None = None, run: Runner | None = None) -> bool:
    """Stop it, forget it (its token and secrets go; the home channel falls back to the web chat), and with `purge`
    its data and code too. Its old threads stay readable: the channel's name stays reserved by its wire rows."""
    e = store.get(pid, base)
    if e is None:
        return False
    if e.get("enabled") and _is_container(e):
        (run or runner()).down(pid)
    store.uninstall(pid, base)
    if purge:
        store.purge(pid, base)
    else:
        shutil.rmtree(runtime.code_dir(pid, base), ignore_errors=True)   # code is the catalog's to give again
    return True


def view(base: Path | None = None) -> dict:
    """The installed plugins as the API shows them (no secret in it), and the home channel."""
    return {"plugins": [store.public(e, base) for e in store.read(base)], "home": store.home(base)}


def catalog_view(pol: C.Policy, plugins: list[dict], base: Path | None = None) -> list[dict]:
    """The catalog as an owner browses it: each plugin's latest version, whether it is installed (and which
    version), whether an update waits, and why it can't be installed here when it can't."""
    have = {e["id"]: e for e in store.read(base)}
    out = []
    for p in plugins:
        m = p["versions"][0]["manifest"]
        e = have.get(p["id"])
        out.append({"id": p["id"], "name": p["name"], "publisher": p["publisher"], "description": p["description"],
                    "kind": p["kind"], "runtime": p["runtime"], "verified": p["verified"],
                    "recommended": p["recommended"], "latest": p["latest"], "icon": m.get("icon") or "",
                    "readme": m.get("readme") or "", "settings": m.get("settings") or [], "setup": m.get("setup", "none"),
                    "permissions": m.get("permissions") or {}, "channel": (m.get("channel") or {}).get("title", ""),
                    "installed": e.get("version") if e else None,
                    "update": bool(e and e.get("source") == "catalog" and C.newer(p["latest"], str(e.get("version")))),
                    "blocked": C.judge(m, p["verified"], pol)})
    return out


def valid_id(pid: str) -> bool:
    return isinstance(pid, str) and M.ID.fullmatch(pid) is not None


__all__ = ["install", "sideload", "update", "updates", "enable", "uninstall", "view", "catalog_view", "runner",
           "Runner", "CogRunner", "LocalRunner", "valid_id"]
