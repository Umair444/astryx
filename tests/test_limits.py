#!/usr/bin/env python3
"""Oracle: astryx.core.limits (docs/design/plugins.md §11): the org as a DAG, usage rolled up once per ancestor, the
walk that refuses at the first node with no room, and fails closed on a usage it can't read."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src")]
from astryx.core import limits as L  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok else ""))
    if not ok:
        FAILS.append(name)


T = L.tree_of({"cook": "kitchen/hot", "chef": "kitchen", "seed": ""}, ["faran"],
              [{"entity": "branch:kitchen", "calls_day": 10}, {"entity": "key:anthropic-1", "tokens_day": 5000},
               {"entity": "agent:ghost", "calls_day": 0}],
              keys={"cook": "anthropic-1", "chef": "anthropic-1"})
arm("an agent sits under its branch chain and its key", T["agent:cook"]["parents"] == ["branch:kitchen/hot", "key:anthropic-1"]
    and T["branch:kitchen/hot"]["parents"] == ["branch:kitchen"] and T["branch:kitchen"]["parents"] == ["agents"], T)
arm("a top-level agent sits under agents; a member under members", T["agent:seed"]["parents"] == ["agents"]
    and T["member:faran"]["parents"] == ["members"])
arm("a limit on an agent the tree doesn't know still binds (under agents)", T["agent:ghost"] == {"parents": ["agents"], "calls": 0, "tokens": None})
arm("ancestors: each once, a diamond included", L.ancestors("agent:cook", T) == [
    "agent:cook", "branch:kitchen/hot", "key:anthropic-1", "branch:kitchen", "org", "agents"], L.ancestors("agent:cook", T))
arm("a loop ends", L.ancestors("a", {"a": {"parents": ["b"]}, "b": {"parents": ["a"]}}) == ["a", "b"])
U = L.rollup(T, {"agent:cook": {"calls": 3, "tokens": 100}, "agent:chef": {"calls": 4}})
arm("L2: a leaf reaching org by two routes (its branch, its key) counts ONCE there", U["org"] == {"calls": 7, "tokens": 100}
    and U["key:anthropic-1"]["calls"] == 7 and U["branch:kitchen"]["calls"] == 7 and U["branch:kitchen/hot"]["calls"] == 3, U)
arm("every node has a reading, 0 when nothing ran", U["member:faran"] == {"calls": 0, "tokens": 0})
arm("room everywhere: no reason", L.over("agent:cook", U, T, "calls") == "")
U2 = L.rollup(T, {"agent:cook": {"calls": 6}, "agent:chef": {"calls": 4}})
arm("a branch at its limit refuses its agents", "branch:kitchen" in L.over("agent:cook", U2, T, "calls")
    and "branch:kitchen" in L.over("agent:chef", U2, T, "calls") and L.over("agent:seed", U2, T, "calls") == "")
arm("a key at its token cap refuses every agent on it", "key:anthropic-1" in L.over(
    "agent:chef", L.rollup(T, {"agent:cook": {"tokens": 5000}}), T, "tokens"))
arm("a limited node with no reading waits (fails closed)", "can't be read" in L.over("agent:cook", {}, T, "calls"))
arm("an unlimited dimension never waits", L.over("agent:seed", {}, T, "tokens") == "")
arm("a limit of 0 refuses at once", "agent:ghost" in L.over("agent:ghost", L.rollup(T, {}), T, "calls"))
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
