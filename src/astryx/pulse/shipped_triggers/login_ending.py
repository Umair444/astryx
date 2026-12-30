"""The shipped LOGIN watch: tells the owner before the Claude login his agents run on ends, and when it has.

A sign-in lasts a fixed time (about a month) and can't be renewed past it: from that moment every turn of every agent on it is
refused, and nobody who could say so can take a turn. On 12-29 the org sat silent for seven hours that way until he looked.

Every 10 minutes, from two facts:
  - when the sign-in ends: its date, the only thing read of it here (usage_refresh.ends, the one reader of that file). Skipped
    when the org runs on a token of its own (.env's CLAUDE_CODE_OAUTH_TOKEN), which has no date to read, and left to the
    primary in a cog: one sign-in on one host is one ring, whoever's agents share it;
  - refused turns: hooks/step.py records one as a `stopped` step, authentication_failed. It stands until something is done
    on the same login: a tool used, or a turn finished.
He is rung himself, on every channel that reaches him: from SOON days before (every other day), in the last day (twice), and
every 6 hours once turns are refused; then once when it works again. The pulse and the bridges take no turns, so they still can.

GRADE: detection. It needs this machine up and one channel working, and a refused login is only seen once an agent tries. The
steps are rows any process of the org can write: a forged refusal rings falsely (at most every 6 hours), a forged tool use hides
one. The date is read from no row.

Install (init.sh's loginending node and devtools/cog_add_org.py do, from astryx.pulse.shipped_triggers.shims):
  from astryx.pulse.shipped_triggers.login_ending import login_ending  # noqa: F401
"""
from __future__ import annotations
# imported as a module only (a trigger shim imports it), never run by path: no sys.path preamble and no import inside a
# top-level conditional (org_backup.py says why)
import time
from datetime import datetime

from astryx import config, orgs, paths, trigger
from astryx.core import usage_refresh, vault
from astryx.pulse.alarm import nag, ring_owner

DAY = 24 * 3600
SOON = 5 * DAY
EVERY = {1: 2 * DAY, 2: 12 * 3600, 3: 6 * 3600}
# (agent, key) whose newest refusal nothing done on the same login has followed: a finished turn, or a tool used in one still
# going (a refused turn uses none). `key`: the login it ran on, stamped where it happened (hooks/step.py; '' is the org's own).
# No age limit: only something done ends it. Agents stop trying, so a refusal going quiet is no sign that it works
REFUSED = ("SELECT agent, key FROM (SELECT agent, coalesce(meta->>'run_on', '') AS key, max(ts) AS ts FROM steps WHERE kind = 'stopped' "
           "AND meta->>'error' = 'authentication_failed' GROUP BY 1, 2) no WHERE NOT EXISTS (SELECT 1 FROM turns t WHERE "
           "t.ended_at > no.ts AND coalesce(t.run_on, '') = no.key) AND NOT EXISTS (SELECT 1 FROM steps d WHERE d.kind = 'tool' "
           "AND d.ts > no.ts AND coalesce(d.meta->>'run_on', '') = no.key) ORDER BY 1, 2")
HOW = "On the computer astryx runs on, open a terminal, run `claude`, type /login and follow the browser."


def judge(ends: float | None, refused: list[tuple[str, str]], now: float) -> int:
    """PURE. 3: turns are refused, or its time is up; 2: it ends within a day; 1: within SOON; 0: fine."""
    if refused or (ends is not None and ends <= now):
        return 3
    return 0 if ends is None else 2 if ends - now <= DAY else 1 if ends - now <= SOON else 0


def standing(refused: list[tuple[str, str]], keys: dict, listed: bool) -> list[tuple[str, str]]:
    """PURE. Without the refusals on a key the owner has since removed: nothing will ever be done on it again, and it is nobody's
    to renew. `listed`: the list of keys is there; there and empty is one that can't be read, and drops nothing."""
    return [(a, k) for a, k in refused if not k or k in keys or (listed and not keys)]


def says(level: int, ends: float | None, refused: list[tuple[str, str]], now: float) -> str:
    """PURE. What the owner is told: the org's own login has one remedy, a key he added another."""
    if level < 3:
        when = datetime.fromtimestamp(ends).astimezone().strftime("%A %d %B, %H:%M")
        return f"Your agents' Claude login ends on {when}. Sign in again before then and nothing stops. {HOW}"
    out, keys = [], sorted({k for _, k in refused if k})
    ours = [a for a, k in refused if not k]
    if ours or not refused or (ends is not None and ends <= now):
        out.append("Your agents can't work: their Claude login has ended" + (f" ({', '.join(ours)} refused)" if ours else "")
                   + f". They stay silent until you sign in again. {HOW}")
    for key in keys:
        out.append(f"The key {key!r} is refused, so {', '.join(a for a, k in refused if k == key)} can't work. Renew it in astryx, "
                   "under Keys.")
    return " ".join(out)


@trigger("*/10 * * * *",
         note="login watch: tells the owner on his channels some days before the Claude login his agents run on ends, and when "
              "their turns are refused, with the step to take; and once it works again.")
def login_ending(ctx):
    now = time.time()
    ends = usage_refresh.ends() if orgs.runs_host() and not config.get("CLAUDE_CODE_OAUTH_TOKEN", env_first=False) else None
    est = paths.estate(__file__)
    refused = standing([(r["agent"], r["key"]) for r in ctx.sql(REFUSED)], vault.load(est), vault.path(est).is_file())
    before = ctx.state.get("last")
    level = judge(ends, refused, now)
    say, ctx.state["last"] = nag(level, before, now, EVERY, [k or "org" for _, k in refused])
    if not say:
        return None
    body = says(level, ends, refused, now) if say == "alarm" else (
        "Signed in: your agents' Claude login works" + (f", until {datetime.fromtimestamp(ends).astimezone():%A %d %B}." if ends else "."))
    told = ring_owner(ctx, body)
    after = " Turns were refused meanwhile: see whose messages went unanswered." if say == "recovered" and before["level"] == 3 else ""
    return body + after + (" The owner was told." if told else " No channel reaches the owner: tell him.")
