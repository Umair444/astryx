"""astryx · plugins · card: how a plugin's card page is framed for a viewer (docs/design/plugins.md §8b). Pure.

The page is drawn in an iframe from `srcdoc` with SANDBOX and nothing more: scripts run, but with no allow-same-origin
the frame's origin is OPAQUE, so it holds no cookie, no storage, no session and no parent DOM. That is the isolation the
MCP Apps spec's double-frame sandbox proxy exists to give a web host (the host and the page on different origins), met
by the browser's opaque origin instead of a second domain; keep it so, in neither direction: adding allow-same-origin
would hand the page the observatory's origin, and a proxy domain buys nothing an opaque origin doesn't already have.
Its only way out is postMessage, answered by core (the MCP Apps protocol, observatory CardEmbed).

CSP is injected as the FIRST child of <head>, before any byte of the plugin's, so nothing the page says comes first:
no network at all by default (connect-src 'none'), no frames, no plugins, its own inline script and style only."""
from __future__ import annotations

import re

SANDBOX = "allow-scripts"                    # never allow-same-origin (see above)
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:; "
       "font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
META = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'


def framed(html: str) -> str:
    """The page with core's CSP as the first child of its <head> (a <head> is made when it has none)."""
    m = re.search(r"<head\b[^>]*>", html, re.I)
    if m:
        return html[:m.end()] + META + html[m.end():]
    m = re.search(r"<html\b[^>]*>", html, re.I)
    at = m.end() if m else 0
    return html[:at] + f"<head>{META}</head>" + html[at:]
