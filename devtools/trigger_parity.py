"""Trigger parity: every live heartbeat and sql trigger row evaluates the same under two trees' pulse.evaluate, on a
fixture copy of the live rows (abstractor-2's BC-2 for plugins step 4). Python rows are excluded: evaluating them runs
their side effects (backups, sends). A watch's `seen` timestamps record the instant of evaluation, so they differ by
the gap between the two runs; fire text and wakes must be equal.

    LIVE_DSN=… ASTRYX_FIXTURE_ADMIN_DSN=… venv/bin/python devtools/trigger_parity.py <tree A> <tree B>"""
import importlib.util, json, os, sys, types
from pathlib import Path
A_TREE, B_TREE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(); LIVE = os.environ["LIVE_DSN"]
import psycopg
sys.path[:0] = [str(B_TREE / "src"), str(B_TREE)]
from astryx.security.sqlguard.fixture import fixture_db
cols = "agent, name, schedule, kind, check_src, state, note, premium, watch, renag, after_for, once"
with psycopg.connect(LIVE) as live:
    rows = live.execute(f"SELECT {cols} FROM triggers WHERE kind IN ('heartbeat','sql')").fetchall()
def load(tree):
    for k in [m for m in sys.modules if m == "astryx" or m.startswith("astryx.")]:
        del sys.modules[k]
    sys.path[0], sys.path[1] = str(tree / "src"), str(tree)
    import astryx.pulse.pulse as p
    return p
out = {}
with fixture_db() as db:
    with psycopg.connect(db["url"], autocommit=True) as c:
        for r in rows:
            c.execute(f"INSERT INTO triggers ({cols}, next_fire) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())",
                      [json.dumps(v) if isinstance(v, dict) else v for v in r])
        for tree in (A_TREE, B_TREE):
            p = load(tree)
            cur = c.execute("SELECT id, agent, name, schedule, kind, check_src, state, note, premium, watch, renag, after_for, once, next_fire FROM triggers ORDER BY id")
            names = [d.name for d in cur.description]
            res = []
            for row in cur.fetchall():
                t = dict(zip(names, row)); t["tool"] = None; t["args"] = None
                try:
                    f, s, w = p.evaluate(t, c)
                    s = {k: v for k, v in (s or {}).items() if k not in ("eval_ms",) and not k.endswith("_at")}
                    res.append((t["name"], (f or "")[:200].split("\n(due")[0], json.dumps(s, sort_keys=True, default=str)[:300], len(w)))
                except Exception as e:
                    res.append((t["name"], f"ERR {type(e).__name__}", "", 0))
            out[tree] = res
a, b = out[A_TREE], out[B_TREE]
same = sum(1 for x, y in zip(a, b) if x[:2] == y[:2] and x[3] == y[3])
print(f"rows: {len(a)} (heartbeat+sql); same fire and wakes: {same}; differ: {len(a) - same}")
for x, y in zip(a, b):
    if x[:2] != y[:2] or x[3] != y[3]:
        print("DIFF", x[0], "fire equal:", x[1] == y[1], "wakes equal:", x[3] == y[3]); print("  main:", x[2]); print("  plug:", y[2])
sys.exit(0 if same == len(a) else 1)
