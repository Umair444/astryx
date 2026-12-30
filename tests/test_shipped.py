#!/usr/bin/env python3
"""Oracle: the pulse runs the shipped triggers itself, and the org's own always win (src/astryx/pulse/shipped.py).

  D  decide(), pure: every answer, and which wins when several apply
  C  census: each file of the real folder is read, says at least one trigger or declares itself optional, and none can't be read
  P  pulse.reconcile() on a fixture database, an org home and a shipped folder of our own:
     P1 a new shipped trigger registers under the seed, runs from src/, and the seed hears of the new ones once
     P2 an org file that appears under ANOTHER agent: the shipped row is off in that tick, with why; it leaves: on again
     P3 …so does one under a name the shipped one replaces
     P4 a shim under the SEED is the same row: it stays on (an org's own copy, as installers wrote them until 12-30); the shim deleted, the row
        runs from src/ with its state and clock, and nothing is announced
     P5 an org file that doesn't load: nothing new is added, what runs stays
     P6 a shipped file that breaks: named, its row stays, every other one registers
        …and one that hangs, though it catches everything; all of them too slow: nothing changes
     P7 a shipped file gone: its row is off, and no alarm however many ticks
     P8 the seed's tombstone: retired, and back when it goes; here() turning false: off
     P9 the shipped folder unreadable: what runs stays
     P10 anything at all goes wrong in this step: the org's own triggers still register and are evaluated (and a file that imports a helper of
         its org's triggers/ finds its org's)
  R  a shipped check runs in an org of a cog whose HOME isn't the checkout, and an org's own from its HOME

Exit 0 · 1 · 77 (no fixture database: P and R are not run)."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_shipped", REPO, env=False)                          # the admin DSN may come by env (fixture.live_dsn)
T = Path(tempfile.mkdtemp(prefix="shipped-"))
SHIPPED, HOME = T / "shipped", T / "home"
SHIPPED.mkdir()
(HOME / "triggers").mkdir(parents=True)
os.environ["ASTRYX_SHIPPED_DIR"] = str(SHIPPED)
from astryx.pulse import shipped as S  # noqa: E402

fails = []


def check(name, got, want):
    print(f"  {'PASS' if got == want else 'FAIL'}  {name}" + ("" if got == want else f"\n        got {got!r}, want {want!r}"))
    if got != want:
        fails.append(name)


# ── D ──
def org(**kw):
    return S.Org(**{"defined": {}, "retired": {}, "parked": {}, "orphans": {}, "unread": [], **kw})


F = S.File("src/x.py", [{"name": "a"}, {"name": "b"}], ["old"])
answers = lambda o, f=F: {n: s for n, (s, _why) in S.decide(f, o).items()}   # noqa: E731
both = lambda s: {"a": s, "b": s}   # noqa: E731
check("D nothing of its own: on", answers(org()), both(S.ON))
check("D the org defines one of the file's names: the whole file stands down", answers(org(defined={"b": "f"})), both(S.OWN))
check("D …or a name it replaces", answers(org(defined={"old": "f"})), both(S.OWN))
check("D the seed's tombstone for one name is that name's", answers(org(retired={"a": "t"})), {"a": S.RETIRED, "b": S.ON})
check("D …for a name it replaces, the file's", answers(org(retired={"old": "t"})), both(S.RETIRED))
check("D …also where the org's retired file still defines it", answers(org(retired={"old": "t"}, defined={"old": "f"})), both(S.RETIRED))
check("D another agent's tombstone, for a name of it or one it replaces: undecided, never settled as retired",
      [answers(org(parked={n: "f says PARKED"})) for n in ("a", "old")], [both(S.UNDECIDED)] * 2)
check("D a row with no file: undecided", answers(org(orphans={"old": "steward"})), both(S.UNDECIDED))
check("D a file that doesn't load: deferred", answers(org(unread=["f"])), both(S.DEFERRED))
check("D …but what is known wins over what isn't", answers(org(unread=["f"], defined={"a": "g"})), both(S.OWN))
check("D nothing here to watch", answers(org(), S.File("src/x.py", F.triggers, here=False)), both(S.NOT_HERE))
check("D a file that can't be read", answers(org(), S.File("src/x.py", error="boom")), {"x": S.BROKEN})

# ── C ──
r = subprocess.run([sys.executable, "-m", "astryx.pulse.shipped", "declared"], cwd=REPO, capture_output=True, text=True,
                   env={**{k: v for k, v in os.environ.items() if k != "ASTRYX_SHIPPED_DIR"}, "PYTHONPATH": str(REPO)})
real = json.loads(r.stdout.splitlines()[-1]) if r.returncode == 0 else []
folder = [f for f in (REPO / "src/astryx/pulse/shipped_triggers").glob("*.py") if not S.OPTIONAL.search(f.read_text())]
check("C every file of the folder is read, or declares itself optional", {Path(f["path"]).name for f in real}, {f.name for f in folder})
check("C …more than ten, each a trigger, none in error", (len(real) > 10, [f["path"] for f in real if f.get("error") or not f["triggers"]]),
      (True, []))
names = [t["name"] for f in real for t in f["triggers"]]
check("C no name is shipped twice", len(names), len(set(names)))

# ── P ──
from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

TRIG = 'from astryx import trigger\n\n{extra}\n@trigger("*/5 * * * *", note="{note}: says")\ndef {name}(ctx):\n    ctx.state["ran"] = "{note}"\n    return None\n'


def ship(name, extra="", folder=SHIPPED, note="shipped"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.py").write_text(TRIG.format(name=name, extra=extra, note=note))
    return folder / f"{name}.py"


def main(dsn):
    os.environ["ASTRYX_DSN"] = dsn
    import psycopg
    from astryx.pulse import pulse
    pulse.PY, pulse.ESTATE, pulse.reader = sys.executable, HOME, lambda agent: agent
    with psycopg.connect(dsn, autocommit=True) as c:
        def tick():
            pulse.reconcile(c)

        def row(name, agent="seed"):
            return c.execute("SELECT enabled, off_reason, check_src FROM triggers WHERE agent=%s AND name=%s", (agent, name)).fetchone()

        def on(name, agent="seed"):
            return bool((row(name, agent) or [False])[0])

        def said(like):
            return c.execute("SELECT count(*) FROM messages WHERE from_agent='pulse' AND to_agent='seed' AND body LIKE %s", (like,)).fetchone()[0]

        a, b = ship("alpha"), ship("beta", 'REPLACES = ("old_beta",)\n')
        tick()
        tick()
        check("P1 both register under the seed, on, from the shipped folder", (row("alpha"), on("beta")), ((True, None, f"{a}::alpha"), True))
        check("P1 …and the seed hears of the new ones once, together", (said("%new with this version%"), said("%alpha%beta%")), (1, 1))
        out = pulse.run_python(row("alpha")[2], {})
        check("P1 …and it runs", out.get("state"), {"ran": "shipped"})

        had, gone = ship("epsilon", folder=HOME / "triggers/steward"), SHIPPED / "zeta.py"
        ship("epsilon")
        gone.write_text("raise SystemExit('boom')\n")
        tick()
        check("P1 one the org had before it was shipped, and one that never loaded: no row is made for either", (row("epsilon"), row("zeta")), (None, None))
        for f in (had, SHIPPED / "epsilon.py", gone):
            f.unlink()
        c.execute("DELETE FROM triggers WHERE name='epsilon'")

        own = ship("alpha", folder=HOME / "triggers/steward", note="own")
        tick()
        check("P2 the org's own appears: the shipped row is off in that tick, the org's on",
              (row("alpha")[:2], on("alpha", "steward")), ((False, "deferred"), True))
        check("P2 …and says whose runs", c.execute("SELECT off_why FROM triggers WHERE agent='seed' AND name='alpha'").fetchone()[0],
              "org's own: alpha in triggers/steward/alpha.py")
        own.unlink()
        tick()
        check("P2 its file gone, its row stays somebody's: deferred, not taken over", on("alpha"), False)
        c.execute("DELETE FROM triggers WHERE agent='steward'")
        tick()
        check("P2 the row gone too: the shipped one is on again", (row("alpha")[:2]), (True, None))

        old = ship("old_beta", folder=HOME / "triggers/steward")
        tick()
        check("P3 the org's own under a name it replaces: off", (row("beta")[:2], on("old_beta", "steward")), ((False, "deferred"), True))
        old.unlink()
        c.execute("DELETE FROM triggers WHERE agent='steward'")

        shim = ship("alpha", folder=HOME / "triggers/seed", note="shim")
        tick()
        check("P4 a shim under the seed is the same row, and stays on", row("alpha"), (True, None, "triggers/seed/alpha.py::alpha"))
        c.execute("UPDATE triggers SET state='{\"kept\": 1}', next_fire='2099-01-01' WHERE name='alpha'")
        before = said("%new with this version%")
        shim.unlink()
        tick()
        check("P4 the shim deleted: the row runs from the shipped file, its state and clock kept, nothing announced",
              (row("alpha"), *c.execute("SELECT state, next_fire > '2098-01-01' FROM triggers WHERE name='alpha'").fetchone(),
               said("%new with this version%") - before), ((True, None, f"{a}::alpha"), {"kept": 1}, True, 0))

        bad = HOME / "triggers/steward/bad.py"
        bad.write_text("def broken(:\n")
        ship("gamma")
        tick()
        check("P5 an org file that doesn't load: nothing new is added, what runs stays", (row("gamma"), on("alpha"), on("beta")), (None, True, True))
        bad.unlink()
        a.write_text("raise SystemExit('boom')\n")
        tick()
        check("P6 a shipped file that breaks: its row stays, the next one registers, and it is named",
              (on("alpha"), on("gamma"), said("[trigger file alpha.py] failed to load:%boom%")), (True, True, 1))
        ship("beta", "import time\n\n\ndef here():\n    try:\n        time.sleep(60)\n    except BaseException:\n        time.sleep(60)\n    return True\n")
        ship("delta")
        t0 = time.monotonic()
        tick()
        check("P6 one that hangs: its row stays, the next one registers, it is named, and the tick is short",
              (on("beta"), on("delta"), said("[trigger file beta.py] failed to load:%no answer within%"), time.monotonic() - t0 < 15),
              (True, True, 1, True))
        S.ALL_S = 0.01
        tick()
        S.ALL_S = 20
        check("P6 the whole folder too slow: what runs stays, and the seed is told", (on("delta"), said("%can't be brought up to date%")), (True, 1))
        ship("beta")
        c.execute("UPDATE messages SET status='delivered'")
        a.unlink()
        n = c.execute("SELECT count(*) FROM messages").fetchone()[0]
        tick()
        tick()
        check("P7 a shipped file gone: its row is off, kept, and nothing is said",
              (row("alpha")[:2], c.execute("SELECT count(*) FROM messages").fetchone()[0] - n), ((False, "vanished"), 0))

        ship("beta", folder=HOME / "triggers/memory")
        park = HOME / "triggers/memory/.retired/beta"
        park.parent.mkdir(parents=True, exist_ok=True)
        park.write_text("PARKED by seed: memory is down\n")
        c.execute("DELETE FROM triggers WHERE name='beta'")
        told = lambda: said("%not started%action=retire%beta: %PARKED by seed: memory is down%delete that file%")   # noqa: E731
        tick()
        first = told()
        tick()
        check("P8 another agent's copy is parked, its file still there: the shipped one doesn't start, and the seed is told once, with "
              "its words and both ways out", (row("beta")[:2], first, told()), ((False, "deferred"), 1, 1))
        c.execute("DELETE FROM triggers WHERE name='beta' AND agent='seed'")
        tick()
        tick()
        check("P8 …what was told is forgotten (the row gone): told once more, never silent, never each tick", told(), 2)
        park.write_text("PARKED again: another reason\n")
        tick()
        check("P8 …a new reason is told", said("%beta: %PARKED again: another reason%"), 1)
        park.unlink()
        (HOME / "triggers/memory/beta.py").unlink()
        c.execute("DELETE FROM triggers WHERE agent='memory'")
        tick()
        check("P8 …the park and the row gone: it starts", on("beta"), True)

        tomb = HOME / "triggers/seed/.retired/beta"
        tomb.parent.mkdir(parents=True, exist_ok=True)
        tomb.write_text("")
        tick()
        check("P8 the seed's tombstone: retired", row("beta")[:2], (False, "retired"))
        tomb.unlink()
        tick()
        check("P8 …and back without it", row("beta")[:2], (True, None))
        ship("beta", "def here():\n    return False\n")
        tick()
        check("P8 here() turns false: off", row("beta")[:2], (False, "deferred"))
        ship("beta", "def here():\n    raise OSError('no docker')\n")
        ship("gamma", "def here():\n    raise OSError('no docker')\n")
        tick()
        check("P8 here() raises: can't tell, so nothing changes", (on("beta"), on("gamma")), (False, True))
        c.execute("UPDATE messages SET status='delivered'")

        n = said("%can't be brought up to date%")
        SHIPPED.rename(T / "away")
        tick()
        check("P9 no shipped folder (a checkout mid-write): what runs stays, and nothing is said",
              (row("gamma")[:2], said("%can't be brought up to date%") - n), ((True, None), 0))
        (T / "away").rename(SHIPPED)

        ship("own", folder=HOME / "triggers/steward", note="own").write_text(
            "from triggers.steward.helper import NOTE\n" + TRIG.format(name="own", extra="", note="own"))
        (HOME / "triggers/steward/helper.py").write_text("NOTE = 1\n")
        real, S.declared = S.declared, lambda: 1 / 0
        tick()
        S.declared = real
        check("P10 this step raises: what runs stays, the org's own still register, and the seed is told",
              (on("gamma"), on("own", "steward"), said("%can't be brought up to date%ZeroDivisionError%")), (True, True, 1))
        c.execute("ALTER TABLE triggers DROP CONSTRAINT triggers_off_reason_known, ADD CONSTRAINT triggers_off_reason_known "
                  "CHECK (off_reason <> 'deferred') NOT VALID")
        ship("gamma", folder=HOME / "triggers/steward")
        c.execute("UPDATE triggers SET next_fire = now() - interval '1 minute' WHERE name = 'own'")
        pulse.tick()
        check("P10 …and on a database without this version's schema, the tick still gets to the org's checks",
              c.execute("SELECT last_eval IS NOT NULL FROM triggers WHERE name='own'").fetchone()[0], True)


def cog(dsn):
    reg = T / "cog.json"
    reg.write_text(json.dumps({"orgs": {"lab": {"home": str(HOME), "db": "fxshippedlab"}, "main": {"home": str(T), "db": "fxshippedmain"}}}))
    ship("mine", folder=HOME / "triggers/seed", note="mine")
    env = {**{k: v for k, v in os.environ.items() if k != "ASTRYX_SHIPPED_DIR"}, "ASTRYX_COG_REGISTRY": str(reg), "ASTRYX_HOME": str(HOME),
           "ASTRYX_DSN": dsn}

    def run(file, fn):
        r = subprocess.run([sys.executable, str(REPO / "src/astryx/pulse/pulse_run.py"), file, fn], input='{"state": {}}', cwd=REPO,
                           capture_output=True, text=True, env=env)
        return json.loads(r.stdout.splitlines()[-1])["state"] if r.returncode == 0 else r.stderr[-300:]

    check("R a shipped check runs where HOME isn't the checkout", run("src/astryx/pulse/shipped_triggers/connection_sweep.py", "connection_sweep"), {})
    check("R …and the org's own from its HOME", run("triggers/seed/mine.py", "mine"), {"ran": "mine"})


try:
    with fixture_db() as fx:
        main(fx["dsn"])
        cog(fx["dsn"])
except FixtureUnavailable as e:
    print(f"SKIP: no fixture database ({e}). P and R were not run.")
    sys.exit(1 if fails else 77)
print(f"FAIL ({len(fails)})" if fails else "PASS")
sys.exit(1 if fails else 0)
