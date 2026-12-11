#!/usr/bin/env python3
"""Oracle: the floor's channel rail on channel plugins (plan-11860 S3, as channel plugins replaced the token dock and
WhatsApp's QR: ui-review/2026-12-04/PLUGINS-PLAN.md). In-process and hermetic: the observatory app on a fixture
database, the plugin store in a temp folder (ASTRYX_PLUGINS_DIR), the plugin host stubbed at its seam
(astryx.plugins.host.setup_state). Nothing reaches a real channel.
  - GATE: /api/channels is 403 without the owner key; the token, QR and pairing routes are gone (404/405)
  - ROWS: each installed channel plugin is a row: its state is the plugin's own (ready → connected, needs_config →
    needs its settings, pairing → waiting, the host down → unknown, not enabled → off, never asked); the owner's home
    channel says so; the built-ins follow, and the web chat says it carries the un-routed messages only when no home
  - SECRETS: a secret setting, the install token and the host token never appear in the answer
  - E6: the handler never touches the database
"""
import ast
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))

from astryx.security.sqlguard.estate import gate  # noqa: E402
gate('test_floor_s3', REPO, deps=('psycopg', 'asyncpg', 'fastapi', 'httpx'), env=False)   # fixture_db only (sqlsite.sh)
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

fails = 0
O = {"x-obs-key": "test-owner-key"}
ECHO = json.loads((REPO / "tests" / "fixtures" / "plugins" / "echo" / "astryx-plugin.json").read_text())


def arm(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {str(detail)[:500]}"))


def main(tmp: Path):
    from astryx.plugins import host, store
    base = Path(os.environ["ASTRYX_PLUGINS_DIR"])
    store.install(ECHO, base=base)
    store.configure("echo", {"greeting": "hi", "api_key": "sk-floor-SECRET-7788"}, base)
    store.set_enabled("echo", True, base)
    second = json.loads(json.dumps(ECHO))
    second.update(id="relay", name="Relay")
    second["channel"].update(title="Relay", person="rl", thread="rl")
    store.install(second, base=base)                  # installed, not enabled
    (base / "host.token").write_text("host-token-SECRET-4455")
    asked = []
    states = {"echo": {"state": "ready", "detail": "connected as echo"}}

    async def fake_setup(pid):
        asked.append(pid)
        return states.get(pid, {"state": "unknown"})
    host.setup_state = fake_setup

    spec = importlib.util.spec_from_file_location("main", REPO / "observatory" / "api" / "main.py")
    obs = importlib.util.module_from_spec(spec)
    sys.modules["main"] = obs
    spec.loader.exec_module(obs)
    from fastapi.testclient import TestClient
    cl = TestClient(obs.app)
    cl.__enter__()

    arm("GATE: GET /api/channels without the key is 403", cl.get("/api/channels").status_code == 403)
    for m, p in (("POST", "/api/channels/telegram/token"), ("GET", "/api/channels/whatsapp/link"),
                 ("POST", "/api/channels/whatsapp/pair")):
        arm(f"GONE: {m} {p} is no route any more", cl.request(m, p, headers=O, json={"token": "x"}).status_code in (404, 405))

    r = cl.get("/api/channels", headers=O)
    rows = r.json() if r.status_code == 200 else []
    by = {x["channel"]: x for x in rows}
    arm("ROWS: the enabled plugin is connected, from its own setup state", by.get("echo", {}).get("state") == "connected"
        and by["echo"].get("connect") == "plugin" and by["echo"].get("plugin") == "echo" and by["echo"].get("title") == "Echo", rows)
    arm("ROWS: a plugin not enabled is off, and the host is never asked about it",
        by.get("relay", {}).get("state") == "off" and "relay" not in asked, (by.get("relay"), asked))
    arm("ROWS: the built-ins follow, fixed", [x["channel"] for x in rows if x.get("fixed")] == ["web", "canvas", "terminal"], rows)
    arm("ROWS: with no home channel the web chat carries the messages that belong to no conversation",
        "no conversation" in by.get("web", {}).get("shows", ""), by.get("web"))
    text = r.text
    arm("SECRETS: no secret setting, install token or host token in the answer",
        "sk-floor-SECRET" not in text and store.token_of("echo", base) not in text and "host-token-SECRET" not in text)

    for pstate, want in (("needs_config", "not-set"), ("pairing", "not-linked"), ("error", "unknown")):
        states["echo"] = {"state": pstate, "detail": f"the plugin says {pstate}"}
        got = {x["channel"]: x for x in cl.get("/api/channels", headers=O).json()}.get("echo", {})
        arm(f"ROWS: the plugin's {pstate} reads {want}, its own words beside it",
            got.get("state") == want and pstate in got.get("detail", ""), got)

    store.set_home("echo", base)
    states["echo"] = {"state": "ready"}
    got = {x["channel"]: x for x in cl.get("/api/channels", headers=O).json()}
    arm("ROWS: the home channel says so, and the web chat no longer claims the un-routed messages",
        got.get("echo", {}).get("home") is True and "no conversation" not in got.get("web", {}).get("shows", ""), got)

    src = (REPO / "observatory" / "api" / "main.py").read_text()
    tree = ast.parse(src)
    h = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "channels_status"]
    touch = [n.name for n in h if "pool" in {getattr(x, "id", None) for x in ast.walk(n)}]
    arm("E6: the rail's handler never touches the database", len(h) == 1 and not touch, (len(h), touch))
    cl.__exit__(None, None, None)


if __name__ == "__main__":
    try:
        with fixture_db() as fx, tempfile.TemporaryDirectory() as td:
            os.environ["ASTRYX_DSN"] = fx["url"]
            os.environ["OBS_KEY"] = "test-owner-key"
            os.environ["ASTRYX_ORG"] = "fixture.example"
            os.environ["ASTRYX_GATEWAY_PORT"] = "9"
            os.environ["ASTRYX_PLUGINS_DIR"] = str(Path(td) / "plugins")
            os.environ.setdefault("ASTRYX_COG_REGISTRY", str(Path(td) / "absent.json"))
            main(Path(td))
    except FixtureUnavailable as e:                     # no admin DSN reachable: 77 on a committed-only tree, 1 live
        from astryx.security.sqlguard.estate import unavailable
        unavailable("test_floor_s3", REPO, e)
    print(f"{'PASS' if not fails else 'FAIL'}: floor S3 ({fails} failing)")
    sys.exit(1 if fails else 0)
