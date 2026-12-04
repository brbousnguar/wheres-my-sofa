#!/usr/bin/env python3
"""The morning check, side by side: the same job run tool by tool and in Code Mode, live.

    BACKOFFICE_MCP_URL=https://<sofa-backoffice-mcp>/mcp BACKOFFICE_MCP_KEY=... OPENROUTER_API_KEY=... \\
    SAPI_URL=https://<sofa-orders-sapi> BACKOFFICE_KEY=... demo/morning.py

The page talks only to this server, which holds the keys. POST /api/run starts one run and streams
its events as JSON lines; the page starts both modes at once. The call tasks the runs create are
read from the System API's back office, the CRM of the demo. Listens on 127.0.0.1, on DEMO_PORT or a
free port, and prints the address.
"""
import json
import os
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import morning_check  # noqa: E402

MCP_URL = os.environ["BACKOFFICE_MCP_URL"].rstrip("/")
MCP_URL = MCP_URL if MCP_URL.endswith("/mcp") else MCP_URL + "/mcp"
MCP_KEY = os.environ["BACKOFFICE_MCP_KEY"]
LLM_KEY = os.environ["OPENROUTER_API_KEY"]
BACKOFFICE = os.environ["SAPI_URL"].rstrip("/") + "/api/backoffice"
BACKOFFICE_KEY = os.environ["BACKOFFICE_KEY"]
MODEL = os.environ.get("MORNING_MODEL", morning_check.DEFAULT_MODEL)


def backoffice(method, path):
    req = urllib.request.Request(BACKOFFICE + path, method=method, headers={"x-api-key": BACKOFFICE_KEY})
    with urllib.request.urlopen(req, timeout=30, context=morning_check.TLS) as resp:
        return json.load(resp)


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", content_type)
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, (HERE / "morning.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            key = json.loads(morning_check.ANSWERS.read_text())
            self.reply(200, {"model": MODEL, "openOrders": key["openOrders"], "lateOrders": len(key["lateOrders"])})
        elif self.path == "/api/tasks":
            self.reply(200, backoffice("GET", "/call-tasks"))
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "{}")
        if self.path == "/api/reset":
            return self.reply(200, backoffice("DELETE", "/call-tasks"))
        if self.path != "/api/run" or body.get("mode") not in ("tools", "code"):
            return self.reply(404, {"error": "not found"})
        # One JSON object per line, flushed as the run goes. The connection closes at the end.
        self.send_response(200)
        self.send_header("content-type", "application/x-ndjson")
        self.send_header("cache-control", "no-store")
        self.end_headers()

        def emit(event):
            try:
                self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode())
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass  # the page went away; the run finishes anyway

        try:
            morning_check.run(body["mode"], MCP_URL, MCP_KEY, LLM_KEY, body.get("model") or MODEL,
                              (body.get("question") or "").strip() or None, emit)
        except Exception as e:  # noqa: BLE001  the page shows it instead of hanging
            emit({"type": "done", "mode": body["mode"], "error": str(e), "stats": {}, "result": None, "score": None})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("DEMO_PORT", 0))), Handler)
    print(f"Morning check at http://127.0.0.1:{server.server_port}/", flush=True)
    server.serve_forever()
