"""astryx · plugins · store: a company's installed plugins, on disk in its estate.

  <estate>/plugins/installed.json     {"plugins": [{id, version, enabled, manifest, settings, endpoint, installed}],
                                       "home": <id>}  home: the plugin that carries the owner's un-threaded messages
                                      (escalations, decisions, permission prompts); none = the web chat
                                      readable by every process of the org: the channel table is built from it, so a
                                      hook or the pulse knows a plugin's threads without a database. No secret in it.
  <estate>/plugins/<id>/secrets.json  {"token": …, "settings": {<secret settings>}, "login": …}, mode 0600: the install's
                                      token (both directions of the contract), the settings marked secret, and the org's
                                      credential at the publisher (login.py's record). Written only through seal()
  <estate>/plugins/<id>/data/         the plugin's own storage (a container's only mount)

Writes are atomic (a temp file renamed over), so a reader never sees half a file. ASTRYX_PLUGINS_DIR overrides the
folder (oracles)."""
from __future__ import annotations

import fcntl
import json
import os
import secrets as _secrets
import tempfile
import time
from pathlib import Path

from . import manifest as M


def root() -> Path:
    if os.environ.get("ASTRYX_PLUGINS_DIR"):
        return Path(os.environ["ASTRYX_PLUGINS_DIR"])
    from astryx import paths
    return paths.estate(__file__) / "plugins"


def _write(path: Path, data, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _file(base: Path | None = None) -> dict:
    try:
        got = json.loads(((base or root()) / "installed.json").read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def read(base: Path | None = None) -> list[dict]:
    """The installed plugins (an absent or unreadable file is none: nothing installed)."""
    rows = _file(base).get("plugins")
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("manifest"), dict)] if isinstance(rows, list) else []


def get(pid: str, base: Path | None = None) -> dict | None:
    return next((r for r in read(base) if r.get("id") == pid), None)


def _save(rows: list[dict], base: Path | None = None, home: str | None = None) -> None:
    keep = _file(base).get("home", "") if home is None else home
    if keep and not any(r.get("id") == keep for r in rows):
        keep = ""                                  # an uninstalled home is no home: the web chat again
    _write((base or root()) / "installed.json", {"plugins": rows, "home": keep})


def home(base: Path | None = None) -> str:
    """The plugin that carries the owner's un-threaded messages ("" = the web chat)."""
    h = str(_file(base).get("home") or "")
    return h if get(h, base) is not None else ""


def set_home(pid: str, base: Path | None = None) -> None:
    """Make `pid` the owner's home channel ("" = back to the web chat). It must be an installed channel plugin."""
    if pid:
        e = get(pid, base)
        if e is None or not M.is_channel(e["manifest"]):
            raise Invalid(f"{pid}: not an installed channel plugin")
    _save(read(base), base, home=pid)


def secrets(pid: str, base: Path | None = None) -> dict:
    try:
        return json.loads(((base or root()) / pid / "secrets.json").read_text())
    except (OSError, ValueError):
        return {}


def token_of(pid: str, base: Path | None = None) -> str:
    return str(secrets(pid, base).get("token") or "")


def seal(pid: str, change, base: Path | None = None):
    """Change a plugin's secrets in place: `change(secrets)` edits the dict, one writer at a time across the org's
    processes. Returns what it returns. Never await inside: the lock is the file's, and short."""
    b = base or root()
    (b / pid).mkdir(parents=True, exist_ok=True)
    with open(b / pid / "secrets.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        sec = secrets(pid, b)
        out = change(sec)
        _write(b / pid / "secrets.json", sec, 0o600)
    return out


class Invalid(ValueError):
    pass


def install(m: dict, *, endpoint: str = "", source: str = "", base: Path | None = None,
            extra: dict | None = None) -> dict:
    """Install (or update in place) plugin manifest `m`: validated first, a fresh token on first install, its settings
    kept across an update, and so is the channel it carries (an update is no flip back). Returns the installed entry."""
    errs = M.validate(m)
    if errs:
        raise Invalid("; ".join(errs))
    b = base or root()
    rows = read(b)
    old = next((r for r in rows if r["id"] == m["id"]), None)
    keys = {s["key"] for s in m.get("settings", [])}
    entry = {"id": m["id"], "version": m["version"], "manifest": m, "source": source or (old or {}).get("source", ""),
             "enabled": (old or {}).get("enabled", False), "endpoint": endpoint or (old or {}).get("endpoint", ""),
             "settings": {k: v for k, v in ((old or {}).get("settings") or {}).items() if k in keys},
             "installed": (old or {}).get("installed") or now()}
    if (old or {}).get("carries"):
        entry["carries"] = old["carries"]
    entry.update(extra or {})                      # the market's own facts (verified), in the same write
    (b / m["id"] / "data").mkdir(parents=True, exist_ok=True)

    def keep(sec: dict) -> None:
        sec["token"] = sec.get("token") or _secrets.token_urlsafe(32)
        sec["settings"] = {k: v for k, v in (sec.get("settings") or {}).items() if k in M.secret_keys(m)}
    seal(m["id"], keep, b)
    _save([r for r in rows if r["id"] != m["id"]] + [entry], b)
    return entry


def put(entry: dict, base: Path | None = None) -> None:
    """Put an entry back exactly as it was (the market's undo of an update whose container would not start)."""
    b = base or root()
    _save([r for r in read(b) if r["id"] != entry["id"]] + [entry], b)


def uninstall(pid: str, base: Path | None = None) -> bool:
    """Remove the entry and its secrets; its data folder is kept (an uninstall is not a wipe: purge() is)."""
    b = base or root()
    rows = read(b)
    if not any(r["id"] == pid for r in rows):
        return False
    _save([r for r in rows if r["id"] != pid], b)
    (b / pid / "secrets.json").unlink(missing_ok=True)
    return True


def purge(pid: str, base: Path | None = None) -> None:
    import shutil
    b = base or root()
    if get(pid, b) is None and M.ID.fullmatch(pid):
        shutil.rmtree(b / pid, ignore_errors=True)


def _update(pid: str, base: Path | None, fn) -> dict:
    b = base or root()
    rows = read(b)
    entry = next((r for r in rows if r["id"] == pid), None)
    if entry is None:
        raise KeyError(pid)
    fn(entry)
    _save(rows, b)
    return entry


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def set_enabled(pid: str, on: bool, base: Path | None = None) -> dict:
    return _update(pid, base, lambda e: e.__setitem__("enabled", bool(on)))


def set_carries(pid: str, on: bool, base: Path | None = None) -> dict:
    """The flip (§10): this plugin carries the built-in channel of its name, since now. The time says from when its history
    and the wire must agree (channel_parity)."""
    return _update(pid, base, lambda e: e.__setitem__("carries", now()) if on else e.pop("carries", None))


def set_accepted(pid: str, accepted: dict, base: Path | None = None) -> dict:
    return _update(pid, base, lambda e: e.__setitem__("accepted", accepted))


def set_endpoint(pid: str, endpoint: str, base: Path | None = None) -> dict:
    return _update(pid, base, lambda e: e.__setitem__("endpoint", endpoint))


def configure(pid: str, values: dict, base: Path | None = None) -> dict:
    """Set settings: a secret one to secrets.json (an empty value keeps what is there), the rest to installed.json.
    Unknown keys and wrong types are refused. Returns the entry (no secret in it)."""
    b = base or root()
    entry = get(pid, b)
    if entry is None:
        raise KeyError(pid)
    spec = {s["key"]: s for s in entry["manifest"].get("settings", [])}
    plain, sealed = {}, {}
    for k, v in values.items():
        s = spec.get(k)
        if s is None:
            raise Invalid(f"{k}: no such setting")
        t = s["type"]
        if t == "bool":
            v = bool(v)
        elif t == "number":
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise Invalid(f"{k}: a number")
        elif t == "choice":
            if v not in s["options"]:
                raise Invalid(f"{k}: one of {', '.join(map(str, s['options']))}")
        else:
            if not isinstance(v, str) or len(v) > 4000:
                raise Invalid(f"{k}: text")
        (sealed if t == "secret" else plain)[k] = v
    seal(pid, lambda sec: sec.setdefault("settings", {}).update({k: v for k, v in sealed.items() if v != ""}), b)
    return _update(pid, b, lambda e: e.setdefault("settings", {}).update(plain))


def missing(entry: dict, base: Path | None = None) -> list[str]:
    """The required settings not set yet (the plugin stays needs_config until they are)."""
    sec = (secrets(entry["id"], base).get("settings") or {})
    have = {**(entry.get("settings") or {}), **sec}
    return [s["key"] for s in entry["manifest"].get("settings", []) if s.get("required") and have.get(s["key"]) in (None, "")]


def public(entry: dict, base: Path | None = None) -> dict:
    """What the API shows: the entry, each secret setting only as set/unset and its last four characters."""
    sec = secrets(entry["id"], base).get("settings") or {}
    return {**entry, "secrets": {k: {"set": bool(sec.get(k)), "last4": str(sec[k])[-4:] if len(str(sec.get(k) or "")) >= 12 else ""}
                                 for k in M.secret_keys(entry["manifest"])},
            "missing": missing(entry, base)}


def config_of(pid: str, base: Path | None = None) -> dict:
    """Every setting's value, secrets included: what core hands the plugin on /v1/setup (never the API)."""
    entry = get(pid, base) or {}
    return {**(entry.get("settings") or {}), **(secrets(pid, base).get("settings") or {})}
