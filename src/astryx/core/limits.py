"""astryx · limits: what each member and agent may spend (docs/design/plugins.md §11). Pure; the rows and the usage are
read by the caller.

    org ⊇ agents ⊇ branch:<dir> ⊇ agent:<name>        org ⊇ members ⊇ member:<name>        org ⊇ key:<credential>

The org is a DAG, not a tree: an agent sits under its branch chain AND under the key it runs on, so the owner's per-key
daily cap is one node of this walk (key:<credential>), never a second limiter beside it.

  tree_of(agents, members, rows, keys)  -> {entity: {"parents": [...], "calls": int | None, "tokens": int | None}}
  ancestors(entity, tree)               -> entity and everything above it, each once (a loop ends)
  rollup(tree, leaf_usage)              -> the usage of every node: each leaf's usage added to each of its ancestors ONCE
  over(entity, usage, tree, dim)        -> why `entity` may not spend `dim` now ("" = room everywhere above it)

A limit is per day ("calls" from the gateway's ledger, "tokens" from the runtime's turns). Unset is no limit at that
node; the nodes above still bind. A limited node whose usage can't be read refuses: nothing runs unmetered."""
from __future__ import annotations

DIMS = ("calls", "tokens")


def tree_of(agents: dict[str, str], members: list[str], rows: list[dict], keys: dict[str, str] | None = None) -> dict:
    """agents: {name: its folder under agents/ ("" at the top, "kitchen/hot" nested)}; members: their names; rows: the
    `limits` rows ({entity, calls_day, tokens_day}); keys: {agent: the credential it runs on}."""
    tree = {"org": {"parents": []}, "agents": {"parents": ["org"]}, "members": {"parents": ["org"]}}
    for name, folder in agents.items():
        parent, path = "agents", ""
        for part in [p for p in (folder or "").split("/") if p]:
            path = f"{path}/{part}" if path else part
            tree.setdefault(f"branch:{path}", {"parents": [parent]})
            parent = f"branch:{path}"
        tree[f"agent:{name}"] = {"parents": [parent]}
        if (keys or {}).get(name):
            tree.setdefault(f"key:{keys[name]}", {"parents": ["org"]})
            tree[f"agent:{name}"]["parents"].append(f"key:{keys[name]}")
    for m in members:
        tree[f"member:{m}"] = {"parents": ["members"]}
    roots = {"agent": "agents", "branch": "agents", "member": "members", "key": "org"}
    for r in rows:                                 # a limit always binds: an entity the tree doesn't know (a charter
        kind = r["entity"].split(":", 1)[0]        # that didn't resolve) hangs under its kind's root, never dropped
        node = tree.setdefault(r["entity"], {"parents": [roots[kind]] if kind in roots else []})
        node["calls"], node["tokens"] = r.get("calls_day"), r.get("tokens_day")
    return tree


def ancestors(entity: str, tree: dict) -> list[str]:
    out, todo = [], [entity]
    while todo:
        e = todo.pop(0)
        if e is None or e in out:
            continue
        out.append(e)
        node = tree.get(e) or {}
        todo += node.get("parents") or ([node["parent"]] if node.get("parent") else [])
    return out


def rollup(tree: dict, leaf_usage: dict[str, dict]) -> dict[str, dict]:
    """{entity: {dim: n}} for every node: a leaf's usage counts once at each of its ancestors, so an agent on a key
    under a branch is counted once in the org, not twice. Every node of the tree has a reading (0 when nothing ran)."""
    out = {e: dict.fromkeys(DIMS, 0) for e in tree}
    for leaf, use in leaf_usage.items():
        for a in ancestors(leaf, tree):
            row = out.setdefault(a, dict.fromkeys(DIMS, 0))
            for d in DIMS:
                row[d] += int((use or {}).get(d) or 0)
    return out


def over(entity: str, usage: dict, tree: dict, dim: str = "calls") -> str:
    """The first of `entity` and its ancestors with no `dim` left today, in words; "" = room everywhere."""
    for a in ancestors(entity, tree):
        limit = (tree.get(a) or {}).get(dim)
        if limit is None:
            continue
        used = (usage.get(a) or {}).get(dim)
        if used is None:
            return f"{a}'s {dim} today can't be read, so it waits"
        if used >= limit:
            return f"{a} has used its {dim} for today ({used:,} of {limit:,})"
    return ""
