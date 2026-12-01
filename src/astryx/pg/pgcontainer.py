"""astryx · pgcontainer — the postgres container's name for python, asked of its ONE source, scripts/pgcontainer.sh
(PG_CONTAINER in the environment, else the runtime's configured ARUN_PG_CONTAINER, else PG_CONTAINER in the org's .env,
else the runtime's default).
Never a second copy of the rule: the shell file is sourced and its answer read back."""
from __future__ import annotations

import subprocess
from pathlib import Path

from astryx.paths import repo_root

HELPER = repo_root(__file__) / "scripts" / "pgcontainer.sh"


def resolve(estate: str | Path) -> str:
    """The container name as scripts/pgcontainer.sh resolves it with `estate` (the org's .env beside it) as cwd."""
    r = subprocess.run(["bash", "-c", '. "$1" && printf %s "$PG_CONTAINER"', "pgcontainer", str(HELPER)],
                       cwd=str(estate), capture_output=True, text=True, timeout=10)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"scripts/pgcontainer.sh resolved no container (rc {r.returncode}): {r.stderr.strip()[:200]}")
    return r.stdout.strip()
