#!/usr/bin/env python3
"""astryx · pulse_run — the isolation boundary for one python check.

Usage: pulse_run.py <file> <func>   with {"state": {...}} on stdin.
Prints {"state": {...}, "fire": str|null, "wakes": [...]}. Killed by the pulse after 30s.

WAKES (goal 4227 S1c): a check never writes messages itself. It calls ctx.say(), which QUEUES the
wake; the pulse delivers it after evaluation, or holds it under quota pressure (held_wakes). The
Ctx.sql door refuses any statement that inserts into messages, loudly (an evaluator error to the
check's owner). It's a guardrail against old-style checks, not prevention: a same-uid check that
opens its own connection bypasses it.
"""
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves (goal 10224 S4)
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
from astryx.paths import repo_root  # noqa: E402
from astryx import config, paths  # noqa: E402
from astryx.pulse import shipped  # noqa: E402
import json
import os
import re
import runpy
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import requests

REPO = repo_root(__file__)
LOG_KEEP = 50                      # ctx.log lines a trigger keeps (state["_log"])
LOG_WIDTH = 300                    # … and the characters kept of each


def _dsn() -> str:
    # env first: an oracle's fixture DB (S1c). Read when used, never at import (seed #61038: CI has no DSN)
    return config.dsn(paths.estate(__file__) / ".env")


def __getattr__(name):            # `pulse_run.DSN` still reads it, lazily
    if name == "DSN":
        return _dsn()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_WAKE_WRITE = re.compile(r'\bINSERT\s+INTO\s+(?:"?public"?\s*\.\s*)?"?messages"?(?![\w"])', re.I)


class Ctx:
    def __init__(self, state):
        self.state = state
        self.wakes = []
        self._conn = None

    def say(self, to, body, *, thread=None, intent="trigger", from_agent="pulse",
            from_org="local", to_org="local", supersede=False, durable=False):
        """Queue a wake. The pulse writes it after this evaluation, byte for byte as given here,
        or holds it under quota pressure. supersede=True only where a later wake contains the
        earlier one (a per-tick report); distinct news keeps the default so none is merged away.
        durable=True: delivered even if this evaluation later RAISES OR HANGS past the pulse's
        timeout (otherwise a failed evaluation delivers none of its wakes). It is written to stdout
        the moment it is queued, so even a killed process hands it over. ONLY for a last-resort
        alarm whose dedup reads the WIRE, not ctx.state, or a deterministic failure would re-send it
        every tick; tests/test_wake_chokepoint.py holds the declared list of such sites."""
        w = {"to_agent": to, "body": str(body), "thread": thread, "intent": intent,
             "from_agent": from_agent, "from_org": from_org, "to_org": to_org,
             "supersede": bool(supersede), "durable": bool(durable)}
        self.wakes.append(w)
        if durable:                   # handed over NOW: survives a later raise, hang or kill
            print(json.dumps({"durable_wake": w}, default=str), flush=True)

    def log(self, line):
        """Record a run that decided nothing: no wake, just a line the observatory's trigger view
        shows, so a quiet check is visibly working. say() is a decision due; log() is the rest.
        Kept in state["_log"], the last LOG_KEEP lines, each cut to LOG_WIDTH characters. A line is a
        viewable page: shapes and counts only, never personal data (local.md's personal tier)."""
        self.state["_log"] = (self.state.get("_log") or [])[-(LOG_KEEP - 1):] + [
            {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "line": str(line)[:LOG_WIDTH]}]

    def sql(self, query, params=()):
        if _WAKE_WRITE.search(_COMMENT.sub(" ", str(query))):
            raise PermissionError("checks don't write messages: queue the wake with ctx.say(to, body, "
                                  "thread=, intent=, from_agent=) and the pulse delivers or holds it "
                                  "(goal 4227 S1c)")
        if self._conn is None:
            self._conn = psycopg.connect(_dsn(), autocommit=True)
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            if cur.description is None:      # INSERT/UPDATE/etc. — no result set
                return []
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def http(self, url, **kw):
        return requests.get(url, timeout=15, **kw).text


def main():
    file, func = sys.argv[1], sys.argv[2]
    payload = json.load(sys.stdin)
    # a check's file is the ORG's (its HOME's triggers/), as the pulse found it: from the checkout, another org of a cog ran the
    # primary's file of that name, or none (12-29: lab's backup had not run since 10-20)
    home = paths.estate(__file__)
    sys.path.insert(0, str(REPO))
    # what it imports from triggers/ is its org's too, and ONLY its org's: triggers/ has no __init__.py, so on sys.path the two
    # trees' would merge, and a helper this org lacks would quietly be the primary's (abstractor-1 81093)
    sys.modules["triggers"] = own = types.ModuleType("triggers")
    own.__path__ = [str(home / "triggers")]
    mod = runpy.run_path(str(shipped.source(file, home)))
    ctx = Ctx(payload.get("state") or {})
    fire = mod[func](ctx)             # durable wakes were already printed as they were queued
    print(json.dumps({"state": ctx.state,
                      "fire": fire if isinstance(fire, str) else None,
                      "wakes": ctx.wakes},
                     default=str))


if __name__ == "__main__":
    main()
