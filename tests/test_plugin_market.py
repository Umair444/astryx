#!/usr/bin/env python3
"""Oracle: the plugin marketplace, phase 4 (ui-review/2026-12-04/PLUGINS-PLAN.md).

  M1 CATALOG   an index is believed only when a trusted key signed its exact bytes: a changed byte, no signature, or
               another key's is no catalog; a bad entry (an invalid manifest, a process plugin with no package, a
               package over http, an id that isn't its manifest's) is dropped, never the index; versions newest first
  M2 POLICY    a cog that set nothing allows nothing; a one-org host's owner allows any; judge says why not: not on the
               allow list, a process plugin unverified (whatever the policy), an unverified one where the site allows
               only verified, a container over the memory or CPU cap
  M3 PACKAGE   held to its sha256; a path out of it, a link or an absolute path is refused; one top folder is stepped into
  M4 MARKET    install from a file:// catalog puts the code in place, arrives disabled and verified, makes the host
               once; enable waits for the required settings and judges again under today's policy; an update keeps
               the token and settings; a container is started and stopped through the runner; a sideload is refused
               unless unverified plugins are allowed, never takes a process plugin or a catalog install's place;
               uninstall keeps data unless purged, and the home channel falls back to the web chat
  M5 API       /api/plugins is the owner's (403 otherwise); install, configure, enable over HTTP; no response carries
               a secret's value
  M6 SETTINGS  the cog's ASTRYX_PLUGINS_* settings refuse a non-https catalog, a malformed key, a bad id; the mirrored
               policy file reads back as the same policy
Exit 0 · 1."""
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_plugin_market", REPO, deps=("fastapi", "httpx", "nacl"), env=False)

from astryx.plugins import catalog as C, market as MK, store as S  # noqa: E402

ECHO = REPO / "tests" / "fixtures" / "plugins" / "echo"
MAN = json.loads((ECHO / "astryx-plugin.json").read_text())
fails = []


def arm(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {str(detail)[:600]}"))
    if not ok:
        fails.append(name)


def raises(fn, *a, **kw) -> str:
    try:
        fn(*a, **kw)
    except (C.Refused, S.Invalid) as e:
        return str(e) or "refused"
    return ""


def tgz(files: dict, top: str = "echo-0.1.0") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(f"{top}/{name}" if top else name)
            if data is None:                                   # a link
                ti.type, ti.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tf.addfile(ti)
                continue
            ti.size, ti.mode = len(data), 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def version(m: dict, v: str) -> dict:
    m = json.loads(json.dumps(m))
    m["version"] = v
    return m


CONTAINER = {**json.loads(json.dumps(MAN)), "id": "echo-box", "name": "Echo box",
             "channel": {**MAN["channel"], "title": "Echo box", "person": "eb", "thread": "eb"},
             "runtime": {"type": "container", "image": "ghcr.io/astryx/echo", "digest": "sha256:" + "a" * 64,
                         "port": 8080, "memory": "256m", "cpus": 0.5}}

work = Path(tempfile.mkdtemp(prefix="axmarket."))
pkg_bytes = tgz({"server.py": (ECHO / "server.py").read_bytes(), "astryx-plugin.json": json.dumps(MAN).encode()})
(work / "echo-0.1.0.tar.gz").write_bytes(pkg_bytes)
sha = hashlib.sha256(pkg_bytes).hexdigest()

from nacl.signing import SigningKey  # noqa: E402
sk, other = bytes(SigningKey.generate()), bytes(SigningKey.generate())
PUB = C.public_key(sk)


def index(plugins: list) -> bytes:
    return json.dumps({"schema": 1, "name": "test", "plugins": plugins}, indent=1).encode()


def publish(plugins: list, key: bytes = sk) -> str:
    raw = index(plugins)
    (work / "marketplace.json").write_bytes(raw)
    (work / "marketplace.json.sig").write_text(C.sign(raw, key))
    C._cache.clear()
    return f"file://{work / 'marketplace.json'}"


# a process package is fetched over https in production; the oracle's is a file on this host, served by monkeypatch
_real_get = C._get
C._get = lambda url, limit: _real_get(url.replace("https://pkg.test/", f"file://{work}/"), limit)
ECHO_V1 = {"manifest": MAN, "package": {"url": "https://pkg.test/echo-0.1.0.tar.gz", "sha256": sha}}

print("M1 catalog")
url = publish([{"id": "echo", "verified": True, "recommended": True, "versions": [ECHO_V1]}])
pol = C.Policy(catalog=url, keys=[PUB], allowed=["*"])
got = C.fetch(pol)
arm("a signed index is read", [p["id"] for p in got] == ["echo"] and got[0]["verified"], got)
raw = (work / "marketplace.json").read_bytes()
(work / "marketplace.json").write_bytes(raw.replace(b'"test"', b'"tesT"'))
C._cache.clear()
arm("one changed byte: no catalog", "signature" in raises(C.fetch, pol))
url = publish([{"id": "echo", "verified": True, "versions": [ECHO_V1]}], key=other)
arm("signed by an untrusted key: no catalog", "signature" in raises(C.fetch, pol))
(work / "marketplace.json.sig").unlink()
C._cache.clear()
arm("no signature: no catalog", raises(C.fetch, pol) != "")
arm("no keys set: refused", "key" in raises(C.fetch, C.Policy(catalog=url, allowed=["*"])))
arm("no catalog set: refused", "no catalog" in raises(C.fetch, C.Policy(keys=[PUB])))
arm("a catalog over http is refused", "https" in raises(C._get, "http://example.com/x", 10))
bad = json.loads(json.dumps(MAN))
bad["schema"] = 9
entries = [
    {"id": "echo", "verified": True, "versions": [ECHO_V1, {"manifest": version(MAN, "0.3.0"),
                                                             "package": {"url": "http://x/e.tgz", "sha256": sha}},
                                                 {"manifest": version(MAN, "0.2.0"),
                                                  "package": {"url": "https://pkg.test/echo-0.1.0.tar.gz", "sha256": sha}}]},
    {"id": "broken", "versions": [{"manifest": bad}]},
    {"id": "nopkg", "versions": [{"manifest": {**MAN, "id": "nopkg"}}]},
    {"id": "liar", "versions": [{"manifest": CONTAINER}]},
    {"id": "echo-box", "versions": [{"manifest": CONTAINER}]},
]
got = C.parse(index(entries))
arm("bad entries dropped, the rest kept", [p["id"] for p in got] == ["echo", "echo-box"], [p["id"] for p in got])
arm("a package over http drops that version; newest first",
    [v["version"] for v in got[0]["versions"]] == ["0.2.0", "0.1.0"] and got[0]["latest"] == "0.2.0")
arm("semver order", C.newer("0.10.0", "0.9.9") and C.newer("1.0.0", "1.0.0-rc1") and not C.newer("1.0.0", "1.0.0"))
arm("not an index: refused", raises(C.parse, b'{"schema": 2, "plugins": []}') != "")
arm("a malformed entry never crashes the parse", C.parse(index([{"id": "echo", "versions": 5}, {"id": "echo-box", "versions": [7]},
                                                               {"id": "echo-box", "versions": [{"manifest": CONTAINER}]}])) != [])
from astryx.plugins import manifest as MF  # noqa: E402
arm("a manifest with wrong TYPES is invalid, never a crash",
    all(MF.validate(m) for m in ({**MAN, "kind": []}, {**MAN, "setup": {}}, {**MAN, "channel": {**MAN["channel"], "markup": []}},
                                 {**MAN, "settings": [{"key": [], "type": [], "label": "x"}]},
                                 {**MAN, "runtime": {"type": []}}, {**CONTAINER, "runtime": {**CONTAINER["runtime"], "cpus": True}})))
url = publish([{"id": "echo", "verified": True, "versions": [ECHO_V1]}])
two = C.Policy(catalog=url, keys=[PUB, C.public_key(other)], allowed=["*"])
C.fetch(two)
arm("a key the super admin removed stops being trusted at once (no cached index under it)",
    "signature" in raises(C.fetch, C.Policy(catalog=url, keys=[C.public_key(other)], allowed=["*"])))
(work / "marketplace.json.sig").write_text("AAAA")
arm("a refused catalog is remembered briefly, then asked for again when told to",
    "signature" in raises(C.fetch, C.Policy(catalog=url, keys=[C.public_key(other)], allowed=["*"]))
    and C.fetch(two) != [] and "signature" in raises(C.fetch, two, fresh=True))
arm("a loopback or private host is never fetched", not C._public_host("127.0.0.1") and not C._public_host("10.0.0.5")
    and "public" in raises(_real_get, "https://127.0.0.1/m.json", 10) and "public" in raises(_real_get, "https://169.254.169.254/", 10))

print("M2 policy")
arm("a cog that set nothing allows nothing", not C.policy_from({}, one_org=False).allows("echo"))
arm("a one-org host allows any", C.policy_from({}, one_org=True).allows("echo"))
arm("an explicit list is the list",
    C.policy_from({"ASTRYX_PLUGINS_ALLOWED": "echo, other"}, one_org=True).allowed == ["echo", "other"])
arm("a malformed key is dropped", C.policy_from({"ASTRYX_PLUGINS_KEYS": f"nope,{PUB}"}, one_org=False).keys == [PUB])
strict = C.Policy(allowed=["echo", "echo-box"])
arm("not allowed", "allow" in (C.judge(MAN, True, C.Policy(allowed=["x"])) or ""))
arm("a process plugin must be verified, whatever the policy",
    "verified" in (C.judge(MAN, False, C.Policy(allowed=["*"], unverified=True)) or ""))
arm("unverified where only verified are allowed", "verified" in (C.judge(CONTAINER, False, strict) or ""))
arm("unverified container where the site allows them", C.judge(CONTAINER, False, C.Policy(allowed=["*"], unverified=True)) is None)
big = json.loads(json.dumps(CONTAINER))
big["runtime"]["memory"] = "2g"
arm("over the memory cap", "memory" in (C.judge(big, True, strict) or ""))
big["runtime"].update(memory="128m", cpus=3)
arm("over the CPU cap", "CPU" in (C.judge(big, True, strict) or ""))
arm("verified and allowed: may", C.judge(MAN, True, strict) is None)

print("M3 package")
arm("a wrong checksum is refused", "checksum" in raises(C.package, {"url": f"file://{work}/echo-0.1.0.tar.gz",
                                                                   "sha256": "0" * 64}))
for name, files, top in (("a path out of it", {"../../evil": b"x"}, ""), ("a link", {"lnk": None}, "p"),
                         ("an absolute path", {"/etc/evil": b"x"}, "")):
    d = Path(tempfile.mkdtemp(dir=work))
    arm(f"{name} is refused", raises(C.extract, tgz(files, top), d) != "" and not (work.parent / "evil").exists())
for name, blob in (("a truncated archive", pkg_bytes[:len(pkg_bytes) // 2]), ("not an archive", b"hello"),
                   ("a file and a folder of one name", tgz({"a": b"x", "a/b": b"y"}, ""))):
    d = Path(tempfile.mkdtemp(dir=work))
    arm(f"{name} is refused, not a crash", raises(C.extract, blob, d) != "")
d = Path(tempfile.mkdtemp(dir=work))
root = C.extract(pkg_bytes, d)
arm("one top folder is stepped into", root.name == "echo-0.1.0" and (root / "server.py").is_file())
d = Path(tempfile.mkdtemp(dir=work))
root = C.extract(tgz({"./.hidden": b"x", "a.py": b"y"}, ""), d)
arm("a dotfile keeps its name", (root / ".hidden").is_file() and (root / "a.py").is_file())


class FakeRunner(MK.Runner):
    def __init__(self):
        self.calls = []

    def host(self):
        self.calls.append(("host",))

    def up(self, entry):
        self.calls.append(("up", entry["id"]))

    def down(self, pid):
        self.calls.append(("down", pid))


print("M4 market")
base = work / "plugins"
os.environ["ASTRYX_PLUGINS_DIR"] = str(base)
run = FakeRunner()
url = publish([{"id": "echo", "verified": True, "versions": [ECHO_V1]},
               {"id": "echo-box", "verified": True, "versions": [{"manifest": CONTAINER}]}])
pol = C.Policy(catalog=url, keys=[PUB], allowed=["echo", "echo-box"])
e = MK.install("echo", pol=pol, base=base, run=run)
code = base / "echo" / "code"
arm("installed from the catalog: its code in place", (code / "server.py").read_bytes() == (ECHO / "server.py").read_bytes())
arm("it arrives disabled, verified, from the catalog",
    not e["enabled"] and e["verified"] is True and e["source"] == "catalog", e)
arm("the host is made on the first install", run.calls == [("host",)], run.calls)
arm("enable waits for the required settings", "greeting" in raises(MK.enable, "echo", True, pol=pol, base=base, run=run))
S.configure("echo", {"greeting": "hi", "api_key": "sk-test-0123456789"}, base)
tok = S.token_of("echo", base)
e = MK.enable("echo", True, pol=pol, base=base, run=run)
arm("then it enables (a process: no container call)", e["enabled"] and run.calls == [("host",)], run.calls)
arm("a tightened policy stops an enable",
    "allow" in raises(MK.enable, "echo", True, pol=C.Policy(allowed=["x"]), base=base, run=run))
url = publish([{"id": "echo", "verified": True, "versions": [ECHO_V1, {**ECHO_V1, "manifest": version(MAN, "0.2.0")}]},
               {"id": "echo-box", "verified": True, "versions": [{"manifest": CONTAINER}]}])
pol.catalog = url
plugins = C.fetch(pol, fresh=True)
arm("an update is offered", MK.updates(plugins, base) == {"echo": "0.2.0"}, MK.updates(plugins, base))
e = MK.update("echo", pol=pol, base=base, run=run)
arm("an update keeps the token and the settings",
    e["version"] == "0.2.0" and S.token_of("echo", base) == tok and S.config_of("echo", base).get("greeting") == "hi"
    and e["enabled"], e)
cv = {p["id"]: p for p in MK.catalog_view(pol, plugins, base)}
arm("the catalog view: installed, no update now, nothing blocked",
    cv["echo"]["installed"] == "0.2.0" and not cv["echo"]["update"] and cv["echo"]["blocked"] is None, cv["echo"])
run.calls.clear()
MK.install("echo-box", pol=pol, base=base, run=run)
S.configure("echo-box", {"greeting": "hi"}, base)
MK.enable("echo-box", True, pol=pol, base=base, run=run)
MK.enable("echo-box", False, pol=pol, base=base, run=run)
arm("a container is started and stopped by the runner", run.calls == [("up", "echo-box"), ("down", "echo-box")], run.calls)
side = {**json.loads(json.dumps(CONTAINER)), "id": "side-box",
        "channel": {**CONTAINER["channel"], "person": "sb", "thread": "sb"}}
arm("a sideload is refused where only verified plugins are allowed",
    "verified" in raises(MK.sideload, side, pol=C.Policy(allowed=["*"]), base=base, run=run))
loose = C.Policy(allowed=["*"], unverified=True)
arm("a process sideload is refused even then", "verified" in raises(MK.sideload, {**MAN, "id": "side-proc"},
                                                                     pol=loose, base=base, run=run))
arm("a sideload never takes a catalog install's place",
    "catalog" in raises(MK.sideload, CONTAINER, pol=loose, base=base, run=run))
e = MK.sideload(side, pol=loose, base=base, run=run)
arm("an unverified container sideloads where allowed", e["source"] == "sideload" and e["verified"] is False, e)
S.set_home("echo", base)
MK.uninstall("echo", base=base, run=run)
arm("uninstall: code gone, data kept, home back to the web chat",
    not code.exists() and (base / "echo" / "data").is_dir() and S.home(base) == "" and S.get("echo", base) is None)
MK.uninstall("side-box", purge=True, base=base, run=run)
arm("purge: its folder gone", not (base / "side-box").exists())

class BadImage(FakeRunner):
    def up(self, entry):
        self.calls.append(("up", entry["version"]))
        if entry["version"] == "0.2.0":
            raise C.Refused("no such image")


bad_run = BadImage()
MK.install("echo-box", pol=pol, base=base, run=bad_run)
MK.enable("echo-box", True, pol=pol, base=base, run=bad_run)
newer = [{"id": "echo-box", "verified": True, "recommended": False, "name": "x", "publisher": "x", "description": "x",
          "kind": "channel", "runtime": "container", "latest": "0.2.0",
          "versions": [{"version": "0.2.0", "manifest": version(CONTAINER, "0.2.0"), "package": None}]}]
why = raises(MK.install, "echo-box", pol=pol, plugins=newer, base=base, run=bad_run)
e = S.get("echo-box", base)
arm("an update whose container won't start puts the old version back, running",
    "old one is back" in why and e["version"] == "0.1.0" and e["enabled"] and bad_run.calls[-2:] == [("up", "0.2.0"), ("up", "0.1.0")],
    (why, e["version"], bad_run.calls))
arm("a catalog install never takes a sideload's name, nor a sideload a catalog's (the verified flag is the catalog's alone)",
    "catalog" in raises(MK.sideload, CONTAINER, pol=loose, base=base, run=run) and S.get("echo-box", base)["verified"] is True)
MK.uninstall("echo-box", base=base, run=run)
xdir = Path(tempfile.mkdtemp(dir=work))
(xdir / "server").write_bytes(b"#!/bin/sh\n")
os.chmod(xdir / "server", 0o755)
from astryx.plugins import manifest as M, runtime as RT  # noqa: E402
arm("a plugin's executable stays executable", os.access(RT.unpack("xbit", xdir, base) / "server", os.X_OK))
S.install(MAN, base=base)
S.configure("echo", {"api_key": "abcd"}, base)
arm("a short secret shows none of itself", S.public(S.get("echo", base), base)["secrets"]["api_key"] == {"set": True, "last4": ""})
S.uninstall("echo", base)

print("M5 api")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from observatory.api import plugins as API  # noqa: E402
app = FastAPI()
API.bind(owner=lambda r: r.headers.get("x-obs-key") == "k")
app.include_router(API.router)
cl = TestClient(app)
pfile = work / "policy.json"
pfile.write_text(json.dumps({"ASTRYX_PLUGINS_CATALOG": url, "ASTRYX_PLUGINS_KEYS": PUB,
                             "ASTRYX_PLUGINS_ALLOWED": "echo,echo-box"}))
os.environ["ASTRYX_PLUGINS_POLICY"] = str(pfile)
MK.runner = lambda: run                                       # noqa: E731 — no root tool, no docker here
H = {"x-obs-key": "k"}
arm("a stranger gets 403", all(cl.request(m, p).status_code == 403 for m, p in
                               (("GET", "/api/plugins"), ("GET", "/api/plugins/catalog"),
                                ("POST", "/api/plugins/install"), ("DELETE", "/api/plugins/echo"))))
r = cl.get("/api/plugins/catalog", headers=H).json()
arm("the owner browses the catalog", sorted(p["id"] for p in r["plugins"]) == ["echo", "echo-box"], r)
r = cl.post("/api/plugins/install", json={"id": "echo"}, headers=H)
arm("install over HTTP", r.status_code == 200 and r.json()["id"] == "echo", r.text)
r = cl.put("/api/plugins/echo/settings", json={"values": {"greeting": "hey", "api_key": "sk-secret-value-9876"}},
           headers=H)
arm("configure: a secret only as set and its last four",
    r.status_code == 200 and "sk-secret-value" not in r.text and r.json()["secrets"]["api_key"] == {"set": True, "last4": "9876"},
    r.text)
r = cl.post("/api/plugins/echo/enable", json={"on": True}, headers=H)
arm("enable over HTTP", r.status_code == 200 and r.json()["enabled"], r.text)
r = cl.get("/api/plugins", headers=H)
arm("the installed list carries no secret", r.status_code == 200 and "sk-secret-value" not in r.text
    and "echo" in [p["id"] for p in r.json()["plugins"]], r.text)
r = cl.post("/api/plugins/install", json={"id": "not-there"}, headers=H)
arm("a refusal is a 400 in words", r.status_code == 400 and "not in the catalog" in r.json()["error"], r.text)
pfile.write_text(json.dumps({"ASTRYX_PLUGINS_ALLOWED": "*", "ASTRYX_PLUGINS_UNVERIFIED": True}))
r = cl.post("/api/plugins/sideload", json={"manifest": {**CONTAINER, "id": "odd-box", "kind": [], "settings": [{"key": []}]}}, headers=H)
arm("a manifest of wrong types is a 400 in words, never a 500", r.status_code == 400 and "invalid" in r.json()["error"], r.text)
MK.install = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))   # noqa: E731
r = TestClient(app, raise_server_exceptions=False).post("/api/plugins/install", json={"id": "echo"}, headers=H)
arm("the unforeseen is a 500 in words", r.status_code == 500 and "log" in r.json()["error"], r.text)
arm("uninstall over HTTP", cl.delete("/api/plugins/echo", headers=H).json() == {"ok": True})

print("M6 settings")
from astryx import cogsettings as CS  # noqa: E402


def refused(key, v) -> bool:
    try:
        CS.SPEC[key][0](v)
    except ValueError:
        return True
    return False


arm("the catalog is https, or a .json file on this server", refused("ASTRYX_PLUGINS_CATALOG", "http://x/m.json")
    and not refused("ASTRYX_PLUGINS_CATALOG", "https://x/m.json")
    and not refused("ASTRYX_PLUGINS_CATALOG", "file:///etc/astryx/plugins/marketplace.json")
    and all(refused("ASTRYX_PLUGINS_CATALOG", u) for u in ("file://etc/m.json", "file:///etc/../m.json",
                                                           "file:///etc/passwd", "file:///a b.json")))
arm("keys are Ed25519 public keys", refused("ASTRYX_PLUGINS_KEYS", "abc") and not refused("ASTRYX_PLUGINS_KEYS", PUB))
arm("the allow list is plugin ids or *", refused("ASTRYX_PLUGINS_ALLOWED", "Echo;rm") and
    CS.SPEC["ASTRYX_PLUGINS_ALLOWED"][0]("echo, *") == "echo,*")
C.write_policy(work, {"ASTRYX_PLUGINS_CATALOG": url, "ASTRYX_PLUGINS_KEYS": PUB, "ASTRYX_PLUGINS_ALLOWED": "echo",
                      "ASTRYX_PLUGINS_UNVERIFIED": True, "ASTRYX_PLUGINS_MEMORY_MB": 256, "ASTRYX_PLUGINS_CPUS": 2})
os.environ["ASTRYX_PLUGINS_POLICY"] = str(work / C.POLICY_FILE)
p = C.policy()
arm("the mirrored policy reads back", (p.catalog, p.keys, p.allowed, p.unverified, p.memory_mb, p.cpus) ==
    (url, [PUB], ["echo"], True, 256, 2), p)
arm("the mirror holds no secret-shaped key", set(json.loads((work / C.POLICY_FILE).read_text())) == set(C.KEYS))

# ---------------------------------------------------------------- shared plugins, auto_update, notice
from astryx.plugins import manifest as M, runtime as RT  # noqa: E402
SHARED = {**json.loads(json.dumps(CONTAINER)), "id": "shared-box", "auto_update": True, "notice": "it may get you banned",
          "channel": {**CONTAINER["channel"], "person": "sx", "thread": "sx"},
          "runtime": {**CONTAINER["runtime"], "shared": True, "memory": "2g", "cpus": 2}}
open_pol = C.Policy(allowed=["*"], unverified=True)
arm("a shared manifest is valid; shared, auto_update and notice are typed",
    M.validate(SHARED) == [] and all(M.validate(b) for b in (
        {**SHARED, "runtime": {**SHARED["runtime"], "shared": "yes"}}, {**SHARED, "auto_update": 1},
        {**SHARED, "notice": "x" * 801})))
arm("a shared plugin must be verified, even where unverified ones are allowed",
    "verified" in (C.judge(SHARED, False, open_pol) or "") and C.judge(SHARED, True, C.Policy(allowed=["*"])) is None)
arm("a shared plugin is never sideloaded", "verified" in raises(MK.sideload, SHARED, pol=open_pol, base=work / "sb", run=FakeRunner()))
os.environ.pop("ASTRYX_PLUGINS_SHARED", None)
sbase = work / "shared-co" / "plugins"
sent = S.install(SHARED, source="catalog", base=sbase, extra={"verified": True, "source": "catalog"})
arm("a shared plugin's socket is in the company's tenant folder, core's door beside it",
    RT.sock_of(sent, sbase) == sbase / ".shared/shared-box/tenants/org/plugin.sock"
    and RT.shared_core_sock(sent, sbase).name == "core.sock" and RT.sock_of(S.install(CONTAINER, base=sbase), sbase).parent.name == "data")
argv = RT.shared_argv(sent, sbase, uid="1:1")
arm("the shared container: one name, no token in it, the tenants folder mounted, its version labelled",
    "ax-shared-shared-box" in argv and not any(S.token_of("shared-box", sbase) in a for a in argv)
    and f"{sbase / '.shared/shared-box/tenants'}:/tenants" in argv and "astryx.version=0.1.0" in argv
    and "--read-only" in argv and argv[-1] == "ghcr.io/astryx/echo@sha256:" + "a" * 64, argv)
calls = []
RT._docker = lambda *a, check=True: (calls.append(a), type("R", (), {"returncode": 0, "stdout": "0.1.0\n"})())[1]
RT.shared_up("co-a", sent, sbase)
td = sbase / ".shared/shared-box/tenants/co-a"
arm("joining writes the company's token (0600) and leaves a running same-version container alone",
    (td / "token").read_text() == S.token_of("shared-box", sbase) and (td / "token").stat().st_mode & 0o777 == 0o600
    and not any(c[0] == "run" for c in calls), calls)
calls.clear()
RT.shared_up("co-b", {**sent, "manifest": version(SHARED, "0.2.0")}, sbase)
arm("a newer version replaces the container", any(c[0] == "run" for c in calls))
calls.clear()
RT._docker = lambda *a, check=True: (calls.append(a), type("R", (), {"returncode": 0, "stdout": "0.2.0\n"})())[1]
RT.shared_up("co-a", sent, sbase)
arm("an older manifest joins what runs, it never takes everyone back", not any(c[0] in ("run", "rm") for c in calls), calls)
calls.clear()
RT.shared_down("co-a", "shared-box", sbase)
arm("leaving removes only that company's token; the container stays while another company is on",
    not (td / "token").exists() and (td.parent / "co-b" / "token").exists() and not calls, calls)
RT.shared_down("co-b", "shared-box", sbase, purge=True)
arm("a purge leaves the marker for the plugin and keeps the container to act on it",
    (td.parent / "co-b" / "purge").exists() and not calls)
(td.parent / "co-b" / "purge").unlink()
(td / "token").write_text("x")
RT.shared_down("co-a", "shared-box", sbase)
arm("the last company leaving stops the container", any(c[:2] == ("rm", "-f") for c in calls), calls)
arm("the catalog view carries the notice, shared and auto_update",
    (lambda v: v["notice"] and v["shared"] and v["auto_update"])(MK.catalog_view(
        C.Policy(allowed=["*"]), [{"id": "shared-box", "name": "S", "publisher": "community", "description": "", "kind": "channel",
                                   "runtime": "container", "verified": True, "recommended": False, "latest": "0.1.0",
                                   "versions": [{"manifest": SHARED}]}], sbase)[0]))

# the publisher's notice: turning on waits for the owner's acceptance, kept once per wording
nbase = work / "notice-co" / "plugins"
NOTICED = {**json.loads(json.dumps(CONTAINER)), "id": "notice-box", "notice": "it may get you banned"}
S.install(NOTICED, source="catalog", base=nbase, extra={"verified": True, "source": "catalog"})
npol = C.Policy(allowed=["*"])
S.configure("notice-box", {"greeting": "hi"}, nbase)
arm("a plugin with a notice is not turned on before the notice is accepted",
    "accept its notice" in raises(MK.enable, "notice-box", True, pol=npol, base=nbase, run=FakeRunner())
    and not S.get("notice-box", nbase)["enabled"])
on = MK.enable("notice-box", True, accepted=True, pol=npol, base=nbase, run=FakeRunner())
arm("accepted, it turns on and the acceptance is kept with its time", on["enabled"] and (on.get("accepted") or {}).get("at"), on)
MK.enable("notice-box", False, pol=npol, base=nbase, run=FakeRunner())
arm("off and on again: the same wording is not asked twice",
    MK.enable("notice-box", True, pol=npol, base=nbase, run=FakeRunner())["enabled"])
MK.enable("notice-box", False, pol=npol, base=nbase, run=FakeRunner())
S.put({**S.get("notice-box", nbase), "manifest": {**NOTICED, "notice": "a new risk"}}, nbase)
arm("a new wording asks again", "accept its notice" in raises(MK.enable, "notice-box", True, pol=npol, base=nbase, run=FakeRunner()))

import shutil  # noqa: E402
shutil.rmtree(work, ignore_errors=True)
print(f"\n{'FAILED (' + str(len(fails)) + '): ' + '; '.join(fails) if fails else 'ALL PASS'}")
sys.exit(1 if fails else 0)
