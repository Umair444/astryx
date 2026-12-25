"""astryx · pulse · nag — when a standing condition is said again. One rule for every alarm trigger, pure.

    nag(level, last, now, every, about) -> (say, last')

`level`   how bad it is now: 0 is fine, more is worse, None is "couldn't tell" (says nothing and forgets nothing: a failed
          look is not a recovery)
`about`   what it is about (the timers, the channels): a new name is news even at the same level
`every`   {level: seconds} until the same thing is said again
`last`    what this returned last time, kept in ctx.state. Lost, a standing condition is said once more, never less
`say`     "alarm", "recovered", or "" for nothing"""
from __future__ import annotations


def nag(level: int | None, last: dict | None, now: float, every: dict[int, float], about=()) -> tuple[str, dict | None]:
    if level is None:
        return "", last
    if level == 0:
        return ("recovered" if last else ""), None
    if last and level <= last["level"] and set(about) <= set(last["about"]) and now - last["at"] < every[level]:
        return "", last
    return "alarm", {"level": level, "about": sorted(about), "at": now}
