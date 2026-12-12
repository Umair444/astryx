"""astryx · plugins · install: fetch a plugin, let decide.plan judge it, put it in the store, build and start it.

    install({"git": url, "commit": sha} | {"path": folder}, origin)  -> decide.plan's answer, plus "installed"

Nothing here decides: `plan` refuses (an invalid manifest, a name or prefix another holds, a process from outside, a
sideload the org forbids). An installed plugin is OFF and NOT ACCEPTED: it runs a tool only after the owner reviews the
exact tools its server lists and turns it on (observatory/api/plugins.py). A container plugin is built and started in
REVIEW mode (no network at all: it can only answer what tools it offers); turning it on restarts it on the org's
network. Building from source runs the publisher's Dockerfile steps inside docker's build sandbox, before anyone has
accepted anything: that is what building someone's code is, and why a catalog may ship a digest-pinned image instead.
A process plugin (only the repo's or the org's own) is never built and is started by systemd.

CLI: python -m astryx.plugins.install git <https url> <40-hex commit> | path <folder> [--origin org|sideload]"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import catalog, decide as D, manifest as M, runtime, store


def installed_rows(base: Path | None = None) -> list[dict]:
    """plan's `installed`: every installed plugin and every built-in channel (core rows), with their prefixes."""
    from astryx.core import channels
    rows = [{"id": c.name, "person": c.person, "thread": c.thread, "core": True} for c in channels.BUILTIN]
    for e in store.read(base):
        m = M.normalize(e["manifest"])
        ch = m.get("channel") or {}
        rows.append({"id": e["id"], "version": e.get("version"), "person": ch.get("person"), "thread": ch.get("thread")})
    return rows


def origin_for(spec: dict, asked: str, estate: Path, remotes: set[str], committed: bool = True) -> str:
    """The origin is a fact about the SOURCE, never the request's word (abstractor-1 O1): "org" (trusted: it may run as
    a process, its publisher's classes pre-filled) only for a folder inside the org's estate that git has COMMITTED and
    clean (`committed`: inside alone would include an agent's home, where a stranger's repo can be cloned), or a git URL
    that is the org's own `origin` remote; anything else is "sideload", whatever was asked. Pure."""
    if asked != "org":
        return "sideload" if asked not in D.ORIGINS or asked in ("repo", "catalog") else asked
    if "path" in spec:
        p = Path(spec["path"]).resolve()
        inside = p == estate.resolve() or estate.resolve() in p.parents
        return "org" if inside and committed else "sideload"
    if "git" in spec:
        norm = lambda u: u.strip().removesuffix(".git").rstrip("/").lower()  # noqa: E731
        return "org" if norm(spec["git"]) in {norm(r) for r in remotes} else "sideload"
    return "sideload"


def own_remotes(repo: Path) -> set[str]:
    """The org's own repository: its checkout's `origin` (https only). Never every remote: a contributor's fork added
    later must not read as the org's own."""
    url = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    return {url} if url.startswith("https://") else set()


def committed(folder: Path) -> bool:
    """Is every file in `folder` tracked by git and unchanged (the org wrote it and committed it)?"""
    f = str(Path(folder).resolve())
    tracked = subprocess.run(["git", "-C", f, "ls-files", "--error-unmatch", "."], capture_output=True, text=True)
    dirty = subprocess.run(["git", "-C", f, "status", "--porcelain", "--untracked-files=all", "--", "."],
                           capture_output=True, text=True)
    return tracked.returncode == 0 and dirty.returncode == 0 and not dirty.stdout.strip()


def fetch(spec: dict, dst: Path) -> Path:
    """The plugin's files into `dst`: a git repository at its pinned commit (never a branch), or a local folder."""
    if "git" in spec:
        for argv in runtime.clone_argv(spec["git"], spec["commit"], dst):
            subprocess.run(argv, check=True, capture_output=True, text=True, timeout=600)
        got = subprocess.run(["git", "-C", str(dst), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        if got != spec["commit"]:
            raise store.Invalid(f"the clone is at {got[:12]}, not the pinned {spec['commit'][:12]}")
        return dst
    if "path" in spec:
        src = Path(spec["path"]).resolve()
        if not (src / "astryx-plugin.json").is_file():
            raise store.Invalid(f"{src}: no astryx-plugin.json")
        shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return dst
    raise store.Invalid("a plugin comes from git (+ commit) or a folder")


def install(spec: dict, origin: str, *, base: Path | None = None, org: str = "", start: bool = True,
            build: bool = True, estate: Path | None = None) -> dict:
    from astryx import paths
    estate = estate or paths.estate(__file__)
    origin = origin_for(spec, origin, estate, own_remotes(estate),
                        committed=committed(Path(spec["path"])) if "path" in spec and origin == "org" else False)
    tmp = Path(tempfile.mkdtemp(prefix="axplugin."))
    try:
        src = fetch(spec, tmp / "src")
        m = json.loads((src / "astryx-plugin.json").read_text())
        if "git" in spec:                          # the pin is where it was fetched from, not what it says of itself
            m["source"] = {"git": spec["git"], "commit": spec["commit"]}
        p = D.plan(m, catalog.policy(), installed_rows(base), origin)
        if not p["ok"]:
            return p
        entry = store.install(m, base=base, extra={"origin": origin})
        runtime.unpack(m["id"], src, base)         # regular files only, no link out, bounded (runtime.unpack)
        if build and p["runtime"] == "container" and p["build"]:
            subprocess.run(runtime.build_argv(entry, base), check=True, capture_output=True, text=True, timeout=1800)
        note = ""
        if start and p["runtime"] == "container":
            runtime.container_up(org or _org(), entry, base, review=True)
        elif p["runtime"] == "process":
            note = "a process plugin is started by its systemd unit"
        return {**p, "installed": entry["id"], "note": note}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _org() -> str:
    from astryx import config
    return config.get("ASTRYX_ORG", "") or "org"


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="astryx.plugins.install")
    ap.add_argument("kind", choices=["git", "path"])
    ap.add_argument("where")
    ap.add_argument("commit", nargs="?")
    ap.add_argument("--origin", default="sideload", choices=D.ORIGINS)
    a = ap.parse_args()
    spec = {"git": a.where, "commit": a.commit or ""} if a.kind == "git" else {"path": a.where}
    try:
        out = install(spec, a.origin)
    except (store.Invalid, ValueError, subprocess.CalledProcessError) as e:
        print(f"not installed: {e}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(out, indent=1))
    sys.exit(0 if out.get("ok") else 2)
