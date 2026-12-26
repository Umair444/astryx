"""Has the code AROUND a listed site changed since it was listed? (abstractor-1 80625 (b))

A site's key is its file, its function's name and its SQL. Edit the function's parameters, its branches or what it does with
the rows, and the key stays the same: the site would keep its place in the list of never-exercised debt through any rewrite.
So a row also carries `fn`, the digest of its function's own lines. Different lines: the row no longer excuses the site.

The lines as written, less blank ones and whole-line comments, dedented: text, not an AST dump, whose form moves with the
Python version and would release every row at an upgrade. A docstring or a trailing comment counts as a change; that errs
towards asking. A site in a lambda or a comprehension is its enclosing function's; `<module>` is the file outside every def
and class.

GRADE: the site's own function's text is unchanged. Not "unchanged code": a function that calls it, and a module-level name it
reads (a constant that shapes the query, a helper), can change with the row still excused."""
from __future__ import annotations

import ast
import hashlib
import textwrap
from functools import lru_cache

from astryx.security.sqlguard.inventory import REPO

DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


@lru_cache(maxsize=None)
def _spans(path: str) -> tuple[list[str], dict]:
    """(the file's lines, {qualname: [(first, last)]}) with the qualnames as inventory.py and co_qualname build them."""
    src = (REPO / path).read_text(errors="replace")
    out: dict[str, list] = {}

    def visit(node, prefix):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (*DEFS, ast.ClassDef)):
                q = prefix + n.name
                first = min([n.lineno, *(d.lineno for d in n.decorator_list)])
                out.setdefault(q, []).append((first, n.end_lineno))
                visit(n, q + (".<locals>." if isinstance(n, DEFS) else "."))
            else:
                visit(n, prefix)
    tree = ast.parse(src)
    visit(tree, "")
    return src.splitlines(), out


def fingerprint(site_key: str) -> str | None:
    """The digest of the lines of the function that owns this site, or None when it can't be found."""
    path, _, qual = site_key.partition("\x1f")[0].partition("::")
    try:
        lines, spans = _spans(path)
    except (OSError, SyntaxError, ValueError):
        return None
    while qual not in spans and ".<locals>.<" in qual:           # …<locals>.<lambda>, …<locals>.<genexpr>
        qual = qual.rsplit(".<locals>.<", 1)[0]
    if qual in spans:
        keep = [lines[i - 1] for a, b in spans[qual] for i in range(a, b + 1)]
    elif qual.startswith("<"):
        inside = {i for s in spans.values() for a, b in s for i in range(a, b + 1)}
        keep = [ln for i, ln in enumerate(lines, 1) if i not in inside]
    else:
        return None
    text = textwrap.dedent("\n".join(ln.rstrip() for ln in keep if ln.strip() and not ln.lstrip().startswith("#")))
    return "sha256f:" + hashlib.sha256(text.encode()).hexdigest()
