"""The shipped PLUGIN watch: says when a plugin did something the ledger can't explain (docs/design/plugins.md §5, H3).

Locally the gateway is a convention: an agent at the org's uid can go around it. The view plugin_unexplained holds what doesn't add up: an effect with no basis, an approval that wasn't given for exactly
that call, an allowance nobody set, an approval consumed with no call. Empty is the only healthy state. Every 5 minutes this
reads it and names each new row once, all of them again daily while they stand.

The owner hears it himself, on every channel that reaches him, as well as this check's agent: whoever went around the gateway
is an agent of ours, maybe the one that reads this. A read that fails raises, and the pulse says the check crashed: "couldn't
look" never passes for "empty".

GRADE: detection, of a call that reached the ledger with no approval, allowance or channel that matches it. Not seen: a call
made straight to a plugin's socket that wrote no row, and an actor at the org's uid who writes a matching approval and call, or
deletes the rows.

Install (init.sh's pluginwatch node and devtools/cog_add_org.py do, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.plugin_unexplained import plugin_unexplained  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why)
import time

from astryx import trigger
from astryx.pulse.alarm import nag, ring_owner

EVERY = {1: 24 * 3600}
SHOWN = 10
UNEXPLAINED = "SELECT kind, id, ts, caller, plugin, tool, basis FROM plugin_unexplained ORDER BY ts DESC, kind, id"


def line(r: dict) -> str:
    """PURE. One row: the plugin's call or the approval, who asked, and what is wrong. Never its arguments; each name cut, since
    whoever wrote the row chose it."""
    plugin, tool, caller = (str(r[k])[:80] for k in ("plugin", "tool", "caller"))
    return f"{r['kind']} {r['id']}: {plugin}.{tool} by {caller} at {r['ts'].astimezone():%m-%d %H:%M} (basis: {r['basis']})"


@trigger("*/5 * * * *",
         note="plugin watch: names a plugin call no approval, allowance or channel explains, or an approval used with no call; "
              "the ledger of an honest org has none.")
def plugin_unexplained(ctx):
    rows = ctx.sql(UNEXPLAINED)
    say, ctx.state["last"] = nag(int(bool(rows)), ctx.state.get("last"), time.time(), EVERY, [f"{r['kind']}:{r['id']}" for r in rows])
    if say != "alarm":                    # a ledger row doesn't explain itself later: a shrinking list is no news
        return None
    more = f"; and {len(rows) - SHOWN} more" if len(rows) > SHOWN else ""
    body = (f"PLUGIN CALLS NOTHING EXPLAINS ({len(rows)}): " + "; ".join(map(line, rows[:SHOWN])) + more
            + ". Someone may have gone around the gateway. If it is real, turn the plugin off on the Plugins page first, then find out who.")
    return body + (" The owner was told." if ring_owner(ctx, body) else " No channel reaches the owner: tell him.")
