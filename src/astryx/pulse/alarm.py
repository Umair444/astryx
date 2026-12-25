"""astryx · pulse · alarm — when an alarm is said, and how it reaches the owner: one rule each for every alarm trigger.

    nag(level, last, now, every, about) -> (say, last')      pure
    ring_owner(ctx, body, down)         -> did any channel carry it

`level`   how bad it is now: 0 is fine, more is worse, None is "couldn't tell" (says nothing and forgets nothing: a failed
          look is not a recovery)
`about`   what it is about (the timers, the channels): a new name is news even at the same level
`every`   {level: seconds} until the same thing is said again
`last`    what this returned last time, kept in ctx.state. Lost, a standing condition is said once more, never less
`say`     "alarm", "recovered", or "" for nothing"""
from __future__ import annotations

from astryx.core import channels, routes

ROUTES = "SELECT id, channel, chat, agent, purpose, rule, person FROM route WHERE purpose = 'standing'"
AGENT = "seed"                           # whose doorbell an alarm of the org's own rings (bridges: "else seed's")


def nag(level: int | None, last: dict | None, now: float, every: dict[int, float], about=()) -> tuple[str, dict | None]:
    if level is None:
        return "", last
    if level == 0:
        return ("recovered" if last else ""), None
    if last and level <= last["level"] and set(about) <= set(last["about"]) and now - last["at"] < every[level]:
        return "", last
    return "alarm", {"level": level, "about": sorted(about), "at": now}


def doorbells(rows: list[dict], down=()) -> list[str]:
    """PURE. The thread of AGENT's own chat with the owner on every channel that isn't down."""
    from bridges.routing import resolve
    out = []
    for name, ch in channels.BY_NAME.items():
        home = resolve([routes.as_route(r) for r in rows if r["channel"] == name]).doorbell(AGENT)
        if home and name not in down:
            out.append(f"{ch.thread}:{home['chat']}")
    return out


def ring_owner(ctx, body: str, down=()) -> bool:
    """Say it on every channel where AGENT reaches the owner: a channel can be up and still not deliver, so none is trusted
    alone. A doorbell can be a group: a body here never carries anything personal."""
    threads = doorbells(ctx.sql(ROUTES), down)
    for thread in threads:
        ctx.say("owner", body, thread=thread)
    return bool(threads)
