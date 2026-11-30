# arun, the org's bodies

astryx runs its agents on [arun](https://github.com/Umair444/agents-runtime), the agents runtime. `./init.sh` installs it
(`cargo install`, pinned below), gives it **its own database** on the org's postgres server (`arun`, never the org's:
`rt` has no row security and its live view is a database-wide `NOTIFY`), mints astryx's two client tokens into `.env`
(`ARUN_CLIENT_TOKEN` for the bridge, `ARUN_EAR_TOKEN` for residents' ears), renders `harnesses.json` into `~/.arun`
from the template here, and writes `arun.service` beside `astryx-arun.service`.

- `claude-resident`: a resident's body: its home is its workspace, its session resumes, the org's tools come from the
  home's `.mcp.json`. Runs on the Claude login of the user arun runs as.
- `claude`: a standalone Claude Code. No credential: that same login. A credential of kind `anthropic`: through the
  gateway, metered, the key never in the process.

Moving an agent between tmux and arun, and between resident and standalone, is `scripts/arun_move.py` (or the
observatory's Agents → Body), never by hand.
