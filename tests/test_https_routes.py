#!/usr/bin/env python3
"""scripts/https.sh's Caddyfile splits one https origin between the gateway (:8845) and the observatory (:8090) by
path. If the gateway grows a route the pattern misses, federation over https breaks while localhost still works. So:

  H1 every route bridges/gateway.py serves (its /o/{name}/ forms filled with a sample org) matches the gateway pattern
  H2 the observatory's own paths (its pages, API, an org room under /o/<org>/) don't
Exit 0 · 1.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


sh = (REPO / "scripts" / "https.sh").read_text()
m = re.search(r"@gateway path_regexp (\S+)", sh)
check("https.sh names a gateway path_regexp", bool(m))
pat = re.compile(m.group(1)) if m else re.compile("$^")
src = (REPO / "bridges" / "gateway.py").read_text()
routes = sorted(set(re.findall(r'@app\.(?:get|post|put|delete|api_route)\(\s*"(/[^"]*)"', src)))
check("the gateway declares routes to check", len(routes) >= 4, str(routes))
missed = [r for r in routes if not pat.search(r.replace("{name}", "acme-org"))]
check("H1 every gateway route reaches the gateway through https", not missed, str(missed))
obs = ["/", "/api/overview", "/api/stream", "/assets/index.js", "/chat", "/o/acme-org/", "/o/acme-org/api/overview",
       "/canvas/", "/auth/login", "/o/acme-org/astryxian", "/settings/", "/search"]
wrong = [p for p in obs if pat.search(p)]
check("H2 the observatory's paths stay the observatory's", not wrong, str(wrong))
print(f"\n{'FAILED (' + str(len(fails)) + ')' if fails else 'https routes agree with the gateway'}")
sys.exit(1 if fails else 0)
