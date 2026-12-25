"""The shipped TIMER watch: says when one of the host's own timers has stopped doing its work.

2026-08-30: the timer that prunes snapshots had silently stopped, weeks before the disk filled. Every 15 minutes this asks
systemd for every ENABLED timer and names those that aren't running, or whose service's last run failed. The list is
systemd's, never one kept here: a timer someone disabled on purpose, or a host without it, is no news.

GRADE: detection. The pulse is a timer too, and can't report its own death: bridges/pulse_witness.py does.

Install (init.sh's timersfailing node, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.timers_failing import timers_failing  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why)
import subprocess
import time

from astryx import trigger
from astryx.pulse.nag import nag

EVERY = {1: 24 * 3600}


def systemctl(*args: str) -> str | None:
    try:
        r = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def units(shown: str) -> list[dict]:
    """PURE. `systemctl show` of several units: a block of KEY=value lines each, a blank line between."""
    return [dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
            for block in shown.split("\n\n") if block.strip()]


def failing(ask=systemctl) -> list[str] | None:
    """The enabled timers that aren't doing their work, each with why; None when systemd can't be asked."""
    listed = ask("list-unit-files", "--type=timer", "--state=enabled", "--no-legend", "--plain")
    if listed is None:
        return None
    names = [line.split()[0] for line in listed.splitlines() if line.strip()]
    timers = ask("show", "-p", "Id", "-p", "ActiveState", "-p", "Unit", *names) if names else ""
    if timers is None:
        return None
    out, running = [], []
    for t in units(timers):
        (running if t.get("ActiveState") == "active" else out).append(t)
    out = [f"{t['Id']} is enabled but not running" for t in out]
    services = ask("show", "-p", "Id", "-p", "Result", *[t["Unit"] for t in running]) if running else ""
    if services is None:
        return None
    return out + [f"{s['Id']} failed its last run ({s['Result']})" for s in units(services) if s.get("Result") != "success"]


@trigger("*/15 * * * *",
         note="timer watch: names an enabled systemd timer that isn't running or whose service last failed, once a day while "
              "it lasts.")
def timers_failing(ctx):
    bad = failing()
    say, ctx.state["last"] = nag(None if bad is None else int(bool(bad)), ctx.state.get("last"), time.time(), EVERY, bad or ())
    if not say:
        return None
    if say == "recovered":
        return "The host's timers are all doing their work again."
    return "On this host: " + "; ".join(bad) + ". `systemctl status <unit>` says why."
