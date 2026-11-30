#!/usr/bin/env python3
"""Move a RESIDENT between its tmux body and arun (the agents runtime), and back. The ONLY way a resident moves: each
direction runs in the order that never leaves two ears or none (review pass 17, R4), and refuses what must not move.

    scripts/arun_move.py census           every charter: may it move? (R10: a relay or non-bypass permission mode never does)
    scripts/arun_move.py status <agent>   its entry, its rt row, its ear, its tmux
    scripts/arun_move.py move <agent>     tmux -> arun
    scripts/arun_move.py back <agent>     arun -> tmux
    scripts/arun_move.py restart <agent>  a fresh body on arun, the same session (a deaf ear: the DEAF alarm's fix)
    scripts/arun_move.py stop <agent>     the owner's stop: the body goes down and stays down, its mail waits
    scripts/arun_move.py start <agent>    the owner's start: the body comes back where it lives (tmux or arun)
    scripts/arun_move.py body <agent> '<json>'   resident | standalone on arun: {"mode": "standalone", "keep": "900",
                                          "harness": "...", "model": "...", "credential": "..."} or {"mode": "resident"}

move:  preconditions (a resident charter, permissions bypass, arun up as this user, the ears' token) -> the runtime.json
       entry -> kill the tmux body -> wait until NO ear of it is alive -> spawn.sh renders its home for arun -> put it
       to the hub and adopt its last session (session/load continues the conversation) -> restart the bridge -> wait
       for the warm session AND the new ear.
back:  stop it on arun -> wait until NO ear of it is alive -> retire it -> drop the entry -> restart the bridge ->
       spawn.sh (tmux resumes its transcript, the same session arun continued).
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx import config, paths  # noqa: E402
from astryx.core import arun, charter  # noqa: E402

ESTATE = paths.estate(__file__)
RUNTIME = ESTATE / "runtime.json"
PY = str(REPO / "venv" / "bin" / "python")


def die(msg: str):
    print(f"arun_move: {msg}", file=sys.stderr)
    sys.exit(1)


def wait(pred, deadline: float, what: str) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < deadline:
        if pred():
            return True
        time.sleep(0.5)
    print(f"arun_move: deadline {deadline:.0f}s passed waiting for {what}", file=sys.stderr)
    return False


def ears(agent: str) -> list[int]:
    """pids of every channel server whose ASTRYX_AGENT is this agent (tmux's or arun's), read from /proc."""
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().split(b"\0")
            if not any(c.endswith(b"channel/server.mjs") for c in cmd):
                continue
            env = (d / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if f"ASTRYX_AGENT={agent}".encode() in env:
            out.append(int(d.name))
    return out


def ear_mode(pid: int) -> str:
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return "?"
    return "arun" if b"ASTRYX_EAR=arun" in env else "channel"


def tmux_alive(agent: str) -> bool:
    return subprocess.run(["tmux", "has-session", "-t", f"=ax-{agent}"], capture_output=True).returncode == 0


def runtime() -> dict:
    try:
        return json.loads(RUNTIME.read_text())
    except (OSError, ValueError):
        return {}


def write_runtime(d: dict):
    fd, tmp = tempfile.mkstemp(dir=str(ESTATE), prefix=".runtime.json.")
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(d, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, RUNTIME)


def env() -> dict:
    return config.read_env(ESTATE / ".env")


def hub(token_key: str = "ARUN_CLIENT_TOKEN") -> arun.Hub:
    e = env()
    if not e.get(token_key):
        die(f"no {token_key} in .env")
    return arun.Hub(e.get("ARUN_HUB_URL") or arun.HUB_DEFAULT, e[token_key])


async def agent_row(name: str) -> dict | None:
    return await hub().resource(f"rt://agent/{name}")


def eligible(name: str) -> str | None:
    """None when the agent may move; else why not."""
    p = charter.resolve(name)
    if p is None:
        return "no charter"
    text = p.read_text()
    kind = charter.agent_type(name)
    if kind not in ("resident", "arun"):
        return f"type {kind}"
    if any(line.strip() == "Body: none" for line in text.splitlines()):
        return "Body: none (the org keeps it without a body; that stays as it is)"
    e = runtime().get(name)
    if e and e.get("runtime") == "arun" and not e.get("resident"):
        return "a standalone arun agent, not a resident"
    if any(line.strip() == "Plugin: joined" for line in text.splitlines()):
        return "a plugin-joined session is its own body"
    perm = next((line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("Permissions:")), "")
    if perm:
        return f"Permissions: {perm} (arun answers every permission request allow_once; only bypass residents move)"
    return None


def last_session(name: str) -> str | None:
    """The resident's newest Claude Code session whose transcript exists (what spawn.sh resumes)."""
    tdir = Path.home() / ".claude" / "projects" / str(ESTATE / "homes" / name).replace("/", "-")
    dsn = env().get("ASTRYX_DSN")
    sid = subprocess.run(["psql", dsn, "-Atqc", f"SELECT session_id FROM turns WHERE agent = '{name}' AND session_id IS NOT NULL "
                          "ORDER BY ended_at DESC NULLS LAST LIMIT 1"], capture_output=True, text=True).stdout.strip()
    if sid and (tdir / f"{sid}.jsonl").is_file():
        newest = max(tdir.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, default=None)
        if newest and newest.stem != sid and not newest.name.startswith("agent-") and newest.stat().st_mtime > (tdir / f"{sid}.jsonl").stat().st_mtime:
            return newest.stem
        return sid
    files = sorted((f for f in tdir.glob("*.jsonl") if not f.name.startswith("agent-")), key=lambda f: f.stat().st_mtime)
    return files[-1].stem if files else None


def preflight():
    if subprocess.run(["systemctl", "is-active", "--quiet", "arun"]).returncode != 0:
        die("arun.service is not active")
    user = subprocess.run(["systemctl", "show", "arun", "-p", "User", "--value"], capture_output=True, text=True).stdout.strip()
    if user != os.environ.get("USER", ""):
        die(f"arun.service runs as '{user}', not as {os.environ.get('USER')}: session/load, auto-memory and the tmux rollback "
            "all read this user's ~/.claude (review R7)")
    if not env().get("ARUN_EAR_TOKEN"):
        die("no ARUN_EAR_TOKEN in .env (the ears' own client: arun client <tenant> astryx-ear)")


def restart_bridge():
    subprocess.run(["sudo", "systemctl", "restart", "astryx-arun"], check=True)
    import urllib.request
    wait(lambda: _ok("http://127.0.0.1:8487/health"), 30, "the bridge")


def _ok(url) -> bool:
    import urllib.request
    try:
        return urllib.request.urlopen(url, timeout=2).status == 200
    except OSError:
        return False


def move(name: str):
    why = eligible(name)
    if why:
        die(f"{name} may not move: {why}")
    preflight()
    sid = last_session(name)
    rt = runtime()
    rt[name] = {"runtime": "arun", "resident": True}
    write_runtime(rt)                               # from here spawn.sh and agent_heal never start its tmux again
    print(f"  entry written; resume session: {sid or 'none (a fresh session)'}")
    if tmux_alive(name):
        subprocess.run(["tmux", "kill-session", "-t", f"=ax-{name}"], check=False)
    if not wait(lambda: not tmux_alive(name) and not ears(name), 30, "its tmux body and ear to go"):
        die(f"{name}: an ear is still alive ({ears(name)}); the entry stays (no tmux restarts it); look before retrying")
    print("  tmux body gone, no ear alive")
    out = subprocess.run([str(REPO / "scripts" / "spawn.sh"), name], capture_output=True, text=True)
    print("  " + (out.stdout.strip().splitlines() or ["(spawn said nothing)"])[-1])
    if out.returncode != 0:
        die(f"spawn.sh failed: {out.stderr.strip()[-300:]}")
    args = arun.resident_args(name, charter.resolve(name), rt[name])
    args["stop"] = False
    if sid:
        args["session"] = sid
    r = asyncio.run(hub().tool("agent", args))
    print(f"  put on arun: {r}")
    restart_bridge()
    ok = wait(lambda: any(ear_mode(p) == "arun" for p in ears(name)), 120, "the warm session's ear")
    row = asyncio.run(agent_row(name)) or {}
    print(f"  ear: {ears(name)} ({', '.join(ear_mode(p) for p in ears(name))}); rt: keep={row.get('keep')} "
          f"has_session={row.get('has_session')} stopped={row.get('stopped_at')}")
    if not ok:
        die(f"{name}: no arun ear came up; roll back with: scripts/arun_move.py back {name}")
    print(f"MOVED: {name} runs on arun")


# a turn that ended this way marked its span delivered in arun (close_ok, or quarantine); any other did not
UNCONSUMED = {"stopped", "expired", "error", "timeout", "budget", "infra", "held", None}


async def unconsumed_rows(name: str) -> list[int]:
    """astryx rows the ear handed to arun (delivery.via = arun, rt_id set) that no finished turn consumed: a stop
    mid-turn leaves them delivered here and pending there. They go back to pending so the tmux ear delivers them."""
    import asyncpg
    db = await asyncpg.connect(env()["ASTRYX_DSN"])
    try:
        rows = await db.fetch("SELECT id, (delivery->>'rt_id')::bigint AS rt FROM messages WHERE to_agent = $1 AND status = 'delivered' "
                              "AND delivery->>'via' = 'arun' AND delivery->>'rt_id' ~ '^[0-9]+$' AND delivered_at > now() - interval '14 days'", name)
        if not rows:
            return []
        lo = min(r["rt"] for r in rows)
        spans, before = [], ""
        while True:                                  # newest first; page back until the spans are older than every row
            page = await hub().resource(f"rt://agent/{name}/turns?limit=200{before}") or {}
            turns = page.get("turns") or []
            spans += [(t["from_msg_id"], t["to_msg_id"]) for t in turns if t.get("stop_reason") not in UNCONSUMED]
            if not turns or page.get("next_before") is None or min(t["to_msg_id"] for t in turns) < lo:
                break
            before = f"&before={page['next_before']}"
        back_ids = [r["id"] for r in rows if not any(a <= r["rt"] <= b for a, b in spans)]
        if back_ids:
            # a new generation: if it goes to arun again, it is a fresh rt message under a fresh key (review S4)
            await db.execute("UPDATE messages SET status = 'pending', delivery = delivery || jsonb_build_object('via', 'arun, returned unread on back', "
                             "'arun_gen', coalesce((delivery->>'arun_gen')::int, 0) + 1) WHERE id = ANY($1::bigint[]) AND status = 'delivered'", back_ids)
        return back_ids
    finally:
        await db.close()


def drain(name: str) -> list[int]:
    """A STOPPED agent's work handed back to astryx unread, so the next deliverer (the tmux ear, the bridge, a new ear)
    delivers it ONCE (review pass 20, V1/V2): its pending rt mail is withdrawn first, then every astryx row arun took
    and no finished turn consumed goes back to pending under a new generation."""
    t0 = time.monotonic()
    while True:                                      # withdraw waits for its last turn to end (a stop fences it in <= 1 s)
        try:
            r = asyncio.run(hub().tool("agent", {"name": name, "withdraw": True}))
            break
        except arun.HubError as e:
            if "STOPPED" not in str(e) or time.monotonic() - t0 > 60:
                die(f"{name}: withdraw: {e}")
            time.sleep(1)
    print(f"  arun mail taken back unread: {r.get('withdrawn', 0)}")
    return asyncio.run(unconsumed_rows(name))


def back(name: str):
    if not runtime().get(name, {}).get("resident"):
        die(f"{name} is not a resident on arun")
    print(f"  stop: {asyncio.run(hub().tool('agent', {'name': name, 'stop': True}))}")
    if not wait(lambda: not ears(name), 60, "its arun ear to go"):
        die(f"{name}: its ear is still alive ({ears(name)}) after the stop; it stays stopped, look before retrying")
    returned = drain(name)
    print(f"  wakes arun had not consumed, back to pending for the tmux ear: {returned or 'none'}")
    print(f"  retire: {asyncio.run(hub().tool('agent', {'name': name, 'retire': True}))}")
    rt = runtime()
    rt.pop(name, None)
    write_runtime(rt)
    restart_bridge()
    out = subprocess.run([str(REPO / "scripts" / "spawn.sh"), name], capture_output=True, text=True)
    print("  " + (out.stdout.strip().splitlines() or ["(spawn said nothing)"])[-1])
    if out.returncode != 0 or not wait(lambda: tmux_alive(name), 30, "the tmux body"):
        die(f"spawn.sh: {out.stderr.strip()[-300:]}")
    print(f"BACK: {name} is a tmux resident again")


def restart(name: str):
    if not runtime().get(name, {}).get("resident"):
        die(f"{name} is not a resident on arun")
    if arun.stopped(name, runtime()) or (asyncio.run(agent_row(name)) or {}).get("stopped_at"):
        die(f"{name} is stopped by the owner: a restart never starts it (scripts/arun_move.py start {name})")
    asyncio.run(hub().tool("agent", {"name": name, "stop": True}))
    if not wait(lambda: not ears(name) and not (asyncio.run(agent_row(name)) or {}).get("warm"), 60, "its body to go"):
        die(f"{name}: an ear is still alive ({ears(name)}); it stays stopped")
    time.sleep(12)                                   # the runtime reaps the stopped body's process (10 s grace)
    asyncio.run(hub().tool("agent", {"name": name, "stop": False}))
    if not wait(lambda: any(ear_mode(p) == "arun" for p in ears(name)), 120, "the new ear"):
        die(f"{name}: no ear came back; scripts/arun_move.py back {name}")
    print(f"RESTARTED: {name} (ear {ears(name)})")


# the console the owner is typing into while seed is a tmux body: stopping it from a screen ends that conversation
def _console(name: str) -> bool:
    return name == "seed" and tmux_alive(name)


def stop(name: str, force: bool = False):
    if charter.resolve(name) is None:
        die(f"{name}: no charter")
    if _console(name) and not force:
        die("seed's tmux body is the owner's console: stop it there (or pass --force)")
    rt = runtime()
    rt[name] = {**rt.get(name, {}), "stopped": True}
    write_runtime(rt)                                # from here no spawn.sh caller brings a tmux body back
    if rt[name].get("runtime") == "arun":
        print(f"  arun: {asyncio.run(hub().tool('agent', {'name': name, 'stop': True}))}")
    elif tmux_alive(name):
        subprocess.run(["tmux", "kill-session", "-t", f"=ax-{name}"], check=False)
    if not wait(lambda: not tmux_alive(name) and not ears(name), 60, "its body to go"):
        die(f"{name}: an ear is still alive ({ears(name)}); it is marked stopped, look before retrying")
    print(f"STOPPED: {name}")


def start(name: str):
    rt = runtime()
    e = {k: v for k, v in rt.get(name, {}).items() if k != "stopped"}
    if e:
        rt[name] = e
    else:
        rt.pop(name, None)
    write_runtime(rt)
    if e.get("runtime") == "arun":
        print(f"  arun: {asyncio.run(hub().tool('agent', {'name': name, 'stop': False}))}")
        if e.get("resident") and not wait(lambda: any(ear_mode(p) == "arun" for p in ears(name)), 120, "its ear"):
            die(f"{name}: no ear came back; scripts/arun_move.py restart {name}")
    else:
        out = subprocess.run([str(REPO / "scripts" / "spawn.sh"), "--force", name], capture_output=True, text=True)
        print("  " + (out.stdout.strip().splitlines() or ["(spawn said nothing)"])[-1])
        if out.returncode != 0:
            die(f"spawn.sh: {out.stderr.strip()[-300:]}")
    print(f"STARTED: {name}")


KEEP_OK = ("turn", "default")


def body(name: str, spec: str):
    """Change what an agent's body is on arun: a RESIDENT (its home, forever) or a STANDALONE (its charter as the prompt,
    the harness/model/credential named, kept warm `keep` after a turn). A tmux resident moves to arun first (move)."""
    try:
        want = json.loads(spec)
    except ValueError:
        die("the body is a JSON object")
    mode = want.get("mode")
    if not (runtime().get(name) or {}).get("runtime") == "arun":
        move(name)                                   # a tmux resident comes to arun first, by the one ordered path
        if mode == "resident":
            return
    e = runtime()[name]
    preflight()
    if mode == "resident":
        if e.get("resident"):
            print(f"{name} is already a resident")
            return
        # one deliverer at every moment (V2): the standalone stops and its work comes back unread, the bridge lets go of
        # its rows (restarted with the resident entry), and only then does the home render and the ear start
        asyncio.run(hub().tool("agent", {"name": name, "stop": True}))
        returned = drain(name)
        print(f"  mail the standalone had not consumed, back to pending for its ear: {returned or 'none'}")
        rt = runtime()
        rt[name] = {"runtime": "arun", "resident": True, **({"stopped": True} if e.get("stopped") else {})}
        write_runtime(rt)
        restart_bridge()
        out = subprocess.run([str(REPO / "scripts" / "spawn.sh"), name], capture_output=True, text=True)   # renders its home, marks its ear
        if out.returncode != 0:
            die(f"spawn.sh: {out.stderr.strip()[-300:]}")
        args = arun.body_args(name, charter.resolve(name), rt[name])
        if not e.get("stopped"):
            args["stop"] = False
        print(f"  put: {asyncio.run(hub().tool('agent', args))}")
        if not e.get("stopped") and not wait(lambda: any(ear_mode(p) == "arun" for p in ears(name)), 120, "its ear"):
            die(f"{name}: no ear came up; scripts/arun_move.py restart {name}")
        print(f"BODY: {name} is a resident on arun")
        return
    if mode != "standalone":
        die('mode is "resident" or "standalone"')
    keep = str(want.get("keep") or "default")
    if keep not in KEEP_OK and not (keep.isdigit() and 0 < int(keep) <= 7 * 86400):
        die("keep is turn, default, or seconds (at most a week); forever is a resident")
    new = {"runtime": "arun", "keep": keep, **{k: want[k] for k in ("harness", "model", "credential") if want.get(k)},
           **({"stopped": True} if e.get("stopped") else {})}
    if not new.get("harness") or not new.get("model"):
        prev = asyncio.run(agent_row(name)) or {}
        new.setdefault("harness", e.get("harness") or ("" if e.get("resident") else prev.get("harness")))
        new.setdefault("model", e.get("model") or prev.get("model"))
    if not new.get("harness") or new["harness"] == arun.RESIDENT_HARNESS:
        die("a standalone needs its harness (a resident's claude-resident is a home's body): name one from rt://harnesses")
    was_resident = e.get("resident")
    if was_resident:
        # its ear goes first, so no row is delivered by two (the bridge takes them over after its restart)
        asyncio.run(hub().tool("agent", {"name": name, "stop": True}))
        if not wait(lambda: not ears(name), 60, "its ear to go"):
            die(f"{name}: its ear is still alive ({ears(name)}); it stays stopped as a resident, look before retrying")
        returned = drain(name)
        print(f"  wakes arun had not consumed, back to pending for the bridge: {returned or 'none'}")
    rt = runtime()
    rt[name] = new
    write_runtime(rt)
    args = arun.body_args(name, charter.resolve(name), new)
    if was_resident and not new.get("stopped"):
        args["stop"] = False
    print(f"  put: {asyncio.run(hub().tool('agent', args))}")
    if was_resident:
        restart_bridge()
    print(f"BODY: {name} is standalone on arun (keep {keep})")


def status(name: str):
    e = runtime().get(name)
    row = asyncio.run(agent_row(name)) if e else None
    print(json.dumps({"entry": e, "tmux": tmux_alive(name), "ears": {p: ear_mode(p) for p in ears(name)},
                      "rt": {k: (row or {}).get(k) for k in ("harness", "model", "keep", "has_session", "stopped_at")} if row else None},
                     indent=2))


def census():
    for n in charter.roster():
        why = eligible(n)
        print(f"{'may move' if why is None else 'stays   '}  {n}{'' if why is None else '  (' + why + ')'}")


if __name__ == "__main__":
    cmd, arg = (sys.argv[1:] + ["", ""])[:2]
    if cmd == "census":
        census()
    elif cmd == "body" and arun.NAME.match(arg or "") and len(sys.argv) == 4:
        body(arg, sys.argv[3])
    elif cmd == "stop" and arun.NAME.match(arg or ""):
        stop(arg, force="--force" in sys.argv[3:])
    elif cmd in ("move", "back", "status", "restart", "start") and arun.NAME.match(arg or ""):
        {"move": move, "back": back, "status": status, "restart": restart, "start": start}[cmd](arg)
    else:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        sys.exit(2)
