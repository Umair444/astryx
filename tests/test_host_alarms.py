"""Oracle for the host's alarms: pulse/alarm.py and the triggers disk_filling, timers_failing and channel_unlinked.

  N  nag     said once, again on its cadence, at once when worse or about something new; a failed look says and forgets
             nothing; lost state says once more, never less
  D  disk    the bands, the slack under them, critical reaches the owner on every channel, the hints fit the host
  T  timers  systemd's own enabled list; stopped, failed or hung is named; a disabled one, or a broken probe, never rings
  C  channel signed out rings on the owner's OTHER channels, never the one that is down; no answer only once it lasts; a
             sign-in under way is silent; a plugin he turned off isn't "back"
  I  install a trigger file the installer can't read blocks every later install: each of these reads whole

Run: venv/bin/python tests/test_host_alarms.py · Exit 0 · 1"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]

from astryx.pulse.alarm import doorbells, nag  # noqa: E402
from astryx.pulse.shipped_triggers import channel_unlinked as C, disk_filling as D, timers_failing as T  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"  [{detail}]"))
    FAILS.extend([] if ok else [name])


class Ctx:
    def __init__(self, rows=()):
        self.state, self.said, self.rows = {}, [], list(rows)

    def say(self, to, body, thread=None):
        self.said.append((to, thread, body))

    def sql(self, _q):
        return self.rows


def row(channel, chat, agent="seed", **rule):
    return {"id": 1, "channel": channel, "chat": chat, "agent": agent, "purpose": "standing", "person": None, "rule": {"enabled": True, **rule}}


ROUTES = [row("whatsapp", "w1"), row("telegram", "t1"), row("discord", "d1"), row("discord", "d2", agent="cook")]

EVERY = {1: 100, 2: 50}
first, last = nag(1, None, 0, EVERY, ["a"])
arm("N the first look at a condition says it", first == "alarm")
arm("N the same one inside its cadence is silent, and nothing moves", nag(1, last, 99, EVERY, ["a"]) == ("", last))
arm("N ...and is said again once the cadence passes", nag(1, last, 100, EVERY, ["a"])[0] == "alarm")
arm("N worse is said at once", nag(2, last, 1, EVERY, ["a"])[0] == "alarm")
arm("N another name is said at once, at the same level", nag(1, last, 1, EVERY, ["a", "b"])[0] == "alarm")
worse = nag(2, None, 0, EVERY)[1]
arm("N easing inside the cadence is silent", nag(1, worse, 10, EVERY) == ("", worse))
arm("N a failed look says nothing and forgets nothing", nag(None, last, 1000, EVERY) == ("", last))
arm("N fine again is said once, then silence", nag(0, last, 1, EVERY) == ("recovered", None) and nag(0, None, 2, EVERY) == ("", None))
arm("N lost state: a standing condition is said once more", nag(1, None, 1, EVERY, ["a"])[0] == "alarm")

arm("D the bands", [D.level(p) for p in (10, 77.9, 80, 90, 95, 100)] == [0, 0, 1, 2, 3, 3], [D.level(p) for p in (10, 77.9, 80, 90, 95, 100)])
arm("D unreadable, or in the slack under the lowest band, changes nothing", D.level(None) is None and D.level(79) is None)
arm("D an unreadable path is unknown, a real one a percentage", D.percent("/no/such") is None and 0 < D.percent("/") <= 100)
arm("D the hints are only this host's tools", D.reclaim({"docker", "apt-get"}.__contains__) == "`docker builder prune -f` · `sudo apt-get clean`"
    and D.reclaim(lambda _: None) == "")


def disk(c, pct):
    D.percent = lambda _path: pct
    return D.disk_filling(c)


real, c = D.percent, Ctx(ROUTES)
arm("D a healthy disk is silent", disk(c, 42.0) is None and not c.said)
arm("D 82% wakes the agent, not the owner", "82% full" in (disk(c, 82.0) or "") and not c.said)
arm("D 96% is said at once, and the owner hears", "96% full" in (disk(c, 96.0) or "") and sorted(t for _, t, _ in c.said)
    == ["dc:d1", "tg:t1", "wa:w1"] and {to for to, _, _ in c.said} == {"owner"}, c.said)
arm("D a failed read is no recovery", disk(c, None) is None and c.state["last"]["level"] == 3)
arm("D back under: both hear it", "back to 40%" in (disk(c, 40.0) or "") and len(c.said) == 6)
arm("D critical with no channel to the owner says so to its agent", "No channel reaches" in disk(Ctx(), 96.0))
D.percent = real


def host(timers: dict, services: dict, broken=()):
    """A fake systemctl: {timer: ActiveState} enabled, {service: Result}."""
    def ask(verb, *args):
        if verb in broken:
            return None
        if verb == "list-unit-files":
            return "".join(f"{t} enabled disabled\n" for t in timers) if "--state=enabled" in args else "off.timer disabled\n"
        ids = [a for a in args if "." in a]
        return "\n".join(f"Id={i}\nActiveState={timers[i]}\nUnit={i.replace('.timer', '.service')}\n" if i in timers
                         else f"Id={i}\nResult={services[i]}\n" for i in ids)
    return ask


good = host({"a.timer": "active", "b@org.timer": "active"}, {"a.service": "success", "b@org.service": "success"})
arm("T enabled timers that run and succeed are silent; a disabled one is never asked about", T.failing(good) == [], T.failing(good))
bad = T.failing(host({"a.timer": "inactive", "b@org.timer": "active"}, {"b@org.service": "exit-code"}))
arm("T an enabled timer that isn't running, and one whose service failed, are both named", len(bad) == 2
    and "a.timer is enabled but not running" in bad[0] and "b@org.service failed" in bad[1], bad)
arm("T a host with no timers has nothing failing", T.failing(host({}, {})) == [])
arm("T systemd that can't be asked is unknown, never 'failing' or 'fine'",
    T.failing(host({}, {}, ["list-unit-files"])) is None and T.failing(host({"a.timer": "active"}, {}, ["show"])) is None)
arm("T this host's own systemctl is understood", T.failing() is None or isinstance(T.failing(), list))
def job(state, started, result="success"):
    return {"Id": "a.service", "ActiveState": state, "Result": result, "InactiveExitTimestampMonotonic": str(int(started * 1e6))}


day = 86400.0
arm("T a hung job is named, oneshot (activating) or not, though systemd calls it successful",
    all("running for hours" in (T.why(job(s, day - T.STUCK_S), day) or "") for s in ("activating", "active")))
arm("T one still within its time, or long since done, is not", T.why(job("activating", day - 60), day) is None
    and T.why(job("inactive", 0), day) is None)
real, c = T.failing, Ctx()
T.failing = lambda: ["a.timer is enabled but not running"]
one = T.timers_failing(c)
T.failing = lambda: None
blind = T.timers_failing(c)
T.failing = lambda: []
arm("T it rings, a blind look keeps quiet, and the repair is said", "a.timer" in one and blind is None and "again" in T.timers_failing(c))
T.failing = real

arm("C signed out is down at once; a sign-in under way is not, nor is it known to be fine",
    C.judge({"p": "unlinked"}, {}, 0)[:2] == ({"p": "is signed out"}, True) and C.judge({"p": "waiting"}, {}, 0)[:2] == ({}, False))
down, sure, silent = C.judge({"p": "unreachable"}, {}, 0)
arm("C no answer is down only once it lasts", not down and not sure and C.judge({"p": "unreachable"}, silent, C.SILENT_S)[0]
    == {"p": "has stopped answering"} and C.judge({"p": "linked"}, silent, C.SILENT_S) == ({}, True, {}))


def entry(kind="qr", **state):
    return {"id": "p", "manifest": {"schema": 2, "id": "p", "mcp": {"container": {}}, "channel": {}, "login": {"kind": kind}},
            "enabled": True, "accepted": {"pin": "x"}, **state}


arm("C only a phone-linked channel that is on and accepted is watched", len(C.watched([entry()])) == 1
    and not C.watched([entry("token"), entry(enabled=False), entry(accepted={})]))


arm("C the owner's doorbells on every channel but the ones that are down", sorted(doorbells(ROUTES, {"whatsapp"})) == ["dc:d1", "tg:t1"],
    doorbells(ROUTES, {"whatsapp"}))
state, there = {"is": "linked"}, {"on": True}
C.installed, C.signed_in = lambda: [{**entry(), "id": "whatsapp", "enabled": there["on"]}], lambda e: state["is"]
c = Ctx(ROUTES)
arm("C a linked channel is silent", C.channel_unlinked(c) is None and not c.said)
state["is"] = "unlinked"
rung = C.channel_unlinked(c)
arm("C signed out: the owner hears on the others, never on it", "signed out" in rung and "was told" in rung
    and sorted(t for _, t, _ in c.said) == ["dc:d1", "tg:t1"] and {to for to, _, _ in c.said} == {"owner"}, (rung, c.said))
arm("C ...once, not every five minutes", C.channel_unlinked(c) is None and len(c.said) == 2)
state["is"] = "linked"
arm("C linked again is said everywhere, on it too", "working again" in C.channel_unlinked(c)
    and sorted(t for _, t, _ in c.said[2:]) == ["dc:d1", "tg:t1", "wa:w1"], c.said[2:])
state["is"] = "unlinked"
C.channel_unlinked(c)
there["on"], n = False, len(c.said)
arm("C one he turned off meanwhile isn't 'back'", C.channel_unlinked(c) is None and len(c.said) == n)
there["on"], alone = True, Ctx([ROUTES[0]])
arm("C with no other channel, its agent is told so", "No other channel" in C.channel_unlinked(alone) and not alone.said)

from astryx.core import trigger_names  # noqa: E402
for t in (D, T, C):
    name = t.__name__.rsplit(".", 1)[1]
    read = trigger_names.names(Path(t.__file__))
    arm(f"I the installer can read {name}: it registers that name and hides nothing", read.names == {name} and not read.blind,
        (read.names, read.blind))

print("ALL PASS" if not FAILS else f"FAIL ({len(FAILS)})")
sys.exit(1 if FAILS else 0)
