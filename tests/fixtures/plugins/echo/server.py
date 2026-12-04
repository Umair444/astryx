#!/usr/bin/env python3
"""Echo: the fake channel plugin (tests only). Standard library only.

Listens on ECHO_PORT (127.0.0.1) or ASTRYX_PLUGIN_SOCKET (a unix socket). Every contract call is checked for the
install's token (ASTRYX_PLUGIN_TOKEN) and appended to $ASTRYX_PLUGIN_DATA/calls.jsonl. /test/inbound forwards its body
to core's inbound URL (handed over by /v1/configure) with the token, and answers with core's reply."""
import json
import os
import socketserver
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

TOKEN = os.environ.get("ASTRYX_PLUGIN_TOKEN", "")
DATA = os.environ.get("ASTRYX_PLUGIN_DATA", ".")
STATE = {"settings": None, "inbound": os.environ.get("ASTRYX_INBOUND", ""), "n": 100}
LOCK = threading.Lock()


def record(path, body):
    with LOCK, open(os.path.join(DATA, "calls.jsonl"), "a") as f:
        f.write(json.dumps({"path": path, "body": body}) + "\n")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def authed(self):
        if self.headers.get("authorization", "") != f"Bearer {TOKEN}":
            self.reply(401, {"ok": False, "error": "token"})
            return False
        return True

    def body(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {"_raw": raw.decode(errors="replace")}

    def do_GET(self):
        if not self.authed():
            return
        if self.path == "/v1/health":
            return self.reply(200, {"ok": True})
        if self.path == "/v1/setup":
            s = STATE["settings"]
            if not s or not s.get("greeting"):
                return self.reply(200, {"state": "needs_config"})
            return self.reply(200, {"state": "ready", "detail": s["greeting"]})
        if self.path.startswith("/v1/hook"):
            record("/v1/hook", {"method": "GET", "query": self.path.partition("?")[2]})
            return self.reply(200, {"ok": True, "challenge": self.path.partition("challenge=")[2]})
        self.reply(404, {"ok": False, "error": "no such call"})

    def do_POST(self):
        if self.path == "/test/inbound":           # the test's hand: no token (it is the "platform")
            ev = self.body()
            req = urllib.request.Request(STATE["inbound"], data=json.dumps(ev).encode(), method="POST",
                                         headers={"content-type": "application/json",
                                                  "authorization": f"Bearer {ev.pop('_token', TOKEN)}"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return self.reply(r.status, json.loads(r.read() or b"{}"))
            except urllib.error.HTTPError as e:
                return self.reply(e.code, {"ok": False, "error": e.read().decode(errors="replace")[:300]})
        if not self.authed():
            return
        b = self.body()
        record(self.path, b)
        if self.path == "/v1/configure":
            STATE["settings"], STATE["inbound"] = b.get("settings") or {}, b.get("inbound") or STATE["inbound"]
            return self.reply(200, {"ok": True})
        if self.path in ("/v1/send", "/v1/poll"):
            with LOCK:
                STATE["n"] += 1
                n = STATE["n"]
            if (b.get("text") or "").startswith("FAIL"):
                return self.reply(502, {"ok": False, "error": "the platform refused it"})
            return self.reply(200, {"ok": True, "message_id": f"m{n}", **({"poll_id": f"p{n}"} if self.path == "/v1/poll" else {})})
        if self.path in ("/v1/edit", "/v1/unsend", "/v1/typing", "/v1/react", "/v1/hook"):
            return self.reply(200, {"ok": True})
        self.reply(404, {"ok": False, "error": "no such call"})


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        req, _ = super().get_request()
        return req, ("unix", 0)


class TcpServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    sock = os.environ.get("ASTRYX_PLUGIN_SOCKET")
    if sock:
        if os.path.exists(sock):
            os.unlink(sock)
        srv = UnixServer(sock, H)
    else:
        srv = TcpServer(("127.0.0.1", int(os.environ.get("ECHO_PORT", "0"))), H)
        print(f"echo: listening on {srv.server_address[1]}", flush=True)
    print("echo: ready", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
