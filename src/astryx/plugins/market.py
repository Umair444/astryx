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

import contextlib
import fcntl
import hashlib
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import catalog as C, manifest as M, runtime, store

ROOT_TOOL = "/usr/local/sbin/astryx-org"


class Runner:
    """Starts and stops container plugins, and makes sure the company's plugin host runs."""

    def host(self) -> None: ...

    def up(self, entry: dict) -> None: ...

    def down(self, pid: str, purge: bool = False) -> None: ...


class CogRunner(Runner):
    def __init__(self, key: str):
        self.key = key

    def _tool(self, *args: str) -> None:
        try:
            r = subprocess.run(["sudo", "-n", ROOT_TOOL, "plugin", *args], capture_output=True, text=True, timeout=600)
        except (subprocess.SubprocessError, OSError) as e:
            raise C.Refused(f"the root tool did not answer ({type(e).__name__})")
        if r.returncode != 0:
            raise C.Refused((r.stderr or r.stdout or "the root tool refused").strip().splitlines()[-1][:300])

    def host(self) -> None:
        self._tool("host", self.key)

    def up(self, entry: dict) -> None:
        self._tool("up", self.key, entry["id"])

    def down(self, pid: str, purge: bool = False) -> None:
        self._tool("down", self.key, pid)
        if purge:
            self._tool("purge", self.key, pid)


class LocalRunner(Runner):
    def __init__(self, key: str, base: Path | None = None):
        self.key, self.base = key, base

    def up(self, entry: dict) -> None:
        try:
            runtime.container_up(self.key, entry, self.base)
        except (subprocess.SubprocessError, OSError) as e:
            raise C.Refused(f"docker refused: {(getattr(e, 'stderr', '') or str(e)).strip()[:300]}")

    def down(self, pid: str, purge: bool = False) -> None:
        try:
            runtime.container_down(self.key, pid, self.base, purge)
        except (subprocess.SubprocessError, OSError) as e:
            raise C.Refused(f"docker did not answer ({type(e).__name__})")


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


@contextlib.contextmanager
def _locked(base: Path | None):
    """One change to a company's plugins at a time (the API runs each in its own thread, and there may be several
    observatory processes): without it a sideload and a catalog install of one id could interleave, and the
    sideloaded manifest end up recorded as the catalog's verified one."""
    b = base or store.root()
    b.mkdir(parents=True, exist_ok=True)
    with open(b / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _record(m: dict, *, source: str, verified: bool, base: Path | None) -> dict:
    """The store's install with what only the market knows (where it came from, whether it was verified), in the
    store's ONE write: no reader ever sees the new manifest under the old entry's verified flag."""
    return store.install(m, source=source, base=base, extra={"verified": verified, "source": source})


def _swap(old: dict | None, entry: dict, run: Runner, base: Path | None) -> None:
    """After an update of a RUNNING container plugin: start the new one; if it won't start, put the old entry back and
    start that again, so a bad image never leaves the channel down with the new version recorded."""
    if not (old and old.get("enabled") and _is_container(entry)):
        return
    try:
        run.up(entry)
    except C.Refused as e:
        store.put(old, base)
        if _is_container(old):
            with contextlib.suppress(C.Refused):
                run.up(old)
        raise C.Refused(f"{entry['id']}: the new version would not start, so the old one is back ({e})")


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
    with _locked(base):
        if not store.read(base):
            run.host()                 # a company's first plugin: its astryx-channels unit (made once, in a cog)
        old = store.get(pid, base)
        if old and old.get("source") == "sideload":
            raise C.Refused(f"{pid}: a sideload holds that name; uninstall it first")
        _put_code(pid, v["package"], base)
        entry = _record(v["manifest"], source="catalog", verified=p["verified"], base=base)
        _swap(old, entry, run, base)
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
    if (m.get("runtime") or {}).get("shared") is True:
        raise C.Refused(f"{m['id']}: a shared plugin comes from the catalog only")
    run = run or runner()
    with _locked(base):
        old = store.get(m["id"], base)
        if old and old.get("source") == "catalog":
            raise C.Refused(f"{m['id']}: installed from the catalog; uninstall it first")
        if not store.read(base):
            run.host()
        entry = _record(m, source="sideload", verified=False, base=base)
        _swap(old, entry, run, base)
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


def enable(pid: str, on: bool, *, accepted: bool = False, pol: C.Policy | None = None, base: Path | None = None,
           run: Runner | None = None) -> dict:
    """Turn a plugin on (judged again against today's policy, only once its required settings are set, and, when its
    manifest carries a notice, only once the owner has accepted that notice) or off. A container is started or
    stopped here; a process plugin by the host, which sees installed.json change."""
    run = run or runner()
    with _locked(base):
        return _enable(pid, on, pol, base, run, accepted)


def _notice_sha(m: dict) -> str:
    return hashlib.sha256((m.get("notice") or "").strip().encode()).hexdigest()[:16]


def _enable(pid: str, on: bool, pol: C.Policy | None, base: Path | None, run: Runner, accepted: bool = False) -> dict:
    e = store.get(pid, base)
    if e is None:
        raise C.Refused(f"{pid}: not installed")
    if on:
        why = C.judge(e["manifest"], _verified(e), pol or C.policy())
        if why:
            raise C.Refused(f"{pid}: {why}")
        # the publisher's notice (a risk its platform carries) is accepted once per wording: the acceptance is kept,
        # with when and which text, and a new wording asks again
        if (e["manifest"].get("notice") or "").strip() and (e.get("accepted") or {}).get("notice") != _notice_sha(e["manifest"]):
            if not accepted:
                raise C.Refused(f"{pid}: accept its notice first")
            e = store.set_accepted(pid, {"notice": _notice_sha(e["manifest"]),
                                         "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, base)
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
    with _locked(base):
        e = store.get(pid, base)
        if e is None:
            return False
        if _is_container(e) and (e.get("enabled") or (purge and runtime.is_shared(e))):
            r = run or runner()
            r.down(pid, purge=True) if purge and runtime.is_shared(e) else r.down(pid)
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
                    "notice": m.get("notice") or "", "auto_update": m.get("auto_update") is True, "shared": (m.get("runtime") or {}).get("shared") is True,
                    "permissions": m.get("permissions") or {}, "channel": (m.get("channel") or {}).get("title", ""),
                    "installed": e.get("version") if e else None,
                    "update": bool(e and e.get("source") == "catalog" and C.newer(p["latest"], str(e.get("version")))),
                    "blocked": C.judge(m, p["verified"], pol)})
    return out


def valid_id(pid: str) -> bool:
    return isinstance(pid, str) and M.ID.fullmatch(pid) is not None


__all__ = ["install", "sideload", "update", "updates", "enable", "uninstall", "view", "catalog_view", "runner",
           "Runner", "CogRunner", "LocalRunner", "valid_id"]
