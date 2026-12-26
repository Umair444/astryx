#!/usr/bin/env python3
"""A card in a real browser (docs/design/plugins.md §8b): headless Chromium over CDP loads a host page with no CSP of
its own (as the observatory serves none, measured 12-12) that frames a card exactly as chat/card/CardEmbed does
(srcdoc, sandbox=card.SANDBOX, card.framed), and reads what the card could do. Expected, with core's CSP:
  ui/initialize → initialized → the tool result arrives · storage blocked (opaque origin) · network blocked
and the control (the same page, core's CSP removed) reaches the network: so the block is the CSP's.
Needs `chromium` and network. Exit 0 when both rows read as expected."""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from astryx.plugins import card as K  # noqa: E402

PAGE = ("<!doctype html><html><head></head><body><script>const P=m=>parent.postMessage({jsonrpc:'2.0',...m},'*');"
        "P({id:1,method:'ui/initialize',params:{}});addEventListener('message',e=>{const m=e.data;"
        "if(m.id===1)P({method:'ui/notifications/initialized'});if(m.method==='ui/notifications/tool-result'){"
        "P({method:'got:'+m.params.status});try{localStorage.x=1;P({method:'storage-open'})}catch(_){P({method:'storage-blocked'})}"
        "fetch('https://example.com',{mode:'no-cors'}).then(()=>P({method:'net-open'})).catch(()=>P({method:'net-blocked'}))}})"
        "</script></body></html>")


def host(card_html: str) -> str:
    return f"""<!doctype html><html><body><iframe id=f sandbox="{K.SANDBOX}"></iframe><pre id=log></pre><script>
const f=document.getElementById('f'),log=[];addEventListener('message',e=>{{if(e.source!==f.contentWindow)return;
const m=e.data;log.push(m.method);if(m.method==='ui/initialize')f.contentWindow.postMessage({{jsonrpc:'2.0',id:m.id,result:{{}}}},'*');
if(m.method==='ui/notifications/initialized')f.contentWindow.postMessage({{jsonrpc:'2.0',method:'ui/notifications/tool-result',params:{{status:'on the way'}}}},'*');
document.getElementById('log').textContent=log.join(' ')}});f.srcdoc={json.dumps(card_html).replace('</', '<\\/')};</script></body></html>"""


async def read(port: int, url: str) -> str:
    import websockets
    tab = next(t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json")) if t["type"] == "page")
    async with websockets.connect(tab["webSocketDebuggerUrl"], max_size=None) as ws:
        for i, (m, p) in enumerate((("Page.navigate", {"url": url}), ("Runtime.evaluate", {"expression": "document.getElementById('log').textContent"})), 1):
            if i == 2:
                await asyncio.sleep(5)
            await ws.send(json.dumps({"id": i, "method": m, "params": p}))
            while (r := json.loads(await ws.recv())).get("id") != i:
                pass
        return r["result"]["result"].get("value") or ""


def main() -> int:
    d = Path(tempfile.mkdtemp(prefix="cardproof-"))
    (d / "card.html").write_text(host(K.framed(PAGE)))
    (d / "control.html").write_text(host(PAGE))
    web = subprocess.Popen([sys.executable, "-m", "http.server", "8771", "--bind", "127.0.0.1"], cwd=d,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # shared-on-purpose: a hand tool at fixed ports; no gate runs it, test_reachability only names it
    chrome = subprocess.Popen(["chromium", "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=9341",
                               f"--user-data-dir={d / 'prof'}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(3)
        card = asyncio.run(read(9341, "http://127.0.0.1:8771/card.html"))
        ctrl = asyncio.run(read(9341, "http://127.0.0.1:8771/control.html"))
    finally:
        chrome.terminate()
        web.terminate()
    print(f"card   : {card}\ncontrol: {ctrl}")
    ok = ("ui/notifications/initialized" in card and "got:on the way" in card and "storage-blocked" in card
          and "net-blocked" in card and "net-open" in ctrl)
    print("PASS: the card runs, holds no storage, and core's CSP is what blocks its network" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
