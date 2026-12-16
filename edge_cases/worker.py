"""Batch/worker style: log.exception then re-raise, in a thread and at top level.
usage: .venv/bin/python -m edge_cases.worker"""
import atexit
import sys
import threading

from harness.capture import CAPTURED


def report():
    evs = [p for t, p in CAPTURED if t == "event"]
    print(f"[worker] {len(evs)} events", file=sys.stderr)
    for e in evs:
        ex = (e.get("exception") or {}).get("values") or []
        print(f"  logger={e.get('logger')} exc={[x['type'] for x in ex]} mech={[x.get('mechanism', {}).get('type') for x in ex]} extra={sorted(e.get('extra', {}))}", file=sys.stderr)


atexit.register(report)  # registered before sentry's atexit flush, so runs after it

from edge_cases.common import setup  # noqa: E402

setup()
import structlog  # noqa: E402

log = structlog.get_logger("worker")


def job(kind):
    try:
        raise RuntimeError(kind)
    except RuntimeError:
        log.exception("job_failed", operation=kind)
        raise


th = threading.Thread(target=job, args=("thread",)); th.start(); th.join()
job("main")
