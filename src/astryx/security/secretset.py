"""The org's ONE answer to "what is secret here?" (plan-5497 S0).

Every consumer imports it, never copies it: step.py's writer redaction, the PreToolUse guard,
the at-rest sweeper and plan-4918's branch_check precondition. Four hand-kept lists would drift
apart; this derives the set from the holders themselves, at the moment of use.

POLARITY (fail-safe): every .env value is a secret unless its KEY is on NOT_SECRET. A new key
nobody classified is therefore guarded, never exposed. A URL value is not secret as a whole: its
password and its query values are (a DSN's host and database are config, a capability URL's
`key=` is not).

  secret_set()  -> [Secret(name, value, forms)]   .env ∪ ~/.pgpass passwords, raw + URL-encoded
  redact(obj)   -> obj with every form replaced by "[redacted:<name>]", walking str/list/dict
  scan(text)    -> {name: count}, never a value
  holders()     -> the declared holder manifest (src/astryx/data/secret_holders.json)
  undeclared()  -> secret-bearing files under the manifest's scan_roots that it does not list

A value shorter than MIN_LEN is not matched (a 4-char "secret" would redact ordinary words). It
is REPORTED by unguardable(), not silently dropped. Nothing here ever prints a value.
"""
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves (goal 10224 S4)
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
from astryx.paths import repo_root  # noqa: E402
from astryx import config, paths  # noqa: E402
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import NamedTuple

REPO = repo_root(__file__)
ENV_FILE = paths.estate(__file__) / ".env"
PGPASS_FILE = Path(os.environ.get("PGPASSFILE") or Path.home() / ".pgpass")
MIN_LEN = 8

# Keys whose values are configuration, not credentials. Adding a key here is a claim that its
# value grants nothing; the oracle holds every such value to "contains no secret".
NOT_SECRET = frozenset({
    "WA_CLI", "WA_DATA_HOST", "WA_DATA_CTR", "ASTRYX_ORG", "ASTRYX_URL", "TG_API_BASE",
    "GROWBOT_BODY_URL", "ASTRYX_NODE",
    # hearing (plan-8674 S1): switches and tuning for the ear; none is a credential
    "EAR_ENABLED", "EAR_ROOM", "EAR_STT_BACKEND", "EAR_STT_MODEL", "EAR_STT_BEAM", "EAR_TTL_DAYS", "EAR_QUEUE_MAX",
    # mail (src/astryx/mail.py): the login's name and the servers are identifiers and locations. MAIL_PASSWORD stays secret,
    # and so does MAIL_FROM: the address is often a person's own, and stays out of logs (abstractor-1 80659)
    "MAIL_USER", "MAIL_SMTP", "MAIL_IMAP", "MAIL_SECURITY",
    # distribution (plan-10224): which repo is upstream and whether this org IS it, the federation relay's
    # public URL, and the docker bridge address; switches and public locations, none grants anything
    "ASTRYX_UPSTREAM", "ASTRYX_UPSTREAM_ROLE", "ASTRYX_RELAY", "ASTRYX_DOCKER_HOST_IP",
    # android (plan-8675): an opt-in switch, the operator's licence acknowledgement (a plain word), where the SDK
    # lives and the phone's name; none grants anything. The licence value blocked ordinary prose (painter #57417)
    "ANDROID_ENABLED", "ANDROID_SDK_LICENSE", "ANDROID_SDK_ROOT", "ANDROID_AVD",
    # a URL query value is secret by default; these name ONE parameter ("<KEY>:<param>") whose
    # value is an ordinary word (it appears in the tree's own code) and grants nothing
    "AUTOREMOTE_GETLOC_URL:message",
    # sms (bridges/providers/sms.py): where the gateway queue lives and how much a day; the Jupyter host:port has no
    # token in it, and every seat names that same host:port in its jupyter_* calls (db 13307: guarding it blocked them)
    "SMS_JUPYTER", "SMS_ETL_DIR", "SMS_DB", "SMS_SHORTCODE", "SMS_IPADDRESS", "SMS_TABLE", "SMS_DAILY_CAP",
    "EMAIL_DAILY_CAP",
    # etl (mcp/etl): the ETL box's repo path, its Task Scheduler folder, where prefect.exe and git.exe live, and the creds
    # KEY (a name) of Prefect's database; locations, none grants anything. Guarding the repo path refused every seat's
    # jupyter_run that named it (etl-architect 14945)
    "ETL_ROOT", "ETL_TASK_FOLDER", "ETL_PREFECT", "ETL_GIT", "ETL_PF_KEY",
    # whatsapp (bridges/whatsapp.py): our own linked number and LID, the ids a group tags us by; public identities
    # (owner 11-15: our users' numbers and jids are not secret), and every agent's group messages carry them
    "WA_SELF_IDS",
})


# URL keys whose URL is CONFIGURATION (host, port, database): the URL is not guarded whole, but its
# password and query values still are. Every OTHER URL key is guarded whole, plus its parts: a token
# can sit in a path (a webhook) or in the userinfo username, and "no password, no query" is not
# evidence of "no secret" (a2 #28956 B1). After S1c these DSNs carry no password at all.
URL_CONFIG = frozenset({"ASTRYX_DSN", "GEOLOC_DSN", "OBSERVER_DSN"})


class Secret(NamedTuple):
    name: str               # "ASTRYX_DSN:password", "OPENAI_API_KEY", "pgpass:localhost:5432:*:genesis"
    value: str
    forms: tuple            # the byte-for-byte spellings a copy can take


def _forms(v: str) -> tuple:
    # raw, URL-encoded (a DSN), and JSON-escaped (a transcript line doubles a backslash)
    out = {v, urllib.parse.quote(v, safe=""), urllib.parse.quote_plus(v), json.dumps(v)[1:-1]}
    return tuple(sorted(f for f in out if f))


def _env_pairs(path) -> list[tuple[str, str]]:
    pairs = []
    for line in Path(path).read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.removeprefix("export ").strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        pairs.append((k, v))
    return pairs


def _url_parts(k: str, v: str) -> list[tuple[str, str]] | None:
    """The secret parts of a URL value, or None when v is not a URL."""
    if "://" not in v:
        return None
    p = urllib.parse.urlsplit(v)
    out = []
    if p.password:
        out.append((f"{k}:password", urllib.parse.unquote(p.password)))
    for qk, qv in urllib.parse.parse_qsl(p.query, keep_blank_values=False):
        out.append((f"{k}:{qk}", qv))
    return out


def _pgpass_pairs(path) -> list[tuple[str, str]]:
    out = []
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # host:port:db:user:password — ':' and '\' are backslash-escaped inside fields
        fields = re.split(r"(?<!\\):", line, maxsplit=4)
        if len(fields) == 5:
            pw = fields[4].replace("\\:", ":").replace("\\\\", "\\")
            out.append(("pgpass:" + ":".join(fields[:4]), pw))
    return out


def _raw(env_file=None, pgpass_file=None) -> list[tuple[str, str]]:
    """(name, value) for every secret the holders declare. Raises if .env is unreadable: the
    CALLER picks the polarity (a writer drops what it can't clean; a guard allows and logs)."""
    pairs = []
    for k, v in _env_pairs(env_file or ENV_FILE):
        if k in NOT_SECRET or not v:
            continue
        parts = _url_parts(k, v)
        if parts is None:
            pairs.append((k, v))
        else:
            # FAIL-SAFE (a2 #28956 B1): an unclassified URL is guarded WHOLE, and its password and
            # query values too (so a copy of just the token is caught). Only a URL_CONFIG key gives
            # up whole-URL guarding, and only that: its password and query values stay guarded.
            if k not in URL_CONFIG:
                pairs.append((k, v))
                u = urllib.parse.urlsplit(v).username
                if u:                                     # a token as the userinfo username
                    pairs.append((f"{k}:username", urllib.parse.unquote(u)))
            pairs.extend((n, pv) for n, pv in parts if n not in NOT_SECRET)
    pp = Path(pgpass_file or PGPASS_FILE)
    if pp.exists():
        pairs.extend(_pgpass_pairs(pp))
    return pairs


def secret_set(env_file=None, pgpass_file=None) -> list[Secret]:
    """Every guardable secret, longest first (so a secret containing another redacts whole).
    Same value under two names (GEOLOC_DSN and ASTRYX_DSN share a password) is kept once, under
    the first name."""
    seen, out = set(), []
    for name, v in _raw(env_file, pgpass_file):
        if len(v) < MIN_LEN or v in seen:
            continue
        seen.add(v)
        out.append(Secret(name, v, _forms(v)))
    return sorted(out, key=lambda s: -len(s.value))


def unguardable(env_file=None, pgpass_file=None) -> list[str]:
    """Names of declared secrets too short to match safely. Reported, never silently dropped."""
    return sorted({n for n, v in _raw(env_file, pgpass_file) if v and len(v) < MIN_LEN})


def marker(name: str) -> str:
    return f"[redacted:{name}]"


def redact(obj, secrets=None):
    """obj with every form of every secret replaced by its marker. Walks str / list / tuple /
    dict (keys too). Anything else is returned as is."""
    secrets = secret_set() if secrets is None else secrets
    pairs = [(f, marker(s.name)) for s in secrets for f in s.forms]
    pairs.sort(key=lambda p: -len(p[0]))

    def walk(o):
        if isinstance(o, str):
            for f, m in pairs:
                if f in o:
                    o = o.replace(f, m)
            return o
        if isinstance(o, dict):
            return {walk(k): walk(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return type(o)(walk(x) for x in o)
        return o

    return walk(obj)


def scan(text: str, secrets=None) -> dict[str, int]:
    """{secret name: occurrences} in text. Counts only; a value is never returned."""
    secrets = secret_set() if secrets is None else secrets
    out = {}
    for s in secrets:
        n = sum(text.count(f) for f in s.forms)
        if n:
            out[s.name] = n
    return out


HOLDERS_FILE = repo_root(__file__) / "src/astryx/data/secret_holders.json"


def holders(path=None) -> dict:
    return json.loads(Path(path or HOLDERS_FILE).read_text())


def _expand(p: str, root: Path = REPO) -> list[Path]:
    import fnmatch
    import glob
    p = os.path.expanduser(p.replace("{uid}", str(os.getuid())))
    p = p if os.path.isabs(p) else str(root / p)
    if "**" not in p:
        return [Path(x) for x in sorted(glob.glob(p))]
    # walk WITHOUT following symlinks: a scratch tree links venv/ and the estate in, and a glob
    # that followed them would scan the whole org (and call a link to a holder a copy)
    base, _, pat = p.partition("**")
    pat = pat.lstrip("/")
    out = []
    for dp, dns, fns in os.walk(base or "/", followlinks=False):
        for n in fns:
            if fnmatch.fnmatch(n, pat):
                out.append(Path(dp) / n)
    return sorted(out)


def undeclared(secrets=None, manifest=None, root: Path = REPO) -> dict[str, list[str]]:
    """{file: [secret names]} for every file under scan_roots that holds a secret but is not a
    declared holder. Names only. This is the independent reading the manifest is checked against:
    the manifest is what we SAY; this is what the disk HOLDS."""
    secrets = secret_set() if secrets is None else secrets
    m = manifest or holders()
    declared = {str(x) for h in m["holders"] + m.get("expiring", [])
                for x in _expand(h["path"], root)}
    declared |= {str(Path(x).resolve()) for x in declared}
    out = {}
    for pattern in m["scan_roots"]:
        for f in _expand(pattern, root):
            if not f.is_file() or str(f) in declared:
                continue
            if f.is_symlink() and str(f.resolve()) in declared:
                continue                                  # a link to a holder is not a copy
            try:
                hits = scan(f.read_text(errors="replace"), secrets)
            except OSError:
                continue
            if hits:
                out[str(f)] = sorted(hits)
    return out


UNIT_DIRS = (paths.estate(__file__) / "units", Path("/etc/systemd/system"), Path.home() / ".config/systemd/user")


def env_file_units(secrets=None) -> dict[str, list[str]]:
    """{"unit-env:<unit>": [secret names]} for every systemd unit whose EnvironmentFile holds a
    declared secret. Such a unit's PROCESS ENVIRON is a holder (readable at /proc/<pid>/environ
    by this uid), and a file scan can't see it (a2 #28956 B2)."""
    secrets = secret_set() if secrets is None else secrets
    out = {}
    for d in UNIT_DIRS:
        if not d.is_dir():
            continue
        for u in sorted(d.glob("*.service")):
            try:
                text = u.read_text(errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                if not line.startswith("EnvironmentFile="):
                    continue
                f = Path(os.path.expanduser(line.split("=", 1)[1].strip().lstrip("-")))
                try:
                    hits = scan(f.read_text(errors="replace"), secrets) if f.is_file() else {}
                except OSError:
                    hits = {}
                if hits:
                    out.setdefault(f"unit-env:{u.name}", [])
                    out[f"unit-env:{u.name}"] = sorted(set(out[f"unit-env:{u.name}"]) | set(hits))
    return out


def undeclared_unit_envs(secrets=None, manifest=None) -> dict[str, list[str]]:
    m = manifest or holders()
    declared = {h["path"] for h in m["holders"] + m.get("expiring", [])}
    return {k: v for k, v in env_file_units(secrets).items() if k not in declared}


CONSUMER_ENABLED = frozenset({"enabled", "enabled-runtime", "static", "alias", "indirect", "generated"})
CONSUMER_ACTIVE = frozenset({"active", "activating", "reloading", "deactivating", "failed"})


def _unit_states(names: list[str]) -> dict[str, tuple[str, str]] | str:
    """{unit: (is-enabled, is-active)}, or a string saying why systemd can't be asked."""
    import subprocess
    out = {}
    for verb in ("is-enabled", "is-active"):
        try:
            r = subprocess.run(["systemctl", verb, *names], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"systemctl unavailable ({type(e).__name__})"
        states = r.stdout.split()
        if len(states) != len(names):                     # no bus: "Failed to connect" on stderr
            return "systemd not reachable from here"
        for n, st in zip(names, states):
            out.setdefault(n, ["", ""])[0 if verb == "is-enabled" else 1] = st
    return {n: tuple(v) for n, v in out.items()}


def units_using(path: Path) -> tuple[list[str], str | None]:
    """(CONSUMER units whose EnvironmentFile is `path`, why-unknown). A consumer is keyed on DECLARED
    intent, never on current liveness: a unit whose non-optional EnvironmentFile vanished goes
    `failed` on its next start, and a liveness key would then drop it and read NOT SEARCHED, the
    dark direction one step late (a2 #33642). So a unit counts unless it is disabled AND inactive;
    `failed` counts (it is the consumer reporting the file gone)."""
    names = []
    for d in UNIT_DIRS:
        if not d.is_dir():
            continue
        for u in sorted(d.glob("*.service")):
            try:
                lines = u.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                if line.startswith("EnvironmentFile="):
                    f = os.path.expanduser(line.split("=", 1)[1].strip().lstrip("-"))
                    # realpath BOTH sides: a symlinked ~/.config must not hide the consumer (a2 #33644)
                    if os.path.realpath(f) == os.path.realpath(path) and u.name not in names:
                        names.append(u.name)
    if not names:
        return [], None
    states = _unit_states(names)
    if isinstance(states, str):
        return [], states
    return [n for n in names
            if states[n][0] in CONSUMER_ENABLED or states[n][1] in CONSUMER_ACTIVE], None


def derived_status(manifest=None, root: Path = REPO) -> tuple[dict, dict]:
    """(drift, not_searched). drift = {holder: [keys that differ | "missing copy/source"]};
    not_searched = {holder: why}. An OUT-OF-TREE copy that is absent is NOT SEARCHED (a sandbox or a
    fresh host that doesn't carry it, seed #33639) UNLESS an ACTIVE unit loads it: then its absence is
    a live consumer reading a vanished file, and it is DRIFT (the dark-guard direction). An in-tree
    copy that is absent is always drift."""
    m = manifest or holders()
    drift, not_searched = {}, {}
    for h in m["holders"] + m.get("expiring", []):
        for src, keys in (h.get("derived_from") or {}).items():
            copies = _expand(h["path"], root)
            sources = _expand(src, root)
            if not copies:
                # realpath: a HOME like ".../tree/../home" must not read as inside the tree
                raw = Path(os.path.realpath(os.path.expanduser(h["path"])))
                out_of_tree = os.path.isabs(os.path.expanduser(h["path"])) and \
                    Path(os.path.realpath(REPO)) not in raw.parents
                if out_of_tree:
                    users, unknown = units_using(raw)
                    if users:
                        drift[h["path"]] = [f"missing copy, but consumer unit(s) load it: {users}"]
                    else:
                        not_searched[h["path"]] = unknown or "absent here, and no enabled or live unit loads it"
                    continue
            if not copies or not sources:
                drift[h["path"]] = [f"missing {'copy' if not copies else 'source'}"]
                continue
            have = dict(_env_pairs(copies[0]))
            want = dict(_env_pairs(sources[0]))
            bad = sorted(k for k in keys if have.get(k) != want.get(k) or k not in want)
            if bad:
                drift[h["path"]] = bad
    return drift, not_searched


def derived_drift(manifest=None, root: Path = REPO) -> dict[str, list[str]]:
    """{holder: [keys whose value differs from their source]} for every holder that declares
    `derived_from`. A hand-derived copy with no writer is a second authority: this makes its drift
    loud. Values are compared in-process and never returned (a2 #29236). Out-of-tree copies absent
    for lack of an environment are in derived_status()'s not_searched, not here."""
    return derived_status(manifest, root)[0]
