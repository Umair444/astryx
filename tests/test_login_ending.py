#!/usr/bin/env python3
"""Oracle: the login watch (pulse/shipped_triggers/login_ending.py), on a fixture database and a planted sign-in file.

  E  ends: the sign-in's end date and nothing else of it; no file, no date, a torn file: None
  L  levels: fine, within SOON, the last day, its time up; a refused turn is the worst whatever the date says
  R  refused turns: a `stopped` step with authentication_failed stands until something is done on the SAME login,
     however long ago it was; another stop (a usage limit) is none
  W  the watch: rings the owner on every channel, with the step to take; once per cadence; says when it works again, and that
     mail went unanswered; an org on a token of its own is judged by its turns alone
Exit 0 pass · 1 fail · 77 no fixture database."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]
fails = 0


def arm(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"\n        {detail}"))


try:
    from astryx.security.sqlguard.fixture import fixture_db
    fx = fixture_db()
    db = fx.__enter__()
except Exception as e:  # noqa: BLE001
    print(f"  NOT RUN: no fixture database ({type(e).__name__})")
    sys.exit(77)
try:
    os.environ["ASTRYX_DSN"] = db["url"]  # org-home: fixture-bound: the test BINDS its fixture DSN here (a write)
    import psycopg
    from astryx.core import usage_refresh as U
    from astryx.pulse.pulse_run import Ctx
    from astryx.pulse.shipped_triggers import login_ending as W
    cred = Path(tempfile.mkdtemp(prefix="login-ending-")) / "cred.json"
    U.CRED = cred
    NOW, DAY = time.time(), 24 * 3600

    def sign_in(days):
        cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "fx-secret-a", "refreshToken": "fx-secret-r",
                                                      "refreshTokenExpiresAt": int((NOW + days * DAY) * 1000)}}))

    print("E ends")
    arm("no file: None", U.ends() is None)
    sign_in(28)
    arm("the date, in seconds", abs(U.ends() - (NOW + 28 * DAY)) < 1, U.ends())
    for what, text in (("a torn file", '{"claudeAi'), ("no date", '{"claudeAiOauth": {}}'), ("no sign-in", "{}"), ("a null one", '{"claudeAiOauth": null}')):
        cred.write_text(text)
        arm(f"{what}: None", U.ends() is None)

    print("L levels")
    got = [W.judge(NOW + d * DAY, [], NOW) for d in (28, 5.1, 4.9, 0.9, -0.1)]
    arm("fine, fine, soon, the last day, ended", got == [0, 0, 1, 2, 3], got)
    arm("a refused turn is the worst, whatever the date; no date and none refused is fine", W.judge(NOW + 28 * DAY, [("cook", "")], NOW) == 3
        and W.judge(None, [], NOW) == 0)

    c = psycopg.connect(db["url"], autocommit=True)
    def stop(who, err, ago, key="", kind="stopped"):
        c.execute("INSERT INTO steps (agent, kind, content, meta, ts) VALUES (%s, %s, 'x', %s, now() - make_interval(mins => %s))",
                  (who, kind, json.dumps({**({"error": err} if err else {}), **({"run_on": key} if key else {})}), ago))
    turn = lambda who, run_on, ago: c.execute("INSERT INTO turns (agent, run_on, ended_at) VALUES (%s, %s, now() - make_interval(mins => %s))",  # noqa: E731
                                              (who, run_on, ago))
    c.execute("INSERT INTO route (channel, chat, agent, purpose, rule, opened_by) VALUES ('telegram', '777', 'seed', 'standing', "
              "'{\"enabled\": true}', 'owner'), ('discord', '888', 'seed', 'standing', '{\"enabled\": true}', 'owner')")
    refused = lambda: [(r["agent"], r["key"]) for r in Ctx({}).sql(W.REFUSED)]      # noqa: E731

    print("R refused turns")
    stop("cook", "rate_limit", 60)
    arm("a usage limit is none", refused() == [], refused())
    stop("cook", "authentication_failed", 60 * 24 * 8)
    arm("one of 8 days ago with nothing done since still stands: quiet is no sign that it works", refused() == [("cook", "")], refused())
    stop("cook", "authentication_failed", 50, "work")
    arm("moved to another key and refused there too: each on the login it happened on", refused() == [("cook", ""), ("cook", "work")], refused())
    turn("baker", None, 10)
    arm("a turn on the org's login clears that one, not the key's", refused() == [("cook", "work")], refused())
    stop("baker", None, 9, kind="tool")
    arm("...nor does a tool used on the org's", refused() == [("cook", "work")], refused())
    stop("cook", None, 5, "work", kind="tool")
    arm("a tool used on the key, in a turn still going, does: a long turn is no lockout", refused() == [], refused())
    c.execute("DELETE FROM steps")
    t = W.says(3, None, [("cook", ""), ("baker", "work")], NOW)
    arm("each remedy fits its login: /login for the org's, the Keys page for a key", "(cook refused)" in t and "/login" in t
        and "'work' is refused, so baker" in t and "Keys" in t and "/login" not in W.says(3, None, [("baker", "work")], NOW), t)
    t = W.says(3, NOW - 1, [("baker", "work")], NOW)
    arm("the org's login over AND a key refused: both remedies", "/login" in t and "'work' is refused" in t, t)
    both = [("cook", ""), ("cook", "gone"), ("cook", "work")]
    arm("a refusal on a key he removed is dropped; on an unreadable list of keys, none is", W.standing(both, {"work": {}}, True)
        == [("cook", ""), ("cook", "work")] and W.standing(both, {}, True) == both and W.standing(both, {}, False) == [("cook", "")])

    print("W the watch")
    ctx = Ctx({})
    sign_in(28)
    arm("a fresh sign-in is silent", W.login_ending(ctx) is None and not ctx.wakes)
    sign_in(3)
    said = W.login_ending(ctx) or ""
    arm("three days before: the owner is rung on every channel, with the date and the step", sorted(w["thread"] for w in ctx.wakes)
        == ["dc:888", "tg:777"] and all(w["to_agent"] == "owner" and "ends on" in w["body"] and "/login" in w["body"] for w in ctx.wakes)
        and "The owner was told" in said, (said, ctx.wakes))
    arm("...and once, not every ten minutes", W.login_ending(ctx) is None and len(ctx.wakes) == 2)
    stop("cook", "authentication_failed", 0)
    said = W.login_ending(ctx) or ""
    arm("a turn refused: said at once, naming who", "can't work" in said and "cook refused" in said and len(ctx.wakes) == 4, said)
    c.execute("DELETE FROM route WHERE channel <> 'telegram'")
    sign_in(28)
    c.execute("INSERT INTO turns (agent, ended_at) VALUES ('cook', now() + interval '1 second')")
    said = W.login_ending(ctx) or ""
    arm("signed in and a turn went through: he is told once, and the agent that mail went unanswered", "works, until" in said
        and "unanswered" in said and len(ctx.wakes) == 5 and "unanswered" not in ctx.wakes[-1]["body"], (said, ctx.wakes[-1]))
    arm("...then silence", W.login_ending(ctx) is None)
    sign_in(-1)
    real, W.config.get = W.config.get, lambda k, *a, **kw: "fx-token" if k == "CLAUDE_CODE_OAUTH_TOKEN" else real(k, *a, **kw)
    arm("an org on a token of its own isn't judged by the host's sign-in", W.login_ending(Ctx({})) is None)
    W.config.get = real
    host, W.orgs.runs_host = W.orgs.runs_host, lambda *a: False
    arm("a cog's other org leaves the host's sign-in to the primary: one ring", W.login_ending(Ctx({})) is None)
    stop("cook", "authentication_failed", -5)
    arm("...but hears of its own refused turns", "can't work" in (W.login_ending(Ctx({})) or ""))
    c.execute("DELETE FROM steps")
    W.orgs.runs_host = host
    c.execute("DELETE FROM route")
    arm("no channel reaches the owner: its reader is told to", "tell him" in (W.login_ending(Ctx({})) or ""))
    everything = json.dumps([ctx.wakes, ctx.state, said])
    arm("nothing of the sign-in but its date is ever said or kept", "fx-secret" not in everything)
    c.close()
finally:
    fx.__exit__(None, None, None)
print(f"{'FAIL' if fails else 'PASS'}: login watch ({fails} failing)")
sys.exit(1 if fails else 0)
