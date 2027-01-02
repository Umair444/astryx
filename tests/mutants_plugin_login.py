"""Authored mutants for signing in at a plugin's publisher (goal 12922): each wall taken down has to be noticed. Tree form.

    venv/bin/python devtools/mutation_probe.py tests/mutants_plugin_login.py
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LOGIN, ROAD = "src/astryx/plugins/login.py", "src/astryx/plugins/publisher.py"
GATE, API = "src/astryx/plugins/gateway.py", "observatory/api/plugins.py"
ORACLE, PAGE = REPO / "tests" / "test_plugin_login.py", REPO / "tests" / "test_plugins_api.py"
TIMEOUT = 120

MUTANTS = {
    "A1 any domain may sign the owner in": (ROAD, "domain(u.hostname) != domain(p.hostname)", "False"),
    "A2 a shared domain's tenants are one company": (ROAD, "PublicSuffixList()", "PublicSuffixList(only_icann=True)"),
    "A3 a description's addresses go unchecked": (ROAD, '(why := own(meta.get(k), url))', '(why := "")'),
    "A4 a description of another resource is taken": (ROAD, 'if not _same(about.get("resource"), url):', "if False:"),
    "A5 an issuer that isn't the one named is taken": (ROAD, 'if not _same(meta.get("issuer"), issuer):', "if False:"),
    "B1 a private address is reached": (ROAD, "if not all(ipaddress.ip_address(a).is_global for a in found):", "if False:"),
    "B2 connected by name, looked up again": (ROAD, "request.url.copy_with(host=found[0])", "request.url"),
    "C1 a sign-in can be used twice": (LOGIN, 'return s.pop("signing_in") if', 'return s["signing_in"] if'),
    "C2 anybody's state will do": (LOGIN, 'hmac.compare_digest(got.get("state", "").encode(), row["state"].encode())', "True"),
    "C3 it never runs out": (LOGIN, 'row["until"] < time.time()', "False"),
    "C4 it may land anywhere (the mix-up)": (LOGIN, 'not landed.startswith(row["redirect"] + "&")', "False"),
    "C5 a wrong issuer is taken": (LOGIN, 'and got.get("iss") != row["issuer"]:', "and False:"),
    "C6 a missing issuer is taken": (LOGIN, '(row["names_issuer"] or "iss" in got)', '("iss" in got)'),
    "D1 carried to a moved url": (LOGIN, '    if rec["url"] != url:\n        raise Refused(f"{pid} moved', '    if False:\n        raise Refused(f"{pid} moved'),
    "D2 renewed by every process at once": (LOGIN, "fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)", "pass"),
    "D3 ended there, still kept here": (LOGIN, "        elif over:\n", "        elif False:\n"),
    "D4 a 401 elsewhere throws the new tokens away": (LOGIN, '_record(pid).get("refresh") != rec["refresh"]', "_record(pid) != rec"),
    "D5 signed out, and signed in again by a renewal": (LOGIN, '_record(pid).get("refresh") != rec["refresh"]', "False"),
    "D6 a caller that gives up leaves a thread waiting": (LOGIN, "                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "                await asyncio.to_thread(fcntl.flock, f, fcntl.LOCK_EX)\n"),
    "E1 a 401 leaves the token as good": (GATE, "if r.status_code == 401:", "if False:"),
    "E2 a person's call carries the org's sign-in": (GATE, 'ours = D.carries_login(caller.get("entity", ""))', "ours = True"),
    "E3 any 403 is the sign-in's": (GATE, '"insufficient_scope" in r.headers.get("www-authenticate", "")', "True"),
    "G1 every plugin call needs the sign-in's packages": (LOGIN, "from . import decide as D, store\n", "from . import decide as D, store\nimport httpx\n"),
    "G2 a missing package crashes the call": (LOGIN, "except ImportError as e:", "except ZeroDivisionError as e:"),
    "G3 the page needs the suffix list": (LOGIN, "except PackageNotFoundError:", "except ZeroDivisionError:", PAGE),
    "D7 signed out here, and silent that it may live on there": (LOGIN, "        if status != 200:\n", "        if False:\n"),
    "F1 sent back to any origin": (API, "if not re.fullmatch(", "if False and not re.fullmatch(", PAGE),
    "F2 this machine too, when a front is declared": (API, "if origin != site:", "if False:", PAGE),
    "F4 another org's page, declared by mistake, is taken": (API, "if room and at.path != room:", "if False:", PAGE),
    "F3 the key finishes a sign-in": (API, "async def oauth_finish(request: Request, pid: str, body: Landed):\n    if (d := _deny_decide(request)):", "async def oauth_finish(request: Request, pid: str, body: Landed):\n    if (d := _deny(request)):", PAGE),
}
