#!/usr/bin/env python3
"""astryx · pulse — one tick of the org's clock, then exit.

No daemon, no loop: systemd's timer (astryx-pulse.timer, every minute) is the
scheduler; this script is only the evaluator. One tick does three things:

  1. reconcile   scan triggers/<agent>/*.py for @trigger functions (each file
                 read in a throwaway subprocess: a broken file becomes an error
                 message to its agent, never a dead clock) and upsert rows; then
                 the shipped triggers this org doesn't have its own of (shipped.py).
  2. claim       atomically grab due rows (FOR UPDATE SKIP LOCKED) and advance
                 their next_fire per cron. Concurrent ticks cannot double-fire.
  3. evaluate    heartbeats fire as-is; sql checks fire on a new non-empty
                 result; python checks run in a killable 30s subprocess with
                 their persisted state. A firing is an ordinary wire message
                 from `pulse` to the owning agent. Silence costs nothing.

Everything durable lives in the triggers table; this process holds nothing.
Run by hand any time: venv/bin/python src/astryx/pulse/pulse.py
"""
from __future__ import annotations
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves (goal 10224 S4)
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
from astryx.paths import repo_root  # noqa: E402
from astryx import config, paths  # noqa: E402
from astryx.pulse import shipped, watch  # noqa: E402

import functools
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg
from croniter import croniter

REPO = repo_root(__file__)
PY = str(REPO / "venv" / "bin" / "python")
# ASTRYX_DSN from the environment first (goal 4227 S1c: an oracle binds the pulse, and the pulse_run
# subprocesses that inherit its env, to a throwaway fixture database), else .env as before.
ESTATE = paths.estate(__file__)       # the org's .env and triggers/ (its HOME in a cog of several orgs, plan-11324 S3a)


def _dsn() -> str:
    # read when used, never at import: a tree with no DSN (CI, a fresh clone) must still import the pulse (seed #61038)
    return config.dsn(ESTATE / ".env")


def __getattr__(name):            # `pulse.DSN` and `from astryx.pulse.pulse import DSN` still read it, lazily
    if name == "DSN":
        return _dsn()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


CHECK_TIMEOUT = 30
HOLD_K = 5               # per held key, the newest K are delivered; older ones are elided (kept, marked)


SEED = "seed"
BODY_MAX = 3000
HEADER = r"^\[trigger [^]]+\](?: \([^ )]+ is off, so this comes to you\))?"      # whose alarm a row is: addressed() writes it
AGAIN = "\n\n[said again "       # after the first text of an unread alarm: when it last fired, and what it said then


@functools.cache                       # one process is one tick: each agent is asked about once
def reader(agent: str) -> str:
    """Who hears what is meant for `agent`: itself when it is on, else the seed, else the owner. An alarm is never left with
    someone nobody runs (12-26: 40 checks of 12 switched-off agents, a stale backup among them, told no one). When the tree
    can't be asked at all, itself: this runs while astryx may not even import."""
    try:
        from astryx.core import charter
        return next((a for a in (agent, SEED) if charter.is_on(a)), "owner")
    except Exception:  # noqa: BLE001
        return agent


def addressed(agent: str, name: str, text: str) -> tuple[str, str, str]:
    """(to, header, body) of trigger `name`'s alarm for `agent`. The header is what an unread one is known by, and says whose
    it is when its reader isn't them."""
    to = reader(agent)
    header = f"[trigger {name}]" + ("" if to == agent else f" ({agent} is off, so this comes to you)")
    return to, header, f"{header} {text}"[:BODY_MAX]


def post(to: str, header: str, body: str, conn, coalesce: bool = True, refresh: bool = True) -> bool:
    """Write an alarm to the wire; False when its last one is still unread, so it never stacks. That one then says the first
    text and the newest, with the time (`refresh`; not for a watch, whose untold rows stay due), so what is finally read is
    current."""
    unread = coalesce and conn.execute(
        "SELECT id, body FROM messages WHERE to_agent=%s AND from_agent='pulse' AND status='pending' AND "
        "substring(body from %s) = %s ORDER BY id DESC LIMIT 1", (to, HEADER, header)).fetchone()
    if unread:
        if refresh:
            first = unread[1].split(AGAIN)[0][:BODY_MAX // 2 - 50]
            now = f"{AGAIN}{datetime.now().astimezone():%Y-%m-%d %H:%M}] {body[len(header) + 1:]}"
            conn.execute("UPDATE messages SET body=%s WHERE id=%s AND status='pending'", ((first + now)[:BODY_MAX], unread[0]))
        return False
    conn.execute("INSERT INTO messages (from_agent, to_agent, intent, body) VALUES ('pulse', %s, 'trigger', %s)", (to, body))
    return True


def say(agent: str, name: str, text: str, conn, coalesce: bool = True) -> bool:
    return post(*addressed(agent, name, text), conn, coalesce)


# ---------------------------------------------------------------- reconcile
def discover(path: Path) -> list[dict] | str:
    """Import one trigger file in a subprocess; return its @trigger registry."""
    # triggers/ is its org's, as in pulse_run: from the checkout, a cog org's file would import the primary's helpers
    prog = ("import json, sys, runpy, types; import astryx; "
            f"sys.modules['triggers'] = own = types.ModuleType('triggers'); own.__path__ = [{str(ESTATE / 'triggers')!r}]; "
            f"runpy.run_path({str(path)!r}); "
            "print(json.dumps([{k: t[k] for k in ('name','schedule','note')} "
            "for t in astryx._registry]))")
    r = subprocess.run([PY, "-c", prog], capture_output=True, text=True,
                       timeout=20, cwd=REPO)
    if r.returncode != 0:
        return r.stderr.strip()[-500:]
    return json.loads(r.stdout)


def retired_notice(conn, agent: str, name: str, fname: str, tomb: Path):
    """Say ONCE per tombstone that a name its file defines is held off by it (a4 #49496): a re-create that failed to
    clear it is then visible, never a silent no-op. Once = no such message to the agent since the tombstone was
    written (its mtime), so the 60 s timer never repeats it and a fresh the trigger tool's retire earns a fresh notice."""
    to, header, body = addressed(agent, f"retired {name}", f"{name} is defined in triggers/{agent}/{fname} but RETIRED by "
                                 f"`trigger action=retire` (triggers/{agent}/.retired/{name}), so the pulse keeps it off. To "
                                 "revive it, `trigger action=enable` or set the file again.")
    try:
        since = datetime.fromtimestamp(tomb.stat().st_mtime).astimezone()
        if conn.execute("SELECT 1 FROM messages WHERE to_agent=%s AND from_agent='pulse' AND substring(body from %s) = %s "
                        "AND ts >= %s LIMIT 1", (to, HEADER, header, since)).fetchone():
            return
    except Exception:
        return                                          # never let the notice break reconcile
    post(to, header, body, conn)


def astryx_canary() -> str | None:
    """Can a discover() child import astryx at all? None if yes, else the error. Same interpreter, cwd and `-c` shape
    as discover(), so it fails exactly when every discover() would. One failure here is the ORG's (a checkout caught
    mid-write: git lays down the root astryx.py shim before src/astryx/, plan-10224 B1), never a trigger file's."""
    try:
        r = subprocess.run([PY, "-c", "import astryx; astryx.trigger; astryx._registry"], capture_output=True,
                           text=True, timeout=20, cwd=REPO)
    except Exception as e:
        return str(e)
    return None if r.returncode == 0 else (r.stderr.strip()[-500:] or f"exit {r.returncode}")


# A python row's reason after its file loads and defines it: what the file's return clears, and what it doesn't.
_PY_REASON = """CASE WHEN triggers.off_reason IN ('vanished', 'retired', 'deferred') THEN NULL
                           WHEN triggers.off_reason = 'bad_schedule' AND triggers.schedule <> %(s)s THEN NULL
                           ELSE triggers.off_reason END"""


def normalize(conn):
    """plan-12214 slice 1 (a2 #65100 B4/B5): `enabled` alone decides firing, and writers from before the land (an
    unrespawned resident's old set and rm tools, an old pulse) write it without off_reason. Each tick brings the
    reason back to agree: on clears it; off with none gets the backfill's class. Polarity: this never turns a row on.
    Goes at the contract land, goal 12238, when `enabled` is generated from off_reason."""
    conn.execute("UPDATE triggers SET off_reason=NULL, off_why=NULL WHERE enabled AND off_reason IS NOT NULL")
    conn.execute(f"UPDATE triggers SET off_reason={BACKFILL} WHERE NOT enabled AND off_reason IS NULL")


BACKFILL = """CASE WHEN kind = 'python' THEN 'vanished' WHEN note ILIKE '%stand%down%' THEN 'standdown'
                    ELSE 'unknown' END"""


def org_files() -> list[tuple[str, Path, list[dict] | str]]:
    """The org's own trigger files: (agent, file, its triggers, or why it didn't load)."""
    out = []
    for f in sorted((ESTATE / "triggers").glob("*/*.py")):
        try:
            found = discover(f)
        except Exception as e:
            found = str(e)
        out.append((f.parent.name, f, found))
    return out


def shipped_answers(conn, files) -> list[tuple[shipped.File, dict]] | str:
    """Each shipped file with what this org does with its names, or why they can't be read. Changes nothing."""
    declared = shipped.declared()
    if isinstance(declared, str):
        return declared
    ours = {(SEED, t["name"]) for f in declared for t in f.triggers}
    rows = [r for r in conn.execute("SELECT agent, name FROM triggers WHERE kind='python'").fetchall() if r not in ours]
    org = shipped.org(ESTATE, files, rows)
    return [(f, shipped.decide(f, org)) for f in declared]


def register(conn, agent: str, t: dict, file: str) -> bool:
    """Upsert one python trigger's row; True when the org never had it."""
    return conn.execute(
        """INSERT INTO triggers (agent, name, schedule, kind, check_src, note, next_fire)
           VALUES (%(a)s, %(n)s, %(s)s, 'python', %(src)s, %(note)s, now())
           ON CONFLICT (tenant, agent, name) DO UPDATE
             SET schedule = %(s)s, check_src = %(src)s, note = %(note)s, off_why = CASE WHEN triggers.off_reason = 'deferred'
                 THEN NULL ELSE triggers.off_why END, off_reason = {_ON}, enabled = ({_ON}) IS NULL
           RETURNING xmax = 0""".format(_ON=_PY_REASON),
        {"a": agent, "n": t["name"], "s": t["schedule"], "src": f"{file}::{t['name']}", "note": t["note"]}).fetchone()[0]


def reconcile_shipped(conn, files, seen: set[tuple[str, str]]):
    """The shipped triggers, under the seed: on where the org has none of its own (shipped.decide). Whatever goes wrong here, what
    runs stays on, the seed is told, and the tick goes on: the org's own triggers never wait for ours."""
    try:
        got = shipped_answers(conn, files)
        if not isinstance(got, str):
            return _apply_shipped(conn, got, seen)
    except Exception as e:
        got = f"{type(e).__name__}: {str(e)[:300]}"
    seen |= {(SEED, n) for n, src in conn.execute("SELECT name, check_src FROM triggers WHERE agent=%s AND kind='python'",
                                                      (SEED,)).fetchall() if not src.startswith("triggers/")}
    if shipped.DIR.is_dir():                            # a checkout mid-write has none for a moment
        say(SEED, "shipped triggers", f"can't be brought up to date, and what ran still runs: {got}", conn)


def _apply_shipped(conn, got: list[tuple[shipped.File, dict]], seen: set[tuple[str, str]]):
    """decide()'s answers into rows. A name the seed's own file defines is that file's row, already in `seen`, and is left to it."""
    new, undecided = [], []
    for file, answers in got:
        if file.error:
            say(SEED, f"file {Path(file.path).name}", f"failed to load: {file.error}", conn)
            seen |= {(SEED, n) for (n,) in conn.execute("SELECT name FROM triggers WHERE agent=%s AND check_src LIKE %s",
                                                        (SEED, f"{file.path}::%")).fetchall()}
            continue
        for t in file.triggers:
            key, (answer, why) = (SEED, t["name"]), answers[t["name"]]
            if key in seen:
                continue
            if answer == shipped.ON:
                seen.add(key)
                if register(conn, SEED, t, file.path):
                    new.append(f"{t['name']} ({t['note'].split(':')[0]})")
            elif answer == shipped.DEFERRED:            # can't tell this tick: a row that runs stays, none is added
                seen.add(key)
            elif answer == shipped.UNDECIDED:           # as deferred, and a row that is off keeps the reason: a new one is told
                seen.add(key)
                if conn.execute("""INSERT INTO triggers (agent, name, schedule, kind, check_src, note, off_reason, off_why, enabled)
                                   VALUES (%s, %s, %s, 'python', %s, %s, 'deferred', %s, false)
                                   ON CONFLICT (tenant, agent, name) DO UPDATE SET off_reason='deferred', off_why=EXCLUDED.off_why
                                   WHERE triggers.off_reason IN ('deferred', 'vanished') AND triggers.off_why IS DISTINCT FROM EXCLUDED.off_why
                                   RETURNING 1""", (*key, t["schedule"], f"{file.path}::{t['name']}", t["note"], why)).fetchone():
                    undecided.append(f"{t['name']}: {why}")
            else:                                       # the org's own, retired, not here: a row there is off, and says why
                seen.add(key)
                conn.execute("UPDATE triggers SET off_reason=%s, off_why=%s, enabled=false WHERE agent=%s AND name=%s "
                             "AND kind='python' AND (enabled OR off_reason='deferred')",
                             ("retired" if (ESTATE / "triggers" / SEED / ".retired" / t["name"]).exists() else "deferred",
                              f"{answer}: {why}", *key))
    if new:
        say(SEED, "shipped triggers", f"new with this version of astryx, and running now: {', '.join(new)}. "
                                      "`trigger action=retire` turns one off for good.", conn, coalesce=False)
    if undecided:
        say(SEED, "shipped triggers", "not started, because nobody said whether this org wants it. Or keep it off for good with `trigger "
                                      f"action=retire`. {'; '.join(undecided)}", conn, coalesce=False)


def reconcile(conn) -> bool:
    """Upsert every trigger file's registry; False (and nothing touched) when astryx itself can't be imported."""
    # THE CANARY. When `import astryx` fails, EVERY file below fails to load, and the loop would read each one as
    # broken: one "failed to load ... DISABLES" wake per file, then the retirement loop switching every python
    # trigger off for the tick. One org-level alarm instead; nothing disabled, no per-file wakes.
    err = astryx_canary()
    if err:
        say(SEED, "astryx import", f"the pulse can't import astryx, so this tick reconciled and evaluated NO python trigger "
                                   f"(all stay enabled; it retries every minute): {err}", conn)
        return False
    seen: set[tuple[str, str]] = set()
    files = org_files()
    for agent, f, found in files:
        if isinstance(found, str):                      # broken file: tell the owner
            # WHAT THIS MESSAGE MUST SAY, and did not (memory, msg 3046). A file that fails
            # to load is skipped here, so its triggers never enter `seen` — and the retirement
            # loop below then sets enabled=false on every one of them. A syntax error does not
            # merely fail to reload a trigger: it SWITCHES THE AGENT'S GUARDS OFF, for as long
            # as the file stays broken. It self-heals on the next clean parse (the upsert sets
            # enabled=true), so the damage is not durable — but an agent told only "failed to
            # load" has no way to know its watchers went dark, which is the difference between
            # a compile error and an unguarded window. So name them.
            try:
                dark = [r[0] for r in conn.execute(
                    "SELECT name FROM triggers WHERE kind='python' AND enabled "
                    "AND check_src LIKE %s ORDER BY name",
                    (f"triggers/{agent}/{f.name}::%",)).fetchall()]
            except Exception:
                dark = []                               # never let the diagnostic break reconcile
            detail = (f" — this DISABLES your trigger(s) until it parses: {', '.join(dark)}"
                      if dark else "")
            say(agent, f"file {f.name}", f"failed to load: {found}{detail}", conn)
            continue
        for t in found:
            # RETIRED (plan-9853 D2): the tool's tombstone, per (agent, name), the durable authority for a python row.
            tomb = ESTATE / "triggers" / agent / ".retired" / t["name"]
            if tomb.exists():
                conn.execute("UPDATE triggers SET off_reason='retired', enabled=false WHERE agent=%s AND name=%s "
                             "AND kind='python'",
                             (agent, t["name"]))
                retired_notice(conn, agent, t["name"], f.name, tomb)
                seen.add((agent, t["name"]))
                continue
            seen.add((agent, t["name"]))
            register(conn, agent, t, f"triggers/{agent}/{f.name}")
    reconcile_shipped(conn, files, seen)
    # a python trigger whose function vanished from its file, or whose file won't load, is off until it loads
    for a, n in conn.execute(
            "SELECT agent, name FROM triggers WHERE kind='python' AND enabled").fetchall():
        if (a, n) not in seen:
            conn.execute("UPDATE triggers SET off_reason='vanished', enabled=false WHERE agent=%s AND name=%s",
                         (a, n))
    return True


# ----------------------------------------------------------------- evaluate
def run_python(src: str, state: dict) -> dict:
    """check in a killable subprocess: {state} in on stdin, {state, fire} out."""
    file, func = src.split("::")
    try:
        r = subprocess.run([PY, str(REPO / "src" / "astryx" / "pulse" / "pulse_run.py"), file, func],
                           input=json.dumps({"state": state}), capture_output=True,
                           text=True, timeout=CHECK_TIMEOUT, cwd=REPO)
    except subprocess.TimeoutExpired as e:  # a HUNG check still hands over its durable wakes (S1c)
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return {"state": state, "error": f"timed out after {CHECK_TIMEOUT}s",
                "wakes": _durable(out)}
    if r.returncode != 0:                 # a RAISING check likewise
        return {"state": state, "error": r.stderr.strip()[-500:], "wakes": _durable(r.stdout)}
    return json.loads(r.stdout.strip().splitlines()[-1])


def _durable(stdout: str) -> list[dict]:
    """The durable wakes a failed check printed as it queued them (pulse_run.Ctx.say)."""
    out = []
    for line in (stdout or "").splitlines():
        try:
            w = json.loads(line).get("durable_wake")
        except Exception:
            continue
        if isinstance(w, dict):
            out.append(w)
    return out


WATCH_TIMEOUT_MS = 5000


def guarded_rows(conn, src: str, cap: int = watch.CAP, timeout_ms: int = WATCH_TIMEOUT_MS) -> tuple[list, bool]:
    """One sql watch's rows and whether it went over `cap`. A named cursor bounds what is held in this process, which a
    client cursor's fetchmany does not (2M rows: 241 MB against 39, #65062 C4) and takes one SELECT, VALUES or TABLE:
    a second statement or DDL is a SyntaxError. READ ONLY and the timeout are per transaction, so one slow check can't
    hold the serial tick. A guardrail against accidents, not a boundary: pg_notify still runs, and same-uid can write
    anything anyway."""
    return guarded_read(conn, src, cap, timeout_ms)[1:]


def guarded_read(conn, src: str, cap: int = watch.CAP, timeout_ms: int = WATCH_TIMEOUT_MS) -> tuple[list, list, bool]:
    """guarded_rows with the column names first (the tool's churn probe names the column that changes)."""
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        with conn.cursor(name="trigger_watch") as cur:
            cur.execute(src)
            rows = cur.fetchmany(cap + 1)
            names = [d.name for d in cur.description or []]
    return names, rows[:cap], len(rows) > cap


def _lateness(t: dict) -> str:
    """A one-shot deadline names its due time when it arrives late: under quota pressure shed() holds it (a1 #65068)."""
    due = t.get("next_fire") if t.get("once") else None
    if due is None:
        return ""
    late = datetime.now().astimezone() - due
    return f"\n(due {due.isoformat(timespec='minutes')}, {int(late.total_seconds() // 60)} min late)" \
        if late.total_seconds() >= 120 else ""


def evaluate(t: dict, conn) -> tuple[str | None, dict, list[dict]]:
    kind, src, state = t["kind"], t["check_src"], dict(t["state"] or {})
    if kind == "heartbeat":
        body = (t["note"] or f"heartbeat: you chose to wake on '{t['schedule']}'. "
                "Look around; act only if something needs you. Silence is free.")
        return body + _lateness(t), state, []
    if kind == "sql":
        started = time.monotonic()
        rows, over = guarded_rows(conn, src)
        s = watch.step(rows, over, t.get("watch") or "new", state, after=t.get("after_for"), renag=t.get("renag"),
                       now=datetime.now().astimezone(), ms=int((time.monotonic() - started) * 1000))
        t["_swallowed"], t["_off"] = s.swallowed, s.off
        return s.body, s.accepted, []
    if kind == "python":
        out = run_python(src, state)
        if "error" in out:        # a crashed evaluation delivers only its DURABLE wakes (S1c)
            return (f"check crashed: {out['error']}", out["state"],
                    list(out.get("wakes") or []))
        fire = out.get("fire")
        return ((fire if isinstance(fire, str) and fire.strip() else None), out["state"],
                list(out.get("wakes") or []))
    if kind == "tool":            # a plugin's tool (docs/design/plugins.md §6): through the gateway, wakes from plugin:<id>
        from astryx.plugins import store
        from astryx.pulse import tool_trigger
        plugin = tool_trigger.split(t["tool"])[0]
        return tool_trigger.evaluate(t, conn, dsn=_dsn(), entry=store.get(plugin), granted=tool_trigger.grants(t["agent"]),
                                     sock=store.root() / plugin / "run" / "plugin.sock", now=datetime.now().astimezone())
    raise ValueError(f"unknown kind {kind!r}")   # a row this can't evaluate is said, never a guard that silently can't fire


def held_now(f: dict) -> bool | None:
    """PURE. From the org's feeling (astryx.econ.energy.feel), is it too tired for wakes that aren't for survival? The
    hold is a SURVIVAL BRAKE: don't spend the last of the 5-hour window on what can wait. So it reads the 5-hour window
    alone: True when, at the usual pace, it runs out before it resets (tired >= 1). The week's forecast is a planning
    signal (the mind, the [energy] line), never a reason to silence the org: right after a weekly reset it reads above 1
    for days (medic 12383). An API key's survival window is its day against its cap (energy.feel `survival`), so a key
    that would run past its cap holds its agents' wakes the same way. None when unknown (no reading, a stale one):
    unknown delivers."""
    w = (f.get("windows") or {}).get(f.get("survival") or "h5") if f.get("known") else None
    return None if w is None else w["tired"] >= 1.0


def pressure(conn):
    """The tick's one reading: agent -> held_now() of the login that agent runs on (energy.by_agent: each login read
    once a tick), None for the org's own. Fail-open: an error, or a login with no reading yet, is unknown, and unknown
    delivers. A reading taken before its window reset is a fresh window (energy.window), so a quiet night after a hot
    evening can never hold the morning's wakes (11-16: an evening's 98% held every wake for nine hours past the reset).
    An agent on a rested login is never held for a tired one (owner 11-16: agents on different Claude logins)."""
    try:
        from astryx.econ import energy
        feels = energy.by_agent(conn, ESTATE)
    except Exception:
        return lambda agent: None

    def tired(agent: str | None) -> bool | None:
        try:
            return held_now(feels(agent))
        except Exception:
            return None
    return tired


def _tired(hot):
    """`hot` as agent -> bool | None: pressure()'s reading, or one answer for every agent (True/False/None)."""
    return hot if callable(hot) else (lambda agent: hot)


_UNREAD = object()   # "no caller read the gauge": distinct from pressure()'s None (no gauge), which is itself a reading


def shed(due: list[dict], conn, hot=_UNREAD) -> list[dict]:
    """LOAD SHEDDING under quota pressure (plan-4227 S1c: R1 + R3).

    Quota is spent by WAKES, not by evaluation. So under pressure a python/sql check is ALWAYS
    evaluated (R1): its wakes go through the chokepoint in process(), which holds a non-survival
    trigger's wakes in held_wakes instead of sending them. A detection under pressure is delayed
    and visible, never skipped. That's derived from `kind` — no list, no flag, nothing to forget
    (it also closes 17080: run_check/run_backup/econ_rollup act inside evaluation).
    A heartbeat's evaluation IS its wake, so a premium=0 heartbeat waits, as before (R3): tick() sheds it inside the
    claim, before any clock moves, so it stays due and fires on the first tick below the rung (medic #62336). The
    "shed" line below is its trace, once per tick while it waits. `hot` is the tick's ONE gauge read, passed to both
    this claim-time shed and process(): two reads let the gauge cross the rung between them, so a heartbeat kept (and
    clock-advanced) by the claim was then dropped by process(), the same lost day (a4 #62398 R1). Read here only
    when no caller passes it (tests driving shed() or process() directly).
    A recurring heartbeat of an agent who is off waits the same way, quietly: there is no one to wake.
    Reads NO value number (S1a). Fail-open: no gauge = no shedding."""
    tired = _tired(pressure(conn) if hot is _UNREAD else hot)
    due = [t for t in due if t.get("kind") != "heartbeat" or t.get("once") or reader(t["agent"]) == t["agent"]]
    kept = [t for t in due
            if t.get("kind") != "heartbeat" or int(t.get("premium") or 0) > 0 or not tired(t["agent"])]
    for t in due:
        if t not in kept:
            print(f"shed {t['agent']}/{t['name']} (too tired: the usual work would outrun its login's limit)")
    return kept


# ------------------------------------------------------------ the wake chokepoint (S1c)
_residents = None


def residents() -> set[str]:
    """Agents with a resident Claude body: a charter in the agents/ tree (the org structure's one
    authority; spawn.sh finds a charter by name at any depth). Only a wake TO one of these spends
    plan quota. The owner and the family chats are humans behind bridges, and a peer org is
    someone else's quota, so their wakes are never held — least of all the out-of-band owner
    alarm, which fires exactly when quota pressure latches the fleet. Unreadable tree → empty set
    → nothing held (fail-open: deliver)."""
    global _residents
    if _residents is None:
        try:
            from astryx.core import charter
            _residents = set(charter.roster())
        except Exception:
            _residents = set()
    return _residents


def costs_quota(w: dict) -> bool:
    return (w.get("to_org") or "local") == "local" and w["to_agent"] in residents()


def relayed(w: dict) -> dict:
    """A check's own wake (ctx.say), for one of our agents: to its reader, naming who it was for when that isn't them."""
    to = w["to_agent"]
    if (w.get("to_org") or "local") != "local" or to not in residents() or reader(to) == to:
        return w
    return {**w, "to_agent": reader(to), "body": f"(for {to}, who is off) {w['body']}"}


def emit(conn, w: dict, held_from=None):
    """THE writer of trigger wakes. Byte-compatible with the insert sites it replaced: the check
    names from_agent/from_org/to_agent/to_org/thread/intent/body itself. No pending-coalesce here
    (that stays in say(), the pulse's own alarms); supersede happens only through hold()."""
    conn.execute(
        "INSERT INTO messages (from_agent, from_org, to_agent, to_org, thread, intent, body, delivery) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
        (w["from_agent"], w.get("from_org") or "local", w["to_agent"], w.get("to_org") or "local",
         w.get("thread"), w.get("intent") or "trigger", w["body"],
         json.dumps({"held_from": held_from.isoformat()}) if held_from else None))


_KEY = "agent=%s AND trigger=%s AND to_agent=%s AND coalesce(thread,'')=coalesce(%s,'')"


def hold(conn, t: dict, w: dict):
    """Persist a wake raised under pressure (P1-P3). APPEND by default: distinct news is never
    merged away. A byte-identical wake under the same key only bumps n. supersede=True (opt-in,
    for report-style wakes whose later body contains the earlier) replaces the key's held reports.
    Past HOLD_K per key the oldest are marked elided: kept, readable, released as ONE marker."""
    key = (t["agent"], t["name"], w["to_agent"], w.get("thread"))
    if w.get("supersede"):
        conn.execute(f"DELETE FROM held_wakes WHERE {_KEY} AND NOT elided AND supersede", key)
    elif conn.execute(
            f"UPDATE held_wakes SET n = n + 1 WHERE {_KEY} AND NOT elided AND body=%s "
            "AND from_agent=%s AND intent=%s RETURNING id",
            (*key, w["body"], w["from_agent"], w.get("intent") or "trigger")).fetchone():
        return
    conn.execute(
        "INSERT INTO held_wakes (agent, trigger, from_agent, from_org, to_agent, to_org, thread, "
        "intent, body, supersede) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (t["agent"], t["name"], w["from_agent"], w.get("from_org") or "local", w["to_agent"],
         w.get("to_org") or "local", w.get("thread"), w.get("intent") or "trigger", w["body"],
         bool(w.get("supersede"))))
    conn.execute(                              # past HOLD_K, the oldest become elided (0 rows usually)
        f"UPDATE held_wakes SET elided = true WHERE id IN (SELECT id FROM held_wakes WHERE {_KEY} "
        "AND NOT elided ORDER BY id DESC OFFSET %s)", (*key, HOLD_K))


def _held_for(raised_at, now) -> str:
    m = max(0, int((now - raised_at).total_seconds() // 60))
    return f"{m // 60}h{m % 60:02d}m" if m >= 60 else f"{m}m"


def release(conn, hot=None):
    """Deliver every held wake whose recipient is no longer too tired (`hot`, as shed() takes it: a wake held for a
    tired login stays held while another login rests), oldest first, in ONE transaction.
    Each body carries the facts a reader needs to judge staleness (P4), and delivery.held_from
    records the raised time (B2). Elided rows are announced by one marker per key and stay
    readable for 7 days after it."""
    with conn.transaction():
        now = conn.execute("SELECT now()").fetchone()[0]
        keys = conn.execute(
            "SELECT DISTINCT agent, trigger, to_agent, thread FROM held_wakes "
            "WHERE NOT elided OR released_at IS NULL").fetchall()
        tired = _tired(hot)
        for key in keys:
            if tired(key[2]):
                continue
            n, first = conn.execute(
                f"SELECT count(*), min(raised_at) FROM held_wakes WHERE {_KEY} "
                "AND elided AND released_at IS NULL", key).fetchone()
            rows = conn.execute(
                f"SELECT id, from_agent, from_org, to_agent, to_org, thread, intent, body, raised_at "
                f"FROM held_wakes WHERE {_KEY} AND NOT elided ORDER BY id", key).fetchall()
            if n:
                agent, trig, to, thread = key
                where = (f"agent='{agent}' AND trigger='{trig}' AND to_agent='{to}' "
                         f"AND coalesce(thread,'')='{thread or ''}' AND elided ORDER BY id")
                src = rows[0] if rows else None
                emit(conn, {"from_agent": src[1] if src else "pulse", "to_agent": to,
                            "to_org": src[4] if src else "local", "thread": thread,
                            "intent": src[6] if src else "trigger",
                            "body": f"[{n} earlier held wakes elided · first held "
                                    f"{first.astimezone().isoformat(timespec='seconds')} · read them: "
                                    f"SELECT body FROM held_wakes WHERE {where}]"})
            conn.execute(f"UPDATE held_wakes SET released_at = now() WHERE {_KEY} "
                         "AND elided AND released_at IS NULL", key)
            for (hid, fa, fo, ta, to_org, th, it, body, raised) in rows:
                stamp = (f"[held wake · raised {raised.astimezone().isoformat(timespec='seconds')} · "
                         f"held {_held_for(raised, now)} while its login was too tired for it]\n")
                emit(conn, {"from_agent": fa, "from_org": fo, "to_agent": ta, "to_org": to_org,
                            "thread": th, "intent": it, "body": stamp + body}, held_from=raised)
            conn.execute("DELETE FROM held_wakes WHERE id = ANY(%s)", ([r[0] for r in rows],))
        conn.execute("DELETE FROM held_wakes WHERE elided AND released_at < now() - interval '7 days'")


def process(conn, due: list[dict], now, hot=_UNREAD):
    """Evaluate the claimed triggers and route their wakes: the one path every trigger wake takes.

    Held = the RECIPIENT's login is too tired (pressure(): the usual pace would outrun its limit before it resets), the trigger has no survival
    flag (premium=0), AND the recipient spends plan quota (a resident agent). Per trigger, the state UPDATE and ALL of its wake writes (sends or holds) commit in ONE
    transaction (C1.3): if any part fails, nothing of it lands, the state is unchanged, and the
    check re-detects next tick (at-least-once, the duplicate direction). A held wake is persisted,
    never rewound, so no side effect of the evaluation re-runs. Returned fire strings take the same
    path, keeping say()'s header and its pending-coalesce when they are sent."""
    tired = _tired(pressure(conn) if hot is _UNREAD else hot)
    if any(t.get("kind") == "tool" for t in due):       # a tick's tool-call budget starts fresh every tick (a2 69982)
        from astryx.pulse import tool_trigger
        tool_trigger._spent[0] = 0.0
    try:
        release(conn, tired)
    except Exception as e:
        print(f"release failed (held wakes kept): {e}", file=sys.stderr)
    for t in shed(due, conn, tired):                 # evaluate outside the claim's lock
        try:
            fired, state, wakes = evaluate(t, conn)
            failed = False
        except Exception as e:
            fired, state, wakes = f"evaluator error: {e}", t["state"], []
            failed = True
        once = bool(t.get("once")) and bool(fired) and not failed
        survival, held = int(t.get("premium") or 0) > 0, False
        try:
            with conn.transaction():
                # Retired FIRST, in this transaction: no row back means another claim already fired it. A one-shot's
                # clock doesn't move at the claim (tick()), so a crash before here leaves it due, never a year away.
                if once and not conn.execute("UPDATE triggers SET off_reason='fired', enabled=false WHERE id=%s "
                                             "AND enabled RETURNING id", (t["id"],)).fetchone():
                    continue
                conn.execute("UPDATE triggers SET state=%s WHERE id=%s",
                             (json.dumps(state or {}), t["id"]))
                sent = False
                if fired:
                    to, header, body = addressed(t["agent"], t["name"], fired)
                    if not survival and to in residents() and tired(to):
                        held = True
                        hold(conn, t, {"from_agent": "pulse", "to_agent": to, "intent": "trigger", "body": body})
                    else:                          # a one-shot is never swallowed by an unread wake
                        sent = post(to, header, body, conn, coalesce=not once, refresh="_swallowed" not in t) or sent
                        if not sent and "_swallowed" in t:       # F1h: unread, so the rows stay untold and still due
                            conn.execute("UPDATE triggers SET state=%s WHERE id=%s",
                                         (json.dumps(t["_swallowed"]), t["id"]))
                    if t.get("_off") and "_swallowed" in t:
                        conn.execute("UPDATE triggers SET off_reason=%s, enabled=false WHERE id=%s", (t["_off"], t["id"]))
                for w in map(relayed, wakes):
                    if not survival and costs_quota(w) and tired(w["to_agent"]):
                        held = True
                        hold(conn, t, w)
                    else:
                        emit(conn, w)
                        sent = True
                if sent:
                    conn.execute("UPDATE triggers SET last_fired=%s WHERE id=%s", (now, t["id"]))
                    print(f"fired {t['agent']}/{t['name']}")
                elif held:
                    print(f"wake held {t['agent']}/{t['name']} (too tired)")
        except Exception as e:
            print(f"wake write failed {t['agent']}/{t['name']} — state kept, re-detects next tick: {e}",
                  file=sys.stderr)


def _next_fire(schedule, now, prev_next_fire):
    """The slot STRICTLY AFTER the one just claimed (goal 18; restored 11-12 after the 11-10 upstream merge dropped it).
    `now` is the python clock read at tick() start, BEFORE reconcile() widens the gap to the DB clock the
    `next_fire <= now()` claim uses, so at a cron boundary `now` can sit just BEFORE the slot the claim took, and
    croniter(now) hands back that same slot: it fires again on the next tick. Flooring the base at the claimed
    slot makes get_next move strictly past it. prev_next_fire comes back from timestamptz as UTC; .astimezone()
    puts it in server-local tz like `now`, because croniter reads cron fields in the base's own tz."""
    base = max(now, prev_next_fire.astimezone()) if prev_next_fire else now
    return croniter(schedule, base).get_next(datetime)


def tick():
    # LOCAL time, tz-aware: cron fields mean the server's own wall clock, so a
    # "3am review" is 3am wherever this org lives — never UTC (owner decree
    # 2026-07-25; the night-review fired at 7-9am PKT for two days).
    now = datetime.now().astimezone()
    with psycopg.connect(_dsn(), autocommit=True) as conn:
        normalize(conn)
        py_ok = reconcile(conn)
        hot = pressure(conn)           # ONE gauge read per tick: the claim's shed and process() must agree (a4 #62398)
        with conn.transaction():
            due = conn.execute(
                """SELECT id, agent, name, schedule, kind, check_src, state, note, premium, watch, renag, after_for, once,
                          next_fire, tool, args
                   FROM triggers WHERE enabled AND next_fire <= now()
                   ORDER BY next_fire FOR UPDATE SKIP LOCKED""").fetchall()
            cols = ["id", "agent", "name", "schedule", "kind", "check_src", "state",
                    "note", "premium", "watch", "renag", "after_for", "once", "next_fire", "tool", "args"]
            due = [dict(zip(cols, r)) for r in due]
            if not py_ok:              # astryx won't import: python checks stay unclaimed, clocks unadvanced (each
                due = [t for t in due if t["kind"] != "python"]   # would crash on the same ImportError); they fire
                                                                   # on the first tick it imports again
            # A shed heartbeat stays unclaimed the same way, BEFORE its clock moves (medic #62336): shed() ran only in
            # process(), after this loop had advanced it to its next cron instant, so a daily heartbeat shed under
            # pressure lost its whole day, with no held row and no message. Now it waits, as R3 says.
            due = shed(due, conn, hot)             # waiting rows lead ORDER BY next_fire: a LIMIT on this claim would
                                                   # let them starve every other trigger (a4 #62398 b)
            for t in due:                          # advance clocks inside the claim
                if t["once"] and t["kind"] == "heartbeat":     # its evaluation IS its wake: stays due until process()
                    conn.execute("UPDATE triggers SET last_eval=%s WHERE id=%s", (now, t["id"]))   # retires it
                    continue
                try:
                    nxt = _next_fire(t["schedule"], now, t["next_fire"])
                except Exception:
                    conn.execute("UPDATE triggers SET off_reason='bad_schedule', enabled=false WHERE id=%s", (t["id"],))
                    say(t["agent"], t["name"], f"bad schedule '{t['schedule']}', disabled", conn, coalesce=False)
                    continue
                conn.execute("UPDATE triggers SET next_fire=%s, last_eval=%s WHERE id=%s",
                             (nxt, now, t["id"]))
        process(conn, due, now, hot)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--names"] and len(sys.argv) == 3:
        # The names reconcile would register from ONE file (discover: its import closure, multi-line decorators,
        # shims), as a JSON list; rc 1 with the reason if it doesn't load. the trigger tool clears exactly these
        # tombstones (a4 #49496). Run by the caller's interpreter, as the tick's own children are.
        PY = sys.executable
        found = discover(Path(sys.argv[2]).resolve())
        if isinstance(found, str):
            print(found, file=sys.stderr)
            sys.exit(1)
        print(json.dumps([t["name"] for t in found]))
        sys.exit(0)
    try:
        tick()
    except Exception as e:
        print(f"pulse tick failed: {e}", file=sys.stderr)
        sys.exit(1)
