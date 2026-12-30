"""node_ts — run one of the tests/*.ts node suites, on any node.

The suites import the web app's own modules, written for its bundler: extensionless imports and import.meta.env. No node
loads those as they are, not even one that strips types. So a suite is bundled first with the app's own esbuild (no new
dependency) into a temporary .mjs, then run: same code, same arguments, same exit code.

    from node_ts import run_ts
    rc, out, err = run_ts(REPO / "tests/pilot_egress_test.ts", CATALOG)
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WEB = REPO / "observatory/web"
ESBUILD = WEB / "node_modules/.bin/esbuild"


def node_bin() -> str | None:
    """The node itself, for a test that changes HOME or PATH: `node` may be a version manager's shim, which finds nothing
    from a HOME that isn't the user's. None when there is no node that runs."""
    if not (node := shutil.which("node")):
        return None
    r = subprocess.run([node, "-p", "process.execPath"], capture_output=True, text=True, timeout=30)
    return r.stdout.strip() or None if r.returncode == 0 else None


def ts_unavailable() -> str | None:
    """Why no .ts suite can run on THIS checkout, or None. Only the absent bundler counts (a clean clone, no npm
    ci): a missing node is a missing runtime the suites need, and stays the caller's FAIL."""
    return None if ESBUILD.exists() else f"{ESBUILD} is missing (npm ci in observatory/web)"


def run_ts(suite: Path, *args, timeout: int = 60) -> tuple[int, str, str]:
    node = shutil.which("node")
    if not node:
        return 127, "", "node is not installed"
    if (why := ts_unavailable()):
        return 127, "", why
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / (suite.stem + ".mjs")
        b = subprocess.run([str(ESBUILD), str(suite), "--bundle", "--platform=node", "--format=esm", "--log-level=error",
                            "--define:import.meta.env={}", f"--outfile={out}"], capture_output=True, text=True, timeout=timeout,
                           cwd=WEB)
        if b.returncode:
            return b.returncode, b.stdout, b.stderr
        r = subprocess.run([node, str(out), *map(str, args)], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
