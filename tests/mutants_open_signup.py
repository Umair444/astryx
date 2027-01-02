"""Authored mutants for open sign-up (goal 12849): the server owner's alone, and it decides nothing about the companies that
exist. Tree form.

    venv/bin/python devtools/mutation_probe.py tests/mutants_open_signup.py
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONF, LIFE, FRONT = "src/astryx/cogsettings.py", "src/astryx/cog_life.py", "observatory/front.py"
ORACLE = REPO / "tests" / "test_cogsettings.py"
LIFE_ORACLE, WAYS_ORACLE = REPO / "tests" / "test_cog_life.py", REPO / "tests" / "test_signin_ways.py"
TIMEOUT = 400

MUTANTS = {
    "O1 a row the app once wrote still opens it":
        (CONF, "rows.pop(k, None) is not None", "rows.get(k) is not None"),
    "O2 the app may write it":
        (CONF, "            if k in HOST:\n                errors", "            if False:\n                errors"),
    "O3 the ignored row goes unsaid":
        (CONF, "ignored=k in self.ignored", "ignored=False"),
    "O4 a tick watches companies only while new ones are let in":
        (LIFE, "        if not await self.db(every):\n", '        if not self.st.get("ASTRYX_PLAYGROUND"):\n', LIFE_ORACLE),
    "O5 a tick calls the root tool for nobody":
        (LIFE, "        if not await self.db(every):\n", "        if False:\n", LIFE_ORACLE),
    "O6 its owner loses a company when the mode goes off":
        (FRONT, "if row is None and not a.playground():", "if not a.playground():", WAYS_ORACLE),
    "O7 anyone gets one with the mode off":
        (FRONT, "if row is None and not a.playground():", "if False:", WAYS_ORACLE),
    "O8 a failed one is made anew with the mode off":
        (FRONT, "    if not a.playground():          # a failed one", "    if False:          # a failed one", WAYS_ORACLE),
}
