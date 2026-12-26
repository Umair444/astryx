"""The chat workspace's table → chart logic (iteration 9): the caption/scale parser, number reading, the form picker and
the formatting rule (a figure in a named scale, or under 100,000, is written out, never abbreviated to K/M/B).
The cases are TypeScript (tests/web/chat_tables_cases.ts), bundled with the web app's own esbuild and run under node.

    venv/bin/python tests/test_chat_tables.py
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from node_ts import run_ts, ts_unavailable  # noqa: E402

if (why := ts_unavailable()):
    print(f"SKIP: {why}")
    sys.exit(77)
rc, out, err = run_ts(REPO / "tests/web/chat_tables_cases.ts")
print(out, end="")
print(err, end="", file=sys.stderr)
sys.exit(rc)
