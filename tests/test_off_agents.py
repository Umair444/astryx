"""Oracle: an alarm is never left with an agent nobody runs (pulse.reader, addressed, post, relayed; charter.is_on).

  O  who is on: a body and no `Body: none`, not held down in runtime.json; gone or unreadable is not on
  R  who hears: the agent, else the seed, else the owner; when the tree can't be asked at all, the agent as before
  P  through the pulse on a fixture database: a switched-off agent's check wakes the seed, naming whose it is; its ctx.say
     wakes to agents too, and the owner's and other orgs' are never touched; its recurring heartbeat waits, a one-shot is heard
  U  an unread alarm: one row, the first text and the newest with its time; a watch's row is left alone; once read, a new row

Run: venv/bin/python tests/test_off_agents.py · Exit 0 · 1 · 77 (no fixture database: P and U are not run)"""
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx.core import arun, charter  # noqa: E402
from astryx.pulse import pulse  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    FAILS.extend([] if ok else [name])


T = Path(tempfile.mkdtemp(prefix="off-agents-"))
AGENTS = T / "agents"
ON, OFF = "# x\nRank: 1\n\n## Identity\nBody: none is a line I once wrote\n", "# x\nBody: none\n\n## Identity\n"


def charters(**text):
    for name, body in text.items():
        (AGENTS / name).mkdir(parents=True, exist_ok=True)
        (AGENTS / name / f"{name}.md").write_text(body)


charters(seed=ON, cook=ON, held=ON, watch=OFF)
real_on, real_stopped = charter.is_on, arun.stopped
arun.stopped = lambda name, runtime=None: name == "held"
arm("O on, switched off in its charter, held down by the owner, and no charter at all",
    [real_on(n, AGENTS) for n in ("cook", "watch", "held", "ghost")] == [True, False, False, False])
charters(twin=ON)
(AGENTS / "group" / "twin").mkdir(parents=True)
(AGENTS / "group" / "twin" / "twin.md").write_text(ON)
arm("O a name two charters claim is not on (never a crash)", real_on("twin", AGENTS) is False)

charter.is_on = lambda name, agents_dir=AGENTS: real_on(name, AGENTS)
arm("R itself when on, the seed when off or gone", [pulse.reader(n) for n in ("cook", "watch", "ghost")] == ["cook", "seed", "seed"])
charters(seed=OFF)
pulse.reader.cache_clear()
arm("R with the seed off too, the owner", [pulse.reader(n) for n in ("cook", "watch", "seed")] == ["cook", "owner", "owner"])
charters(seed=ON)


def broken(*_a):
    raise ImportError("half-written checkout")


pulse.reader.cache_clear()
good, charter.is_on = charter.is_on, broken
arm("R a tree that can't be asked changes nothing", pulse.reader("watch") == "watch")
charter.is_on = good
pulse.reader.cache_clear()
pulse._residents = {"seed", "cook", "held", "watch", "twin"}
say = {"from_agent": "pulse", "body": "hi", "to_org": "local", "thread": "t"}
arm("P a check's own wake to an agent who is off goes to the seed, naming who it was for",
    pulse.relayed({**say, "to_agent": "watch"}) == {**say, "to_agent": "seed", "body": "(for watch, who is off) hi"})
arm("P ...the owner's, a guest's and another org's are never touched", all(
    pulse.relayed(w) == w for w in ({**say, "to_agent": "owner"}, {**say, "to_agent": "wa-1"}, {**say, "to_agent": "cook"},
                                    {**say, "to_agent": "watch", "to_org": "peer"})))

try:
    import psycopg
    from astryx.security.sqlguard.fixture import fixture_db
    fxcm = fixture_db()
    fx = fxcm.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    sys.exit(1 if FAILS else 77)
try:
    os.environ["ASTRYX_DSN"] = fx["dsn"]  # org-home: fixture-bound: the test BINDS its fixture DSN here (a write)
    with psycopg.connect(fx["dsn"], autocommit=True) as c:
        now = datetime.now().astimezone()

        def trigger(agent, name, kind="python", **k):
            cols = {"agent": agent, "name": name, "schedule": "* * * * *", "kind": kind, "next_fire": now, "note": name, **k}
            c.execute(f"INSERT INTO triggers ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", list(cols.values()))

        def tick(fire, wakes=()):
            """The due triggers through process(), each python check answering `fire` and queueing `wakes` (ctx.say)."""
            pulse.run_python = lambda src, state: {"fire": fire, "state": state, "wakes": list(wakes)}
            cur = c.execute("SELECT * FROM triggers WHERE enabled ORDER BY id")
            names = [d.name for d in cur.description]
            pulse.process(c, [dict(zip(names, r)) for r in cur.fetchall()], now, hot=None)

        def rows(to):
            return [r[0] for r in c.execute("SELECT body FROM messages WHERE to_agent=%s ORDER BY id", (to,)).fetchall()]

        trigger("watch", "backup", check_src="x")
        trigger("watch", "beat", "heartbeat")
        trigger("watch", "deadline", "heartbeat", once=True)
        tick("the backup is stale: 50h")
        heard = rows("seed")
        arm("P a switched-off agent's check wakes the seed and names whose it is",
            "[trigger backup] (watch is off, so this comes to you) the backup is stale: 50h" in heard and not rows("watch"), heard)
        arm("P its recurring heartbeat wakes no one, its one-shot is heard", len(heard) == 2
            and any(b.startswith("[trigger deadline] (watch is off") for b in heard), heard)
        arm("P the header still reads as [trigger name]: the reports parse it",
            c.execute("SELECT count(*) FROM messages WHERE body ~ '^\\[trigger ([a-z0-9_.-]+)\\] '").fetchone()[0] == 2)

        tick(None, [{**say, "to_agent": "watch"}, {**say, "to_agent": "owner"}])
        arm("P what a check itself says to someone who is off is heard too, what it says to the owner is his",
            rows("seed")[-1] == "(for watch, who is off) hi" and rows("owner") == ["hi"] and not rows("watch"), (rows("seed"), rows("owner")))
        tick("the backup is stale: 51h")
        tick("the backup is stale: 74h")
        [one] = [b for b in rows("seed") if "backup" in b]
        arm("U unread, it stays one row: the first text, the newest and when, nothing between",
            "stale: 50h" in one and one.endswith("stale: 74h") and "51h" not in one and one.count("said again") == 1
            and f"{datetime.now().astimezone():%Y-%m-%d}" in one, one)
        tick("y" * 9000)
        [one] = [b for b in rows("seed") if "backup" in b]
        arm("U ...within the wire's cut, the time never lost", len(one) <= pulse.BODY_MAX and "said again" in one, len(one))
        c.execute("UPDATE messages SET status='delivered' WHERE body LIKE '%backup%'")
        tick("the backup is stale: 98h")
        arm("U once read, the next is a new row", len([b for b in rows("seed") if "backup" in b]) == 2)
        before = rows("seed")
        pulse.say("seed", "backup", "the seed's own backup check", c)
        pulse.say("seed", "backup", "the seed's own, again", c)
        arm("U the seed's own alarm of the same name is its own row: neither one's words end up under the other's name",
            rows("seed")[:-1] == before and rows("seed")[-1].startswith("[trigger backup] the seed's own backup check")
            and "own, again" in rows("seed")[-1], rows("seed")[-3:])
        to, header, body = pulse.addressed("cook", "rows", "2 rows")
        pulse.post(to, header, body, c)
        arm("U a watch's unread row is left as it was (its untold rows stay due)",
            pulse.post(to, header, "[trigger rows] 3 rows", c, refresh=False) is False and rows("cook") == ["[trigger rows] 2 rows"], rows("cook"))
finally:
    fxcm.__exit__(None, None, None)
    charter.is_on, arun.stopped = real_on, real_stopped

print("ALL PASS" if not FAILS else f"FAIL ({len(FAILS)})")
sys.exit(1 if FAILS else 0)
