"""FastAPI probes through a real uvicorn server.
usage: .venv/bin/python -m edge_cases.web"""
import json
import socket
import sys
import threading
import time
import urllib.request

from edge_cases.common import CAPTURED, events, leaks, logs, setup

m = setup()

import structlog  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import BackgroundTasks, FastAPI, Request  # noqa: E402

log = structlog.get_logger("app.web")
app = FastAPI()


@app.get("/calls/{phone}/fail")
async def path_param_fail(phone: str):
    raise RuntimeError("unhandled in route")


@app.get("/log-reraise")
async def log_reraise():
    try:
        int("x")
    except ValueError:
        log.exception("parse_failed", operation="parse")
        raise


def bg_job():
    try:
        1 / 0
    except ZeroDivisionError:
        log.exception("bg_failed", operation="bg")
        raise


@app.get("/bg")
async def bg(tasks: BackgroundTasks):
    tasks.add_task(bg_job)
    return {"ok": True}


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


port = free_port()
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
t = threading.Thread(target=server.run, daemon=True); t.start()
while not server.started:
    time.sleep(0.05)


def hit(path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        urllib.request.urlopen(req).read()
    except Exception:
        pass
    time.sleep(0.3)


marks = []
def section(name):
    marks.append((name, len(CAPTURED)))

section("path+headers")
hit("/calls/FAKEPII-phone/fail?caller=FAKEPII-query", headers={
    "Referer": "https://app.example.invalid/c?caller=FAKEPII-referer",
    "X-Caller-Name": "FAKEPII-xheader",
    "User-Agent": "FAKEPII-ua",
    "Cookie": "c=FAKEPII-cookie",
    "Authorization": "Bearer FAKEPII-auth",
})
section("log-reraise")
hit("/log-reraise")
section("bg")
hit("/bg?caller=FAKEPII-bgquery")
time.sleep(0.5)
server.should_exit = True
t.join(timeout=5)
leaks("web")

evs = events()
print(f"\n{len(evs)} events", file=sys.stderr)
for e in evs:
    ex = (e.get("exception") or {}).get("values") or []
    print(f"- logger={e.get('logger')} level={e.get('level')} exc={[x['type'] for x in ex]} mech={[x.get('mechanism') for x in ex]} transaction={e.get('transaction')}", file=sys.stderr)
    print(f"    request={json.dumps(e.get('request'))[:600]}", file=sys.stderr)
    print(f"    user={e.get('user')} crumbs={[(c.get('type'), c.get('category'), c.get('message')) for c in (e.get('breadcrumbs') or {}).get('values', [])]}", file=sys.stderr)
