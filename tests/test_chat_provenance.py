"""The chat workspace's provenance-footer detector (iteration 12): an answer's trailing "Source: …" line
(the chat draws it as a quiet footer, not body text). Real wire endings it takes, and the near-misses it leaves alone.
The cases are TypeScript (tests/web/chat_provenance_cases.ts), bundled with the web app's own esbuild and run under node.

    venv/bin/python tests/test_chat_provenance.py
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from node_ts import run_ts, ts_unavailable  # noqa: E402

if (why := ts_unavailable()):
    print(f"SKIP: {why}")
    sys.exit(77)
rc, out, err = run_ts(REPO / "tests/web/chat_provenance_cases.ts")
print(out, end="")
print(err, end="", file=sys.stderr)
sys.exit(rc)
