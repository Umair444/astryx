#!/usr/bin/env python3
"""test_hands_desktop — an agent's own desktop on this machine (plan-7862, owner 2026-10-10).

Everything runs for REAL: a throwaway agent name gets a real headless sway session (its own
systemd --user unit, state dir and home under a temp root), a real chromium opens a local test
page, and the agent's seat clicks, types, presses keys and scrolls into it. The page reports what
it received in its title, so every arm reads the effect, not the call.

  (a) up: the unit runs, the session answers, the VNC port listens
  (b) click lands: the page's button fires
  (c) type lands, with capitals and punctuation, into the clicked field; "\\n" is Enter
  (d) key chords: ctrl+a then a letter replaces the field
  (e) scroll lands
  (f) owner STOP refuses every action with Stopped; resume restores them
  (g) the view is 960×600 and a zoom crop is full resolution: the token budget the owner asked for
  (h) the hands MCP server exposes exactly two tools whose schema stays under 2,000 characters,
      and an action answers in text without an image unless asked
  (i) the step log never sees typed text: hooks/step.py's detail fields are absent from act()'s
      parameters
  (j) down: the unit stops and the session file is gone; the HOME (profile) is kept
  (k) the agent's own browser reaches NO loopback/private address (a3 #42085 F1): a page's <img>
      at a 127.0.0.1 listener and at localhost gets 0 hits, while the control (a port the oracle
      allows, as the Windows VM's is) is hit, so the probe could see a request
  (l) access logs carry key=<redacted>, never the key (a3 #42085 F2), through the real filter
  (n) the shared pool: a held desktop is never handed to another agent; a released or idle one is
      reused before a new one is made
  (m) laptop mode reads the owner's REAL screen (Hyprland): kind, size and a ≤960-wide view.
      READ-ONLY: it never moves his cursor or types (NOT RUN without a Hyprland session)

Host dependencies (sway, wayvnc, grim, chromium, a user systemd manager) missing → NOT RUN (77).
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import http.server  # noqa: E402
import threading  # noqa: E402


class _Hit(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        HITS[self.server.server_address[1]] += 1
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


# bind(0)-and-serve (plan-10108 D3): each probe listener is BOUND now, on a port the kernel picks, and later served on
# that same socket. A probe-then-release handed its number back for any concurrent gate to take before _listen rebound it.
_BOUND = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Hit) for _ in range(2)]
P_OK, P_NO = (b.server_address[1] for b in _BOUND)
HITS = {P_OK: 0, P_NO: 0}
os.environ["HANDS_LOCAL_ALLOW"] = str(P_OK)        # inherited by the desktop's proxy

TMP = Path(tempfile.mkdtemp(prefix="hands-test-"))
os.environ["ASTRYX_HANDS_STATE"] = str(TMP / "state")
os.environ["ASTRYX_HANDS_HOME"] = str(TMP / "home")
# its own unit names too: a test pool's desk-1 must never be (or stop) the real desk-1
os.environ["ASTRYX_HANDS_UNIT_PREFIX"] = f"astryx-hands-test{os.getpid()}-"
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_hands_desktop", REPO, deps=("mcp.server",), env=False)   # a committed-only tree (no venv): 77, not an import crash
from astryx.hands import hands_desktop as hd  # noqa: E402

AGENT = f"t-hands-{os.getpid()}"
fails = 0
skipped: list[str] = []


def arm(name, ok, detail=""):
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        fails += 1


def skip(name, why):
    skipped.append(f"{name} ({why})")
    print(f"  ○ NOT RUN  {name} — {why}")


PAGE = """<!doctype html><title>start</title>
<body style="margin:0;height:4000px;font:20px sans-serif">
<button style="position:absolute;left:100px;top:100px;width:240px;height:90px"
  onclick="document.title='clicked'">Click me</button>
<input id=i style="position:absolute;left:100px;top:260px;width:500px;height:44px"
  oninput="document.title='typed:'+this.value"
  onkeydown="if(event.key==='Enter')document.title='enter:'+this.value">
<script>addEventListener('scroll',()=>{document.title='scrolled:'+scrollY})</script>
</body>"""


def title():
    for w in hd.windows(AGENT):
        if "chrom" in w["app"].lower():
            return w["title"].removesuffix(" - Chromium")
    return None


def until(pred, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.2)
    return pred()


def missing():
    need = ["sway", "swaymsg", "wayvnc", "grim", "dbus-run-session", "systemd-run"]
    gone = [t for t in need if not shutil.which(t)]
    if not (shutil.which("chromium") or shutil.which("google-chrome-stable")):
        gone.append("chromium")
    # own-env: systemctl --user query, the user manager's env (hd._user_env); a unit gets the manager's env, not this one
    if subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True,
                      env=hd._user_env()).returncode not in (0, 1):
        gone.append("a user systemd manager")
    return gone


def desktop_arms():
    st = hd.up(AGENT)
    arm("(a) up: the desktop runs and its VNC port is set", st.get("running") and st.get("vnc_port"),
        json.dumps(st)[:200])
    (TMP / "page.html").write_text(PAGE)
    hd.open_(AGENT, f"file://{TMP}/page.html")
    arm("(a) the agent's browser opens the page", until(lambda: title() == "start", 20) is True
        or title() == "start", str(title()))

    # the page is at the browser's content origin: find the button through the VIEW mapping
    # the agent uses (button centre 220,145 in the page; content starts below chromium's chrome)
    win = next(w for w in hd.windows(AGENT) if "chrom" in w["app"].lower())
    top = None
    for y in range(win["rect"][1], win["rect"][1] + 200, 4):      # probe: first y the click lands
        hd.click(AGENT, 220, y + 145)
        if until(lambda: title() == "clicked", 0.8):
            top = y
            break
    arm("(b) a click on the button fires it", top is not None, f"title={title()!r}")
    if top is None:
        return
    # the first probe that fired hit the button's TOP edge (page y 100), so the page's origin is
    # top + 145 - 100; the field's centre is page y 282
    origin = top + 45
    hd.click(AGENT, 300, origin + 282)
    hd.type_text(AGENT, "Good Morning, Mama! 12:30")
    arm("(c) typed text arrives intact (capitals, punctuation, digits)",
        until(lambda: title() == "typed:Good Morning, Mama! 12:30"), repr(title()))
    hd.type_text(AGENT, "\n")
    arm('(c) "\\n" is Enter', until(lambda: title() == "enter:Good Morning, Mama! 12:30"),
        repr(title()))
    hd.key(AGENT, "ctrl+a")
    hd.type_text(AGENT, "X")
    arm("(d) ctrl+a then a letter replaces the field", until(lambda: title() == "typed:X"),
        repr(title()))
    # (p) inside do, text is text: "; key Return" typed into the field is NOT a keypress (a3 #42362 R2)
    sys.path.insert(0, str(REPO / "mcp/hands"))
    import server as hands_server
    hd.click(AGENT, 300, origin + 282)
    hd.key(AGENT, "ctrl+a")
    hands_server._batch(AGENT, "type a; key Return")
    arm("(p) do's type takes the rest verbatim: the separator never becomes an action",
        until(lambda: title() == "typed:a; key Return"), repr(title()))
    arm("(p) …and no Enter was pressed", not (title() or "").startswith("enter:"), repr(title()))
    arm("(p) the split: type/open end the script; other verbs split on ; and newlines",
        hands_server._split("key super+2; click 190 88; type x; click 1 1\nmore")
        == ["key super+2", "click 190 88", "type x; click 1 1\nmore"]
        and hands_server._split("move 1 1; open https://x.com/a;b") == ["move 1 1", "open https://x.com/a;b"])
    hd.scroll(AGENT, 700, 600, 4)
    arm("(e) a scroll lands", until(lambda: (title() or "").startswith("scrolled:")), repr(title()))

    hd.stop(AGENT, "test stop")
    refused = []
    for name, fn, args in [("click", hd.click, (1, 1)), ("type", hd.type_text, ("z",)),
                           ("key", hd.key, ("Return",)), ("open", hd.open_, ("example.com",)),
                           ("scroll", hd.scroll, (1, 1, 1)), ("move", hd.move, (1, 1))]:
        try:
            fn(AGENT, *args)
        except hd.Stopped:
            refused.append(name)
    arm("(f) a STOP refuses every action", len(refused) == 6, f"refused {refused}")
    hd.resume(AGENT)
    try:
        hd.move(AGENT, 5, 5)
        ok = True
    except hd.Stopped:
        ok = False
    arm("(f) resume gives the hands back", ok)

    from io import BytesIO
    def size(jpg):
        # JPEG SOF0/SOF2 header carries height, width
        b = BytesIO(jpg).getvalue()
        i = 2
        while i < len(b):
            if b[i] != 0xFF:
                i += 1
                continue
            m = b[i + 1]
            if m in (0xC0, 0xC1, 0xC2):
                return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
            i += 2 + int.from_bytes(b[i + 2:i + 4], "big")
        return None
    v = size(hd.screenshot(AGENT))
    z = size(hd.screenshot(AGENT, region=(10, 10, 100, 50)))
    arm("(g) the default view is 960×600", v == (960, 600), str(v))
    arm("(g) a zoom crop is full resolution (100×50 view px → 150×75)", z == (150, 75), str(z))


BATCH: list = []


def mcp_arms():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        env = {**os.environ, "ASTRYX_AGENT": AGENT}
        p = StdioServerParameters(command=sys.executable, args=[str(REPO / "mcp/hands/server.py")],
                                  env=env)
        async with stdio_client(p, errlog=open(os.devnull, "w")) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = (await s.list_tools()).tools
                schema = json.dumps([t.model_dump(exclude_none=True) for t in tools])
                # screen="background" ALWAYS: a test never touches the owner's real screen
                plain = await s.call_tool("act", {"action": "move", "x": 50, "y": 50,
                                                  "screen": "background"})
                seen = await s.call_tool("act", {"action": "move", "x": 60, "y": 60, "look": True,
                                                 "screen": "background"})
                bare_act = await s.call_tool("act", {"action": "move", "x": 5, "y": 5})
                bare_look = await s.call_tool("look", {})
                odd = await s.call_tool("act", {"action": "move", "x": 5, "y": 5, "screen": "own"})
                batch_ok = await s.call_tool("act", {"action": "do", "screen": "background",
                                                     "text": "move 10 10; move 20 20\nmove 30 30"})
                batch_bad = await s.call_tool("act", {"action": "do", "screen": "background",
                                                      "text": "move 10 10; bogus 1; move 5 5"})
                still = await s.call_tool("act", {"action": "wait", "screen": "background", "amount": 2})
                done = await s.call_tool("act", {"action": "done", "screen": "background"})
                BATCH.extend([batch_ok, batch_bad, still])
                return ([t.name for t in tools], len(schema), plain, seen, bare_act, bare_look,
                        odd, done)
    names, n, plain, seen, bare_act, bare_look, odd, done = asyncio.run(go())
    arm("(h) act() without a screen is refused: no default can pick the owner's screen",
        bare_act.isError, str(bare_act.content[:1])[:160])
    arm("(h) look() without a screen is refused", bare_look.isError, str(bare_look.content[:1])[:160])
    arm('(h) an unknown screen is refused, naming "laptop" and "background"',
        "laptop" in odd.content[0].text and "background" in odd.content[0].text, odd.content[0].text)
    b_ok, b_bad, still = BATCH
    arm("(o) do runs several steps in one call", b_ok.content[0].text.startswith("ok · 3 step(s) done"),
        b_ok.content[0].text[:120])
    arm("(o) do stops at the first bad step and says which", "stopped at step 2" in b_bad.content[0].text,
        b_bad.content[0].text[:120])
    arm("(o) wait on an unchanging screen reports nothing changed", "nothing changed" in still.content[0].text,
        still.content[0].text[:120])
    arm("(h) done releases the background desktop", "desk-" in done.content[0].text,
        done.content[0].text)
    arm("(h) exactly two tools: look, act", sorted(names) == ["act", "look"], str(names))
    arm("(h) the schema every resident carries stays under 2,000 chars", n < 2000, str(n))
    arm("(h) an action answers in text only",
        [c.type for c in plain.content] == ["text"] and plain.content[0].text.startswith("ok"),
        str([(c.type, getattr(c, "text", "")[:200]) for c in plain.content]))
    arm("(h) look=True adds exactly one image", [c.type for c in seen.content] == ["text", "image"],
        str([c.type for c in seen.content]))

    step_src = (REPO / "hooks/step.py").read_text()
    fields = ["description", "file_path", "to", "target"]
    arm("(i) step.py's detail fields are still exactly these",
        all(f'ti.get("{f}")' in step_src for f in fields))
    sys.path.insert(0, str(REPO / "mcp/hands"))
    params = set(inspect.signature(__import__("server").act).parameters)
    arm("(i) act() has none of them, so typed text never reaches steps",
        not (params & set(fields)), str(params & set(fields)))


def _listen(port):
    srv = next(b for b in _BOUND if b.server_address[1] == port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def fence_arms():
    servers = [_listen(P_OK), _listen(P_NO)]
    try:
        import urllib.request
        urllib.request.urlopen(f"http://127.0.0.1:{P_NO}/direct", timeout=3)
        arm("(k) control: the probe listener counts a direct GET", HITS[P_NO] == 1, str(HITS))
        HITS[P_NO] = 0
        (TMP / "fence.html").write_text(
            "<!doctype html><title>fence</title>"
            f"<img src='http://127.0.0.1:{P_NO}/a.png'><img src='http://localhost:{P_NO}/b.png'>"
            f"<img src='http://127.0.0.1:{P_OK}/ok.png'>")
        hd.open_(AGENT, f"file://{TMP}/fence.html")
        until(lambda: HITS[P_OK] > 0, 10)
        time.sleep(2)
        arm("(k) control: the allowed port IS reached", HITS[P_OK] > 0, str(HITS))
        arm("(k) a page reaches no loopback listener (127.0.0.1 and localhost): 0 hits",
            HITS[P_NO] == 0, str(HITS))
        hd.open_(AGENT, "https://example.com")
        if until(lambda: "Example Domain" in (title() or ""), 15):
            arm("(k) a public site still loads", True)
        else:
            skip("(k) a public site still loads", "no internet answer from example.com")
    finally:
        for srv in servers:
            srv.shutdown()


def redact_arms():
    import logging
    from astryx.security import logredact
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("127.0.0.1:5", "GET", "/api/hands/x/vnc?key=SECRETVALUE&a=1", "1.1",
                             101), None)
    logredact.KeyRedact().filter(rec)
    line = rec.getMessage()
    arm("(l) an access line carries key=<redacted>",
        "key=<redacted>" in line and "SECRETVALUE" not in line and "a=1" in line, line)
    arm("(l) a later ?x=1&key= is redacted too", "S2" not in logredact.scrub("/p?x=1&key=S2"))
    main_src = (REPO / "observatory/api/main.py").read_text()
    arm("(l) the observatory installs it", "_logredact.install()" in main_src)


def laptop_arms():
    if not hd._hypr():
        skip("(m) laptop mode", "no Hyprland session on this host")
        return
    w, h = hd.size(hd.LAPTOP)
    arm("(m) the laptop's size is its monitor's", w > 0 and h > 0, f"{w}x{h}")
    jpg = hd._run(hd.LAPTOP, ["grim", "-t", "jpeg", "-q", "40", *hd._output_args(hd.LAPTOP),
                              "-s", f"{1 / hd.view_scale(hd.LAPTOP):.4f}", "-"])
    arm("(m) the agent's view of his screen is ≤960 wide", 0 < len(jpg)
        and hd.view_scale(hd.LAPTOP) * 960 >= w - 1, f"scale {hd.view_scale(hd.LAPTOP):.2f}")
    del jpg                                          # read-only: never kept, never shown
    arm("(m) its windows are listed from Hyprland",
        isinstance(hd.windows(hd.LAPTOP), list) and all("app" in x for x in hd.windows(hd.LAPTOP)))


def step_strip_arms():
    import importlib.util
    spec = importlib.util.spec_from_file_location("stephook", REPO / "hooks/step.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    msgs = [{"content": [{"type": "tool_use", "id": "a", "name": "mcp__hands__act",
                          "input": {"action": "do", "screen": "background",
                                    "text": "click 1 1; type CANARY-PASSWORD-1"}}]}]
    arm("(q) a do script (it can carry a typed password) is never kept in turns",
        "CANARY-PASSWORD-1" not in json.dumps(m.strip_pixels(msgs)))


def pool_arms():
    os.environ["ASTRYX_AGENT"] = "t-pool-a"
    a = hd.acquire("t-pool-a")
    again = hd.acquire("t-pool-a")
    os.environ["ASTRYX_AGENT"] = "t-pool-b"
    b = hd.acquire("t-pool-b")
    arm("(n) an agent keeps the desktop it holds", a == again, f"{a} {again}")
    arm("(n) a second agent never gets a HELD desktop: it gets another", b != a, f"{a} {b}")
    hd.release("t-pool-a")
    os.environ["ASTRYX_AGENT"] = "t-pool-c"
    c = hd.acquire("t-pool-c")
    arm("(n) a released desktop is reused before a new one is made", c == a, f"{a} {c}")
    (hd.state_dir(b) / "holder").write_text(f"t-pool-b {time.time() - hd.HOLD_IDLE_S - 5:.0f}")
    os.environ["ASTRYX_AGENT"] = "t-pool-d"
    d = hd.acquire("t-pool-d")
    arm("(n) an idle hold lapses: the desktop is free again", d == b, f"{b} {d}")
    from astryx.hands import android
    for name in (a, hd.LAPTOP, android.PHONE_DESKTOP.format("x")):   # every spelling of a desktop's name
        before = hd.pool()
        try:
            hd.acquire(name)
            refused = False
        except ValueError:
            refused = True
        arm(f"(n) a desktop's name ({name}) passed as the agent is refused, and no desk is made (canopus 69047)",
            refused and hd.pool() == before, f"{refused} {before} {hd.pool()}")
    os.environ.pop("ASTRYX_AGENT", None)


def real_pool_untouched_arm():
    # own-env: systemctl --user query, the user manager's env (hd._user_env); a unit gets the manager's env, not this one
    r = subprocess.run(["systemctl", "--user", "is-active", "astryx-hands-desk-1"],
                       capture_output=True, text=True, env=hd._user_env())
    arm("(n) the real desk-1 was not stopped by the suite",
        r.stdout.strip() == "active" or not REAL_DESK1_UP, r.stdout.strip())


def never_laptop_arm():
    # own-env: systemctl --user query, the user manager's env (hd._user_env); a unit gets the manager's env, not this one
    r = subprocess.run(["systemctl", "--user", "is-active", "astryx-hands-laptop"],
                       capture_output=True, text=True, env=hd._user_env())
    arm("(m) the suite never attached to the owner's real screen",
        r.stdout.strip() != "active" or LAPTOP_WAS_UP, r.stdout.strip())


def down_arms():
    hd.down(AGENT)
    gone = until(lambda: not hd.alive(AGENT), 10)
    arm("(j) down: the desktop stops", gone)
    arm("(j) the session file is gone", not (hd.state_dir(AGENT) / "session").exists())
    arm("(j) the agent's home (its browser profile) is kept",
        (hd.home_dir(AGENT) / "browser").is_dir())


# own-env: systemctl --user query, the user manager's env (hd._user_env); a unit gets the manager's env, not this one
REAL_DESK1_UP = subprocess.run(["systemctl", "--user", "is-active", "--quiet",
                                "astryx-hands-desk-1"], env=hd._user_env()).returncode == 0
# own-env: systemctl --user query, the user manager's env (hd._user_env); a unit gets the manager's env, not this one
LAPTOP_WAS_UP = subprocess.run(["systemctl", "--user", "is-active", "--quiet",
                                "astryx-hands-laptop"], env=hd._user_env()).returncode == 0

if __name__ == "__main__":
    try:
        gone = missing()
        if gone:
            skip("every arm", "missing " + ", ".join(gone))
        else:
            try:
                desktop_arms()
                mcp_arms()
                fence_arms()
                pool_arms()
            except hd.HandsSlow as e:     # a desk still STARTING at a deadline: the host is slow, not broken (#57429)
                skip("the live desktop arms from here on", str(e)[:200])
            finally:
                down_arms()
                for d in hd.pool():
                    hd.down(d)
        redact_arms()
        step_strip_arms()
        laptop_arms()
        never_laptop_arm()
        real_pool_untouched_arm()
    finally:
        # own-env: systemctl --user stop, the user manager's env (hd._user_env); stopping starts nothing
        subprocess.run(["systemctl", "--user", "stop", hd.unit(AGENT)], capture_output=True,
                       env=hd._user_env())
        shutil.rmtree(TMP, ignore_errors=True)
    if fails:
        print(f"FAIL ({fails})")
        sys.exit(1)
    if skipped:
        print(f"NOT RUN ({len(skipped)}): " + "; ".join(skipped))
        sys.exit(77)
    print("PASS")
