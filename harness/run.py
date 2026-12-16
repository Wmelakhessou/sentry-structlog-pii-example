"""Run one variant end to end.

usage: python -m harness.run current|recommended
Console output of the app goes to stdout. Captured Sentry payloads go to
out/<variant>.json.
"""

import importlib
import json
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

variant = sys.argv[1]
MODULES = {
    "current": "current_setup.logging_setup",
    "recommended": "recommended.sentry_logging",
}

from harness.capture import CAPTURED, transport_and_dsn  # noqa: E402

transport, dsn = transport_and_dsn()
setup_mod = importlib.import_module(MODULES[variant])
setup_mod.setup(transport, dsn)

import sentry_sdk  # noqa: E402
import uvicorn  # noqa: E402

from harness.app_routes import PORT, app  # noqa: E402

s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
PORT["value"] = port

server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
t = threading.Thread(target=server.run, daemon=True)
t.start()
while not server.started:
    time.sleep(0.05)

base = f"http://127.0.0.1:{port}"


def hit(path, body=None):
    req = urllib.request.Request(base + path, method="POST" if body else "GET")
    if body:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        urllib.request.urlopen(req).read()
    except Exception:
        pass
    time.sleep(0.2)


hit("/a-info")
hit("/b-handled-exception")
hit("/c-body-then-raise", {"transcript": "PII-TX-BODY caller said their name", "call_id": "c1"})
hit("/d-outbound-then-raise")
hit("/e-warning-with-exception")
hit("/f-log-exception-then-reraise")
hit("/g-error-with-exc-info")

time.sleep(0.5)
sentry_sdk.flush(timeout=5)
time.sleep(0.5)
server.should_exit = True
t.join(timeout=5)
sentry_sdk.flush(timeout=5)

out = Path("out")
out.mkdir(exist_ok=True)
(out / f"{variant}.json").write_text(json.dumps(CAPTURED, indent=1, default=str))
print(f"[harness] captured {len(CAPTURED)} items -> out/{variant}.json", file=sys.stderr)
