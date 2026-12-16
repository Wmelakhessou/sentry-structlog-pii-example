"""Local stand-in for Sentry: records every HTTP request body it receives.

Nothing leaves the machine. The test points the Sentry DSN at this server, so the
OTLPSpanExporter that sentry_sdk's OTLPIntegration creates sends its protobuf
payload here instead of to sentry.io. The same server also plays the
"third-party API" that the app calls with httpx.
"""

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVED = []  # list of dicts: {path, headers, body(bytes)}
_lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        with _lock:
            RECEIVED.append(
                {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
            )

    def do_POST(self):
        self._record()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self):
        self._record()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True}).encode())

    def log_message(self, *args):
        pass


def start(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
