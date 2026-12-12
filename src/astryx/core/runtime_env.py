#!/usr/bin/env python3
"""ASTRYX nucleus·runtime_env — per-agent provider/auth override for spawn.

WHY THIS EXISTS. Every resident is its own `claude` process; different agents may run on
different providers (Anthropic direct, a Huawei/GLM endpoint, an OpenAI-compatible gateway)
with different keys and model maps. The clean seam is NOT to edit the one shared user-level
settings.json (that forces every agent onto one provider) and NOT to export process env
before launch — Claude Code's settings.json `env` block OVERRIDES process env, and our
per-home settings.json already carries an env block, so a shell export would be silently
ignored. The only correct seam is the per-home settings.json `env` block itself, which
spawn.sh already regenerates each spawn. This helper emits the extra env keys to splice in.

CONFIG lives in `runtime.json` at the repo root (GITIGNORED — the observatory writes it):
  {
    "seed": {
      "base_url": "https://api-.../anthropic",     # -> ANTHROPIC_BASE_URL
      "token_env": "PROVIDER_HUAWEI_TOKEN",         # name of the .env key holding the secret
      "models": {"opus": "glm-5.2",                 # -> ANTHROPIC_DEFAULT_OPUS_MODEL
                 "sonnet": "qwen3-32b",             # -> ANTHROPIC_DEFAULT_SONNET_MODEL
                 "haiku": "deepseek-v3.1-terminus"},# -> ANTHROPIC_DEFAULT_HAIKU_MODEL
      "effort": "high"                              # -> CLAUDE_CODE_EFFORT_LEVEL
    }
  }
No file, or no entry for the agent -> emits only the org's login, if its .env holds one (below), else NOTHING ->
the agent falls through to the ambient default (the user-level login/settings): "default = settings.json".

SECRETS NEVER LEAVE .env. The token itself is looked up from .env by the `token_env` name and
written only into the per-home settings.json (homes/ is gitignored). runtime.json holds the
NAME of the key, never the value. This file never prints the token to stdout logs.

FAIL-SAFE. If base_url is set but its token can't be resolved from .env (missing key / empty),
we emit NOTHING and warn on stderr — a half-configured agent (custom endpoint, no auth) is
worse than one that falls back to the working default. Configure fully or not at all.

THE ORG'S LOGIN (plan-10224 ORGAUTH, owner 10-21: "each org will work on its own claude login"). Beneath the
per-agent entry sits an ORG-level credential: the org's HOME .env (paths.estate: the HOME in a cog, never the
checkout's; read by config.read_env, never the process env) names which CLI the org runs (`ASTRYX_ORG_CLI=`,
default claude) and CLIS lists the .env keys that CLI reads, by billing class: a subscription login (the OAuth
token) is automatic; a metered API key only when the .env opts in, `ASTRYX_ORG_LOGIN=<that key>`. An agent whose entry
sets no base_url of its own gets the org's key spliced into ITS settings.json env; an entry with a base_url wins
and gets none. No key: nothing is added (the ambient login, as before). A CLI with no launcher here yet refuses
(exit 3, spawn.sh stops) rather than running claude under another CLI's name. ASTRYX_CLI (process env) is a
different seam, kept apart by name: spawn.sh's binary (a wrapper, a test stub).

Output: a JSON fragment beginning with a comma, ready to splice into an existing object:
  , "ANTHROPIC_BASE_URL": "...", "ANTHROPIC_AUTH_TOKEN": "...", ...
(empty string when there is nothing to inject). Mirrors spawn.sh's $TENV pattern.
"""
from __future__ import annotations
if not __package__:  # run by path: the checkout root goes first on sys.path so `astryx` resolves (goal 10224 S4)
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.realpath(__file__))))))
from astryx.paths import repo_root  # noqa: E402
from astryx import config, paths  # noqa: E402

import json
import sys

REPO = repo_root(__file__)


# The credential keys each CLI reads, by BILLING class. A subscription login is automatic (first present wins); a
# metered key bills per token, so it is used ONLY when the org's .env opts in by naming it (ASTRYX_ORG_LOGIN=<key>):
# local.md makes external spend above zero an owner-signed act, and a key present for another reason must never move
# agents onto metered billing silently (a2 #61902 A-1, seed #61907). Both are DERIVED from the CLI adapter table
# (src/astryx/data/cli_adapters.json, plan-11859 U5): a new CLI is a row there, and until its row is a launcher,
# LAUNCHERS refuses it (gemini, codex: their keys are declared, their launchers aren't built).
from astryx.core import cli_adapters as _adapters  # noqa: E402
_ROWS = _adapters.load()
CLIS = _adapters.credentials(_ROWS)
LAUNCHERS = _adapters.launchers(_ROWS)
OPT_IN = "ASTRYX_ORG_LOGIN"
BILLING_WORDS = {"subscription": "subscription (org token)", "metered": "metered API billing (opted in)",
                 "ambient": "ambient login"}


class UnsupportedCLI(RuntimeError):
    pass


def org_login(env: dict | None = None) -> dict:
    """The org's login, NAMES only: {"cli": <ASTRYX_ORG_CLI or claude>, "key": <the .env key spliced, or None>,
    "billing": "subscription" | "metered" | "ambient", "supported": <spawn.sh can launch it>, "note": <why a key that
    is set was NOT used, or None>}. A metered key is used only when OPT_IN names it; else a subscription key; else the
    ambient login. Never a value."""
    env = config.read_env(paths.estate(__file__) / ".env") if env is None else env
    cli = env.get("ASTRYX_ORG_CLI") or "claude"
    row = CLIS.get(cli, {})
    metered, subscription = row.get("metered", ()), row.get("subscription", ())
    opt = env.get(OPT_IN) or ""
    notes = []
    if opt and opt in metered and env.get(opt):
        key, billing = opt, "metered"
    else:
        if opt:
            notes.append(f"{OPT_IN}={opt} names " + ("no key that is set" if opt in metered else
                                                      f"no metered key {cli} reads") + ": not opted in")
        key = next((k for k in subscription if env.get(k)), None)
        billing = "subscription" if key else "ambient"
        notes += [f"{k} is set but not opted in ({OPT_IN}={k}): ignored, so no metered billing" for k in metered
                  if env.get(k)]
    return {"cli": cli, "key": key, "billing": billing, "supported": cli in LAUNCHERS,
            "note": "; ".join(notes) or None}


# THE SPAWN BUDGET GATE (cog-rebuild Phase 3). An org that is not the cog's primary (a sign-up's org, any second org)
# spawns NO resident until it has a token budget: its .env's ASTRYX_ORG_BUDGET_TOKENS, else the budget a cog admin
# approved for it (the cog store's org_requests row, cogauth.py / front.py). And it never runs on the host owner's
# Claude login: with no login of its own (an org key above, or a key its connection names) the ambient
# login would be the owner's, spent silently, so that refuses too. The primary, and a host of one org, pass as before.
BUDGET = "ASTRYX_ORG_BUDGET_TOKENS"


class NoBudget(RuntimeError):
    pass


def _positive(v) -> int | None:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def approved_budget(org: str, reg_env=None) -> int | None:
    """The budget a cog admin approved for `org` (its newest approved request), or None: no cog block, no store, no
    such row, or the store didn't answer (fail closed: no budget)."""
    from astryx import orgs
    c = orgs.cog(reg_env)
    if c is None:
        return None
    try:
        import psycopg
        with psycopg.connect(config.dsn(c["home"] / ".env", env_first=False), connect_timeout=5) as conn:
            row = conn.execute("SELECT allowance_tokens FROM org_requests WHERE key = %s AND state = 'approved' "
                               "ORDER BY decided_at DESC LIMIT 1", (org,)).fetchone()
    except Exception as e:  # noqa: BLE001 — named by type only (a DSN can ride in a message)
        print(f"runtime_env: the cog store gave no approved budget for {org} ({type(e).__name__})", file=sys.stderr)
        return None
    return _positive(row[0]) if row else None


def key_cap(agent: str) -> str | None:
    """Why `agent` may NOT start today, or None. An agent on a metered key (an API key, astryx.core.vault) starts only
    while that key has spent less than its daily cap (energy.spent: turns.run_on since the org's midnight): money leaves
    the org per token, and the cap is the owner's signature on how much (local.md Economy; medic 12364 R4). A spend
    that can't be read refuses too: unknown spend is never under the cap."""
    from astryx.core import vault
    name = connection(agent).get("credential")
    e = vault.load(paths.estate(__file__)).get(name) if name else None
    if not e or e["kind"] != "key":
        return None
    from astryx.core import limits as L      # the key is a node of the one limits walk (docs/design/plugins.md §11)
    tree = L.tree_of({agent: ""}, [], [{"entity": f"key:{name}", "tokens_day": e.get("cap_tokens_day") or 0}],
                     keys={agent: name})
    try:
        import psycopg
        from astryx.econ import energy
        with psycopg.connect(config.dsn(paths.estate(__file__) / ".env"), connect_timeout=5) as c:
            usage = {f"key:{name}": {"tokens": int(energy.spent(c, name))}}
    except Exception as x:  # noqa: BLE001 — named by type only (a DSN can ride in a message)
        return f"{name}'s spend today can't be read ({type(x).__name__}), so it isn't started on that key"
    why = L.over(f"agent:{agent}", usage, tree, "tokens")
    return f"{why}: its daily cap; it starts again after midnight" if why else None


def budget_gate(agent: str, env: dict | None = None, reg_env=None) -> str:
    """Why THIS org may spawn `agent` (one line), or NoBudget naming why not. See the block above. A key at its daily
    cap refuses on every host (key_cap); the token budget below is a cog's."""
    from astryx import orgs
    if (capped := key_cap(agent)):
        raise NoBudget(capped)
    if not orgs.multi(reg_env):
        return "one org on this host: no budget gate"
    home = paths.estate(__file__)
    org = orgs.org_of(home, reg_env)
    if org is None:
        raise NoBudget(f"{home} is no registered org of this cog: no budget to spend")
    if orgs.load(reg_env)[org]["primary"]:
        return f"{org} is the cog's primary: no budget gate"
    env = config.read_env(home / ".env") if env is None else env
    budget, source = _positive(env.get(BUDGET)), f"its .env {BUDGET}"
    if budget is None:
        budget, source = approved_budget(org, reg_env), "its approved request"
    if budget is None:
        raise NoBudget(f"org {org} has no token budget ({BUDGET} in its .env, or a cog admin's approval): its "
                       "residents are not spawned")
    from astryx.core import vault
    entry = connection(agent)             # its own, or everyone else's: a key it runs on is a login of the org's own
    own_provider = bool(entry.get("base_url") and entry.get("token_env") and env.get(entry["token_env"])) \
        or bool(entry.get("credential") and env.get(vault.PREFIX + vault.slug(entry["credential"])))
    if not (org_login(env)["key"] or own_provider):
        raise NoBudget(f"org {org} has a budget but no Claude login of its own (CLAUDE_CODE_OAUTH_TOKEN, an opted-in "
                       "key, or a key it is connected to): it would run on this host's ambient login, the owner's")
    return f"{org}: budget {budget} tokens ({source})"


def fragment(agent: str) -> str:
    env = config.read_env(paths.estate(__file__) / ".env")
    login = org_login(env)
    if not login["supported"]:
        raise UnsupportedCLI(f"cli {login['cli']} not yet supported (this org's .env ASTRYX_ORG_CLI): spawn.sh launches "
                             f"only {', '.join(sorted(LAUNCHERS))}")
    cfg_path = paths.estate(__file__) / "runtime.json"
    if not cfg_path.exists():
        return _pairs(agent, {}, env)
    try:
        cfg = json.loads(cfg_path.read_text())
    except (ValueError, OSError) as e:  # malformed store must never break a spawn
        print(f"runtime_env: cannot read runtime.json ({e}) — falling back to default", file=sys.stderr)
        return _pairs(agent, {}, env)
    from astryx.core import vault
    return _pairs(agent, vault.connection(cfg, agent), env)


def connection(agent: str) -> dict:
    """`agent`'s connection (runtime.json through vault.connection): {harness, credential, model, effort}, or {}."""
    from astryx.core import vault
    try:
        return vault.connection(json.loads((paths.estate(__file__) / "runtime.json").read_text()), agent)
    except (OSError, ValueError):
        return {}


def _pairs(agent: str, entry: dict, env: dict) -> str:
    pairs: list[tuple[str, str]] = []
    # A NAMED CREDENTIAL (astryx.core.vault): the agent runs on that login or key instead of the org's. Its value missing
    # from .env falls back to the org's default, loudly, never to a half-configured endpoint
    cred = entry.get("credential")
    if cred:
        # A KEY (astryx.core.vault, Harness and Keys): the catalog plugs it into the connection's harness. Its value
        # missing from .env falls back to the org's default, loudly, never to a half-configured endpoint
        from astryx.core import catalog, vault
        ent = vault.load(paths.estate(__file__)).get(cred)
        if ent and entry.get("models"):                     # the agent's own tier choice wins over the key's
            ent = {**ent, "models": {**(ent.get("models") or {}), **entry["models"]}}
        harness = _ROWS.get(entry.get("harness") or "claude", {})
        got = vault.pairs(cred, ent, env, harness, str(entry.get("effort") or "")) if ent else None
        if got is None:
            print(f"runtime_env: agent '{agent}': key '{cred}' is not in the vault or has no value in .env — "
                  "falling back to the org's login", file=sys.stderr)
            entry = {k: v for k, v in entry.items() if k != "credential"}
        else:   # ASTRYX_RUN_ON: the key this session runs on, so its turns are counted against it (turns.run_on)
            return "".join(f", {json.dumps(k)}: {json.dumps(v)}" for k, v in [*got, ("ASTRYX_RUN_ON", cred)])
    base_url = entry.get("base_url")
    if not base_url:
        login = org_login(env)                   # beneath the entry: the org's own credential, by NAME from its .env
        if login["note"]:
            print(f"runtime_env: agent '{agent}': {login['note']}", file=sys.stderr)
        if login["key"]:
            pairs.append((login["key"], env[login["key"]]))
    if base_url:
        # A custom endpoint REQUIRES a resolvable token — otherwise fall back entirely.
        token_env = entry.get("token_env")
        token = env.get(token_env, "") if token_env else ""
        if not token:
            print(
                f"runtime_env: agent '{agent}' sets base_url but token_env "
                f"'{token_env}' is missing/empty in .env — falling back to default (no override)",
                file=sys.stderr,
            )
            return ""
        pairs.append(("ANTHROPIC_BASE_URL", base_url))
        pairs.append(("ANTHROPIC_AUTH_TOKEN", token))

    models = entry.get("models") or {}
    for tier, key in (("opus", "ANTHROPIC_DEFAULT_OPUS_MODEL"),
                      ("sonnet", "ANTHROPIC_DEFAULT_SONNET_MODEL"),
                      ("haiku", "ANTHROPIC_DEFAULT_HAIKU_MODEL")):
        if models.get(tier):
            pairs.append((key, str(models[tier])))

    if entry.get("effort"):
        pairs.append(("CLAUDE_CODE_EFFORT_LEVEL", str(entry["effort"])))

    if not pairs:
        return ""
    # json.dumps escapes each value/key safely; lead with a comma to splice into an open object.
    return "".join(f", {json.dumps(k)}: {json.dumps(v)}" for k, v in pairs)


if __name__ == "__main__":
    agent = sys.argv[1] if len(sys.argv) > 1 else ""
    if not agent:
        print("usage: runtime_env.py <agent>", file=sys.stderr)
        sys.exit(2)
    if agent == "--gate":                        # spawn.sh: may THIS org spawn the agent? exit 0 yes · 4 no budget
        try:
            print(budget_gate(sys.argv[2] if len(sys.argv) > 2 else ""))
        except NoBudget as e:
            print(f"runtime_env: {e}", file=sys.stderr)
            sys.exit(4)
        sys.exit(0)
    if agent == "--org":                         # the org's login, NAMES only (observatory, an operator)
        print(json.dumps(org_login()))
        sys.exit(0)
    if agent == "--launch":                      # spawn.sh: the line it types, for THIS org's CLI (U5); 3 no launcher
        import argparse
        ap = argparse.ArgumentParser(prog="runtime_env.py --launch")
        for a in ("--cli", "--model", "--perm", "--mcp"):
            ap.add_argument(a, required=True)
        ap.add_argument("--resume")
        ap.add_argument("--agent", default="")
        a = ap.parse_args(sys.argv[2:])
        conn = connection(a.agent) if a.agent else {}
        cli = conn.get("harness") or org_login()["cli"]     # the agent's own harness and model win over the org's
        try:
            print(_adapters.line(_adapters.launch(cli, binary=a.cli, model=conn.get("model") or a.model, perm=a.perm,
                                                  mcp=a.mcp,
                                                  resume=a.resume, rows=_ROWS)))
        except _adapters.AdapterError as e:
            print(f"runtime_env: {e}", file=sys.stderr)
            sys.exit(3)
        sys.exit(0)
    if agent == "--org-words":                   # init.sh doctor: the billing in words; exit 0 · 1 metered · 3 no launcher
        d = org_login()
        print(f"{d['cli']} agents run on: {BILLING_WORDS[d['billing']]}" + (f" via {d['key']}" if d["key"] else ""))
        if d["note"]:
            print(f"note: {d['note']}")
        sys.exit(3 if not d["supported"] else 1 if d["billing"] == "metered" else 0)
    try:
        sys.stdout.write(fragment(agent))
    except UnsupportedCLI as e:
        print(f"runtime_env: {e}", file=sys.stderr)
        sys.exit(3)
