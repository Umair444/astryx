"""astryx · plugins · catalog: the marketplace's signed index, and the policy that says what a company may install.

THE INDEX (`marketplace.json`, published anywhere: a GitHub release, a static host) and its detached signature
(`marketplace.json.sig`, the base64 Ed25519 signature of the index's exact bytes):

    {"schema": 1, "name": "astryx plugins",
     "plugins": [{"id": "echo", "publisher": "astryx", "verified": true, "recommended": true,
                  "versions": [{"manifest": {<astryx-plugin.json>},
                                "package": {"url": "https://…/echo-0.1.0.tar.gz", "sha256": "<64 hex>"}}]}]}

  - The whole index is refused unless a TRUSTED key signed it (the policy's keys). An unsigned or badly signed index
    is no catalog at all, never a partly trusted one.
  - `verified` is the catalog's word that its publisher reviewed the plugin. Signed by a trusted key, it is believed.
  - A `process` plugin needs a `package` (its code, a .tar.gz pinned by sha256). A `container` plugin needs none:
    its manifest pins the image by digest.

THE POLICY (what the super admin decides; on a one-org host its owner is that admin):
  catalog      the index URL ("" = no catalog: only sideloads, when unverified plugins are allowed)
  keys         the Ed25519 public keys (base64) a catalog must be signed by
  allowed      the plugin ids companies may install ("*" = any the catalog offers)
  unverified   whether an unverified plugin may be installed (a sideload is always unverified)
  memory_mb, cpus   the most one container plugin may ask for
A PROCESS plugin runs as the company's own code on the host, so it must be verified whatever the policy says.

Where the policy comes from: a cog's front mirrors its super admin's settings (cogsettings ASTRYX_PLUGINS_*) into
<cog home>/plugins-policy.json, which every company reads; a one-org host reads the same keys from its own .env.

    python -m astryx.plugins.catalog keygen <secret-key-file>          # prints the public key
    python -m astryx.plugins.catalog sign <secret-key-file> <marketplace.json>   # writes marketplace.json.sig
    python -m astryx.plugins.catalog verify <public-key> <marketplace.json>
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import manifest as M

SCHEMA = 1
MAX_INDEX = 2 * 1024 * 1024          # bytes: an index larger than this is refused
MAX_PACKAGE = 64 * 1024 * 1024       # bytes: a package (compressed, and unpacked) larger than this is refused
TTL = 600.0                          # seconds a fetched index is reused
SHA256 = re.compile(r"[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9+/]{43}=")    # an Ed25519 public key, base64 (32 bytes)
POLICY_FILE = "plugins-policy.json"


class Refused(ValueError):
    """The catalog, a package or an install is refused; the message says why, in words for the owner."""


# ---------------------------------------------------------------- policy
@dataclass
class Policy:
    catalog: str = ""
    keys: list[str] = field(default_factory=list)
    allowed: list[str] = field(default_factory=list)
    unverified: bool = False
    memory_mb: int = 512
    cpus: int = 1

    def allows(self, pid: str) -> bool:
        return "*" in self.allowed or pid in self.allowed

    def view(self) -> dict:
        return {"catalog": bool(self.catalog), "allowed": list(self.allowed), "unverified": self.unverified,
                "memory_mb": self.memory_mb, "cpus": self.cpus}


def _list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _int(v, lo: int, hi: int, default: int) -> int:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return default
    return n if lo <= n <= hi else default


def policy_from(d: dict, *, one_org: bool) -> Policy:
    """A policy from settings named as the cog's (ASTRYX_PLUGINS_*). A one-org host's owner is its own super admin,
    so there an unset allow list means any plugin; in a cog, none until the super admin allows some."""
    allowed = _list(d.get("ASTRYX_PLUGINS_ALLOWED"))
    if not allowed and one_org and "ASTRYX_PLUGINS_ALLOWED" not in d:
        allowed = ["*"]
    keys = [k for k in _list(d.get("ASTRYX_PLUGINS_KEYS")) if KEY.fullmatch(k)]
    unv = d.get("ASTRYX_PLUGINS_UNVERIFIED")
    return Policy(catalog=str(d.get("ASTRYX_PLUGINS_CATALOG") or "").strip(), keys=keys, allowed=allowed,
                  unverified=unv is True or str(unv).strip().lower() in ("1", "true", "yes", "on"),
                  memory_mb=_int(d.get("ASTRYX_PLUGINS_MEMORY_MB"), 32, 16384, 512),
                  cpus=_int(d.get("ASTRYX_PLUGINS_CPUS"), 1, 4, 1))


KEYS = ("ASTRYX_PLUGINS_CATALOG", "ASTRYX_PLUGINS_KEYS", "ASTRYX_PLUGINS_ALLOWED", "ASTRYX_PLUGINS_UNVERIFIED",
        "ASTRYX_PLUGINS_MEMORY_MB", "ASTRYX_PLUGINS_CPUS")


def policy() -> Policy:
    """This company's policy: its cog's mirrored file when it is in one, else its own .env."""
    if os.environ.get("ASTRYX_PLUGINS_POLICY"):                       # oracles
        return policy_from(json.loads(Path(os.environ["ASTRYX_PLUGINS_POLICY"]).read_text()), one_org=False)
    try:
        from astryx import orgs
        cog = orgs.cog()
    except Exception:  # noqa: BLE001 — an unreadable registry: the strictest policy (nothing allowed)
        return Policy()
    if cog is not None:
        try:
            return policy_from(json.loads((cog["home"] / POLICY_FILE).read_text()), one_org=False)
        except (OSError, ValueError):
            return Policy()                                           # a cog that never set one allows nothing
    from astryx import config
    return policy_from({k: config.get(k, "") for k in KEYS if config.get(k, "") != ""}, one_org=True)


def write_policy(cog_home: Path, values: dict) -> None:
    """The cog front's mirror of its super admin's settings, for every company to read (no secret in it)."""
    p = Path(cog_home) / POLICY_FILE
    tmp = p.with_name(f".{p.name}.{os.getpid()}")
    tmp.write_text(json.dumps({k: values.get(k) for k in KEYS}, indent=1, sort_keys=True))
    os.chmod(tmp, 0o644)
    os.replace(tmp, p)


# ---------------------------------------------------------------- signatures
def verify(index: bytes, sig_b64: str, keys: list[str]) -> bool:
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey
    try:
        sig = base64.b64decode(sig_b64.strip(), validate=True)
    except ValueError:
        return False
    for k in keys:
        try:
            VerifyKey(base64.b64decode(k)).verify(index, sig)
            return True
        except (BadSignatureError, ValueError, TypeError):
            continue
    return False


def sign(index: bytes, secret_key: bytes) -> str:
    from nacl.signing import SigningKey
    return base64.b64encode(SigningKey(secret_key).sign(index).signature).decode()


def public_key(secret_key: bytes) -> str:
    from nacl.signing import SigningKey
    return base64.b64encode(bytes(SigningKey(secret_key).verify_key)).decode()


# ---------------------------------------------------------------- the index
def _semver(v: str) -> tuple:
    core, _, pre = v.partition("-")
    return tuple(int(x) for x in core.split(".")) + ((1,) if not pre else (0, pre))


def newer(a: str, b: str) -> bool:
    """Is version a newer than b?"""
    try:
        return _semver(a) > _semver(b)
    except ValueError:
        return False


def parse(index: bytes) -> list[dict]:
    """The index's plugins, each with its valid versions newest first. A malformed entry or version is dropped, never
    the index: one bad plugin doesn't hide the rest. The whole index is refused only when it isn't one."""
    try:
        d = json.loads(index)
    except ValueError:
        raise Refused("the catalog is not JSON")
    if not isinstance(d, dict) or d.get("schema") != SCHEMA or not isinstance(d.get("plugins"), list):
        raise Refused(f"the catalog is not a schema-{SCHEMA} index")
    out, seen = [], set()
    for p in d["plugins"]:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str) or not M.ID.fullmatch(p["id"]) \
                or p["id"] in seen:
            continue
        vers = []
        for v in (p.get("versions") if isinstance(p.get("versions"), list) else []):
            m = v.get("manifest") if isinstance(v, dict) else None
            if not isinstance(m, dict) or M.validate(m) or m.get("id") != p["id"]:
                continue
            pkg = v.get("package")
            if (m.get("runtime") or {}).get("type") == "process":
                if not isinstance(pkg, dict) or not isinstance(pkg.get("url"), str) \
                        or not pkg["url"].startswith("https://") or not SHA256.fullmatch(str(pkg.get("sha256", ""))):
                    continue
                pkg = {"url": pkg["url"], "sha256": pkg["sha256"]}
            else:
                pkg = None
            vers.append({"version": m["version"], "manifest": m, "package": pkg})
        if not vers:
            continue
        vers.sort(key=lambda v: _semver(v["version"]), reverse=True)
        seen.add(p["id"])
        latest = vers[0]["manifest"]
        out.append({"id": p["id"], "name": latest["name"], "publisher": latest["publisher"],
                    "description": latest["description"], "kind": latest["kind"],
                    "runtime": latest["runtime"]["type"], "verified": p.get("verified") is True,
                    "recommended": p.get("recommended") is True, "latest": vers[0]["version"], "versions": vers})
    return out


MAX_HOPS = 3


def _public_host(host: str) -> bool:
    """Does `host` resolve only to public addresses? (A catalog or package URL, or a redirect of one, must never make
    this server GET a loopback, private or link-local address.)"""
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for i in infos:
        ip = ipaddress.ip_address(i[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return bool(infos)


def _get(url: str, limit: int) -> bytes:
    """A GET of at most `limit` bytes: https to a public host (each redirect held to the same rule, at most MAX_HOPS),
    or file:// (a catalog on this host, oracles). Every failure is a Refused, in words."""
    if url.startswith("file://"):
        try:
            data = Path(url[len("file://"):]).read_bytes()
        except OSError:
            raise Refused("it can't be read")
        if len(data) > limit:
            raise Refused("larger than allowed")
        return data
    import httpx
    from urllib.parse import urljoin, urlsplit
    insecure = bool(os.environ.get("ASTRYX_PLUGINS_INSECURE"))        # oracles: a local http server
    buf = io.BytesIO()
    try:
        with httpx.Client(timeout=30, follow_redirects=False) as c:
            for _ in range(MAX_HOPS + 1):
                u = urlsplit(url)
                if not insecure and (u.scheme != "https" or not u.hostname or not _public_host(u.hostname)):
                    raise Refused("a catalog and its packages are fetched over https from a public host only")
                with c.stream("GET", url) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code != 200:
                        raise Refused(f"HTTP {r.status_code}")
                    for chunk in r.iter_bytes():
                        buf.write(chunk)
                        if buf.tell() > limit:
                            raise Refused("larger than allowed")
                    return buf.getvalue()
            raise Refused("too many redirects")
    except httpx.HTTPError as e:
        raise Refused(f"it can't be reached ({type(e).__name__})")


_cache: dict[tuple, tuple[float, list[dict] | Refused]] = {}
NEG_TTL = 30.0                       # seconds a refused catalog is not asked for again (a page that polls)


def fetch(pol: Policy, *, fresh: bool = False) -> list[dict]:
    """The policy's catalog, verified against its keys, cached for TTL. Refused: no catalog set, no key to trust it
    with, it can't be fetched, or no trusted key signed it."""
    if not pol.catalog:
        raise Refused("no catalog is set (the super admin sets it in Site settings → Plugins)")
    if not pol.keys:
        raise Refused("no key to trust a catalog with is set")
    key = (pol.catalog, tuple(sorted(pol.keys)))     # a key the super admin removed stops being trusted at once
    hit = _cache.get(key)
    if hit and not fresh:
        if isinstance(hit[1], Refused):
            if time.monotonic() - hit[0] < NEG_TTL:
                raise hit[1]
        elif time.monotonic() - hit[0] < TTL:
            return hit[1]
    try:
        index = _get(pol.catalog, MAX_INDEX)
        sig = _get(pol.catalog + ".sig", 4096).decode("ascii", "replace")
        if not verify(index, sig, pol.keys):
            raise Refused("the catalog's signature doesn't match a trusted key")
        got = parse(index)
    except Refused as e:
        e = e if "catalog" in str(e) else Refused(f"the catalog can't be fetched: {e}")
        _cache[key] = (time.monotonic(), e)
        raise e
    _cache[key] = (time.monotonic(), got)
    return got


def find(plugins: list[dict], pid: str, version: str = "") -> tuple[dict, dict]:
    """(the catalog entry, the version): the latest unless one is named."""
    p = next((p for p in plugins if p["id"] == pid), None)
    if p is None:
        raise Refused(f"{pid}: not in the catalog")
    v = next((v for v in p["versions"] if v["version"] == version), None) if version else p["versions"][0]
    if v is None:
        raise Refused(f"{pid} {version}: no such version in the catalog")
    return p, v


# ---------------------------------------------------------------- may it be installed?
def _mb(mem: str) -> int:
    return int(mem[:-1]) * (1024 if mem.endswith("g") else 1)


def judge(m: dict, verified: bool, pol: Policy) -> str | None:
    """Why this manifest may not be installed here, or None when it may."""
    errs = M.validate(m)
    if errs:
        return "its manifest is invalid: " + "; ".join(errs[:3])
    if not pol.allows(m["id"]):
        return "the site's plugin settings don't allow it"
    rt = m["runtime"]
    if rt["type"] == "process" and not verified:
        return "a plugin that runs on the host as code must be verified"
    if not verified and not pol.unverified:
        return "it isn't verified, and the site allows only verified plugins"
    if rt["type"] == "container" and rt.get("shared") is True:
        if not verified:                           # it holds every company's sessions: the catalog must vouch for it
            return "a plugin shared by every company must be verified"
    elif rt["type"] == "container":
        if _mb(str(rt.get("memory") or "256m")) > pol.memory_mb:
            return f"it asks for more memory than the site allows ({pol.memory_mb} MB)"
        if float(rt.get("cpus") or 0.5) > pol.cpus:
            return f"it asks for more CPU than the site allows ({pol.cpus})"
    return None


# ---------------------------------------------------------------- packages
def package(pkg: dict) -> bytes:
    """A process plugin's package, fetched and held to its sha256."""
    data = _get(pkg["url"], MAX_PACKAGE)
    if hashlib.sha256(data).hexdigest() != pkg["sha256"]:
        raise Refused("the package doesn't match its checksum")
    return data


MAX_MEMBERS = 5000


def extract(data: bytes, dst: Path) -> Path:
    """A .tar.gz into the empty folder `dst`: regular files and folders only, every path inside it, at most
    MAX_PACKAGE bytes and MAX_MEMBERS entries unpacked. A single top folder (the usual tarball shape) is stepped
    into. Returns the root. A broken archive is a Refused, never a crash."""
    dst = Path(dst)
    total = count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            for ti in tf:                                   # streamed: a header-only bomb is stopped by the cap
                count += 1
                if count > MAX_MEMBERS:
                    raise Refused("the package holds too many files")
                name = ti.name
                while name.startswith("./"):
                    name = name[2:]
                if name in (".", ""):
                    continue
                if name.startswith("/") or ".." in Path(name).parts:
                    raise Refused(f"{ti.name}: a path outside the package")
                if not (ti.isfile() or ti.isdir()):
                    raise Refused(f"{ti.name}: a package holds only files and folders")
                out = dst / name
                if ti.isdir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                total += ti.size
                if total > MAX_PACKAGE:
                    raise Refused("the package is larger than allowed unpacked")
                out.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(ti)
                with open(out, "wb") as f:
                    f.write(src.read() if src else b"")
                os.chmod(out, 0o755 if ti.mode & 0o100 else 0o644)
    except (tarfile.TarError, EOFError, OSError, ValueError):
        raise Refused("the package is not a sound .tar.gz")
    kids = [p for p in dst.iterdir()]
    return kids[0] if len(kids) == 1 and kids[0].is_dir() else dst


def _main(argv: list[str]) -> int:
    import sys
    if len(argv) == 2 and argv[0] == "keygen":
        from nacl.signing import SigningKey
        sk = bytes(SigningKey.generate())
        fd = os.open(argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(base64.b64encode(sk))
        print(public_key(sk))
        return 0
    if len(argv) == 3 and argv[0] == "sign":
        sk = base64.b64decode(Path(argv[1]).read_bytes().strip())
        idx = Path(argv[2]).read_bytes()
        parse(idx)                                       # never sign an index this framework would refuse
        Path(argv[2] + ".sig").write_text(sign(idx, sk) + "\n")
        print(f"signed {argv[2]} with {public_key(sk)}")
        return 0
    if len(argv) == 3 and argv[0] == "verify":
        idx = Path(argv[2]).read_bytes()
        ok = verify(idx, Path(argv[2] + ".sig").read_text(), [argv[1]])
        print("good signature" if ok else "BAD signature")
        return 0 if ok else 1
    print("usage: keygen <key-file> | sign <key-file> <index> | verify <public-key> <index>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv[1:]))
