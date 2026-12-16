"""Capture what the SDK would send. Records every envelope in memory.

If the SENTRY_DSN environment variable is set, envelopes are also sent to
that DSN, so you can compare what the SDK sends with what Sentry stores after
server-side scrubbing. With no SENTRY_DSN, nothing leaves the machine.
"""

import os

from sentry_sdk.transport import HttpTransport, Transport

CAPTURED = []  # list of (item_type, payload_json)

FAKE_DSN = "https://public@o0.ingest.sentry.io/0"


def _record(envelope):
    for item in envelope.items:
        ty = item.headers.get("type") or item.type
        try:
            payload = item.payload.json
        except Exception:
            payload = None
        if payload is None:
            try:
                import json

                payload = json.loads(item.payload.get_bytes())
            except Exception:
                payload = {"_raw": repr(item.payload.get_bytes()[:200])}
        CAPTURED.append((ty, payload))


class MemoryTransport(Transport):
    def capture_envelope(self, envelope):
        _record(envelope)

    def flush(self, timeout, callback=None):
        return None

    def kill(self):
        return None


class TeeTransport(HttpTransport):
    def capture_envelope(self, envelope):
        _record(envelope)
        super().capture_envelope(envelope)


def transport_and_dsn():
    dsn = os.environ.get("SENTRY_DSN")
    if dsn:
        return TeeTransport, dsn
    return MemoryTransport, FAKE_DSN
