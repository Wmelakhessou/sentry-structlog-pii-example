"""Shared helpers: set up the logging module (MOD env var, default: recommended) with an in-memory transport
and grep everything captured for fake PII markers ("FAKEPII")."""
import json
import sys
import time

import sentry_sdk

from harness.capture import CAPTURED, FAKE_DSN, MemoryTransport

MARK = "FAKEPII"


def setup():
    import os, importlib
    m = importlib.import_module(os.environ.get("MOD", "recommended.sentry_logging"))
    m.setup(MemoryTransport, FAKE_DSN)
    return m


def walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def flush():
    time.sleep(0.1)
    sentry_sdk.flush(timeout=5)
    time.sleep(0.1)


def leaks(label=""):
    flush()
    hits = []
    for ty, payload in CAPTURED:
        for path, val in walk(payload):
            if isinstance(val, str) and MARK in val:
                hits.append((ty, path, val[:160]))
    print(f"--- {label}: {len(CAPTURED)} items captured; {len(hits)} FAKEPII hits", file=sys.stderr)
    for h in hits:
        print("   LEAK", h, file=sys.stderr)
    return hits


def events():
    return [p for t, p in CAPTURED if t == "event"]


def logs():
    return [it for t, p in CAPTURED if t == "log" for it in p["items"]]
