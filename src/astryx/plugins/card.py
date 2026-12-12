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


# ------------------------------------------------------------------------------------------------ a person's link
TOKEN_TTL = 6 * 3600                         # a link a channel carries lives this long


def token(key: bytes, card_id: int, viewer: str, exp: int) -> str:
    """A link's token: ONE card, ONE viewer (person:<to_agent>), an expiry, signed with the org's release key under its
    own domain ("card"). It never carries the card's key, so a link previewed or forwarded opens that card for that
    viewer until it expires, and nothing else."""
    import base64
    import hashlib
    import hmac
    import json
    body = base64.urlsafe_b64encode(json.dumps({"c": card_id, "v": viewer, "e": exp}, separators=(",", ":")).encode()).decode().rstrip("=")
    return body + "." + hmac.new(key, f"card\x1f{body}".encode(), hashlib.sha256).hexdigest()


def verify(key: bytes, tok: str, now: float) -> dict | None:
    """{"card": id, "viewer": entity} for a good, unexpired token; None otherwise. Pure."""
    import base64
    import hashlib
    import hmac
    import json
    body, _, mac = (tok or "").partition(".")
    want = hmac.new(key, f"card\x1f{body}".encode(), hashlib.sha256).hexdigest()
    if not body or not hmac.compare_digest(mac, want):
        return None
    try:
        d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("c"), int) or not str(d.get("v", "")).startswith("person:") \
            or not isinstance(d.get("e"), int) or d["e"] <= now:
        return None
    return {"card": d["c"], "viewer": d["v"]}


def summary(plugin: str, tool: str, result) -> str:
    """A card's text for a channel that can't draw it: the plugin's own words, marked as its, bounded."""
    import json
    res = result if isinstance(result, dict) else {}
    sc = res.get("structuredContent")
    text = json.dumps(sc, ensure_ascii=False) if sc is not None else \
        "".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))
    text = " ".join(text.split())
    return f"[{plugin} · {tool}] {text[:300]}{'…' if len(text) > 300 else ''}"


INTERSTITIAL = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>A card</title><style>body{font:15px system-ui;margin:0;padding:24px;max-width:560px}
button{font:inherit;padding:10px 16px;border-radius:10px;border:1px solid #888;background:none;cursor:pointer}
iframe{width:100%;border:1px solid #ccc;border-radius:12px;margin-top:16px}</style></head><body>
<p>Someone sent you a card. It opens here, in your browser.</p><button id=go>Open the card</button><div id=out></div>
<div id=core></div>
<script>
const tok = location.pathname.split('/').pop(), out = document.getElementById('out')
const base = location.pathname.replace(/\/card\/[^/]+$/, '')     // behind a cog's front: /o/<org>
/* core's own buttons, OUTSIDE the card: what is approved is core's text of the actual call (decide.render), never
   the card's; the payer decides their own order here, and the same call then runs once */
function ask(lines, aid, params) {
  const box = document.getElementById('core'); box.replaceChildren()
  const h = document.createElement('p'); h.textContent = 'Approve this?'; box.append(h)
  for (const [k, v] of lines) { const p = document.createElement('p'); p.textContent = k + ': ' + v; box.append(p) }
  const decide = async (approve) => {
    const r = await fetch(base + '/api/cards/decide', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({token: tok, approval: aid, approve})})
    if (!r.ok) { box.textContent = 'It can no longer be decided here.'; return }
    if (!approve) { box.textContent = 'Declined.'; return }
    const x = await fetch(base + '/api/cards/call', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({token: tok, name: params && params.name, arguments: (params && params.arguments) || {}})})
    const j = await x.json().catch(() => ({}))
    box.textContent = x.ok ? 'Done.' : ('It did not run: ' + (j.error || 'refused'))
    if (x.ok && window.cardFrame) window.cardFrame.contentWindow.postMessage({jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: j.result}, '*')
  }
  for (const [label, yes] of [['Approve', true], ['Decline', false]]) {
    const b = document.createElement('button'); b.textContent = label; b.onclick = () => decide(yes); box.append(b)
  }
}
document.getElementById('go').onclick = async () => {
  const r = await fetch(base + '/api/cards/open', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({token: tok})})
  if (!r.ok) { out.textContent = 'This card is no longer available.'; return }
  const c = await r.json(), f = document.createElement('iframe')
  window.cardFrame = f
  f.setAttribute('sandbox', 'allow-scripts'); f.style.height = '320px'; f.srcdoc = c.html
  document.getElementById('go').remove(); out.replaceChildren(f)
  const send = (m) => f.contentWindow.postMessage({jsonrpc: '2.0', ...m}, '*')
  addEventListener('message', async (ev) => {
    if (ev.source !== f.contentWindow) return
    const m = ev.data
    if (!m || m.jsonrpc !== '2.0') return
    if (m.method === 'ui/initialize') send({id: m.id, result: {protocolVersion: '2026-01-26', hostInfo: {name: 'astryx', version: '1'}, hostCapabilities: {}}})
    else if (m.method === 'ui/notifications/initialized') { send({method: 'ui/notifications/tool-input', params: {arguments: c.args}}); send({method: 'ui/notifications/tool-result', params: c.result}) }
    else if (m.method === 'ui/notifications/size-changed') { const h = Number(m.params && m.params.height); if (h > 0) f.style.height = Math.min(900, Math.max(80, h)) + 'px' }
    else if (m.method === 'tools/call' && m.id !== undefined) {
      const x = await fetch(base + '/api/cards/call', {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({token: tok, name: m.params && m.params.name, arguments: (m.params && m.params.arguments) || {}})})
      const j = await x.json().catch(() => ({}))
      send(x.ok ? {id: m.id, result: j.result} : {id: m.id, error: {code: -32000, message: j.error || 'refused'}})
      if (x.ok && j.approval) ask(j.card || [], j.approval, m.params)
    } else if (m.id !== undefined) send({id: m.id, error: {code: -32000, message: 'a card shows and calls its own tools; nothing more here'}})
  })
}
</script></body></html>"""


def reaches_tier(made_by: str) -> bool:
    """Did the agent that drew a card reach the human-personal tier? Then the card never reaches a person (like any
    release of the tier). An agent whose label can't be read counts as reaching it (fails closed)."""
    from astryx.security import release
    agent = made_by.split(":", 1)[1] if made_by.startswith("agent:") else ""
    try:
        return not agent or bool(release.label_of(agent))
    except Exception:  # noqa: BLE001
        return True
