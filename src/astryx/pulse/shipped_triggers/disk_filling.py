"""The shipped DISK watch: says the disk is filling while there is still room to say it.

2026-08-30: snapshots filled the disk, postgres crashed on ENOSPC, and the org was dead for six days with no warning. Every
5 minutes this reads how full the disks under the system and the org are, and wakes its agent, who can clear space; from
CRITICAL the owner hears it too. Usage has to fall 2 points under a threshold's floor to count as recovered, so a disk
sitting on the line doesn't ring and clear all day.

GRADE: detection, in the bands below full. At 100% the database is down and nothing here can speak.

Install (init.sh's diskfilling node, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.disk_filling import disk_filling  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why)
import shutil
import time

from astryx import orgs, trigger
from astryx.paths import repo_root
from astryx.pulse.alarm import nag, ring_owner

BANDS = ((95.0, 3), (90.0, 2), (80.0, 1))       # percent full -> level
CRITICAL = 3
SLACK = 2.0
EVERY = {1: 6 * 3600, 2: 3600, CRITICAL: 1200}
RECLAIM = (("snapper", "sudo snapper -c root cleanup number"), ("docker", "docker builder prune -f"), ("pacman", "sudo pacman -Sc"),
           ("apt-get", "sudo apt-get clean"), ("journalctl", "sudo journalctl --vacuum-size=500M"))


def percent(path) -> float | None:
    """How full the filesystem holding `path` is, as df counts it (of what users may fill)."""
    try:
        u = shutil.disk_usage(path)
    except OSError:
        return None
    return 100.0 * u.used / (u.used + u.free) if u.used + u.free else None


def level(pct: float | None) -> int | None:
    """PURE. None: unreadable, or in the slack under the lowest band, where nothing changes."""
    if pct is None or BANDS[-1][0] - SLACK <= pct < BANDS[-1][0]:
        return None
    return next((n for floor, n in BANDS if pct >= floor), 0)


def reclaim(have=shutil.which) -> str:
    """PURE given `have`. The ways to clear space this host has the tools for."""
    return " · ".join(f"`{cmd}`" for tool, cmd in RECLAIM if have(tool))


def here() -> bool:
    """The host is its operator's to watch, never a tenant's."""
    return orgs.runs_host()


@trigger("*/5 * * * *",
         note="disk watch: says when the disk passes 80, 90 and 95% (then the owner hears too), again while it stays there, "
              "and when it recovers.")
def disk_filling(ctx):
    pct = max((p for p in map(percent, ("/", repo_root(__file__))) if p is not None), default=None)
    before, now = ctx.state.get("last"), level(pct)
    say, ctx.state["last"] = nag(now, before, time.time(), EVERY)
    if not say:
        return None
    critical = CRITICAL in (now, (before or {}).get("level"))
    if say == "recovered":
        body = f"The disk is back to {pct:.0f}% full."
    else:
        body = f"The disk is {pct:.0f}% full. At 100% the database stops, and the org with it."
    told = critical and (" The owner was told." if ring_owner(ctx, body) else " No channel reaches the owner: tell him.")
    return body + (f" Clear space: {reclaim()}" if say == "alarm" else "") + (told or "")
