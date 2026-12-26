"""Authored mutants for who gets which tool server: mcp/registry.json (the one list) and src/astryx/core/mcp_servers.py, which
writes each agent's .mcp.json from it. The oracle renders a real home through spawn.sh (tests/test_spawn_wiring.py).

    venv/bin/python devtools/mutation_probe.py tests/mutants_mcp_servers.py
"""
from pathlib import Path

ORACLE = Path(__file__).resolve().parents[1] / "tests" / "test_spawn_wiring.py"
REGISTRY, RENDER = "mcp/registry.json", "src/astryx/core/mcp_servers.py"
EVERY = '"mcp/tools/server.py"\n    ],\n    "author": "forge",\n    "who": "every"'
MUTANTS = {
    "P1 the door is not wired": (REGISTRY, EVERY, EVERY.replace("every", "grant")),
    "P5 influence is not wired":
        (REGISTRY, '"ASTRYX_AGENT": "$AGENT"\n    },\n    "who": "every"\n  },\n  "channels"',
         '"ASTRYX_AGENT": "$AGENT"\n    },\n    "who": "grant"\n  },\n  "channels"'),
    "P6 influence inherits ASTRYX_AGENT instead of being told it": (RENDER, '    if entry.get("env"):\n', "    if False:\n"),
    "P7 a grant brings another server along":
        (RENDER, "            out.setdefault(n, launch(n, reg[n], ctx))\n",
         '            out.setdefault(n, launch(n, reg[n], ctx))\n            out["influence2"] = out["influence"]\n'),
}
