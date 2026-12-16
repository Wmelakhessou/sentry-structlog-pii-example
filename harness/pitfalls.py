"""Three traps when moving structlog to render_to_log_kwargs.

usage: python -m harness.pitfalls reserved_keys|traceback_in_chain|dict_tracebacks_locals

Nothing is sent anywhere: events are captured in memory.
"""

import logging
import sys

import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration

from harness.capture import CAPTURED, FAKE_DSN, MemoryTransport


def _plain_init():
    sentry_sdk.init(
        dsn=FAKE_DSN,
        transport=MemoryTransport,
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        _experiments={"agent_setup_complete": True},
    )


def reserved_keys():
    """A field named like a LogRecord attribute crashes the log call."""
    logging.basicConfig(level=logging.INFO, force=True)
    _plain_init()

    print("Without the rename step:")
    structlog.configure(
        processors=[structlog.stdlib.render_to_log_kwargs],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    log = structlog.get_logger("demo")
    for key in ["name", "message", "filename", "module", "process"]:
        try:
            log.info("caller_lookup", **{key: "x"})
            print(f"  field {key!r}: ok")
        except Exception as e:
            print(f"  field {key!r}: {type(e).__name__}: {e}")

    print("With recommended/sentry_logging.py (renames to name_, message_, ...):")
    from recommended import sentry_logging

    sentry_logging.setup(MemoryTransport, FAKE_DSN)
    log = structlog.get_logger("demo")
    for key in ["name", "message", "filename", "module", "process"]:
        log.info("caller_lookup", **{key: "x"})
        print(f"  field {key!r}: ok")


def traceback_in_chain():
    """A traceback processor before render_to_log_kwargs removes the stack."""
    logging.basicConfig(level=logging.INFO, force=True)
    _plain_init()
    for label, chain in [
        ("render_to_log_kwargs only", [structlog.stdlib.render_to_log_kwargs]),
        (
            "format_exc_info, then render_to_log_kwargs",
            [structlog.processors.format_exc_info, structlog.stdlib.render_to_log_kwargs],
        ),
    ]:
        structlog.configure(
            processors=chain,
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
        )
        log = structlog.get_logger("demo")
        try:
            [][1]
        except IndexError:
            log.error("lookup_failed", exc_info=True)
        sentry_sdk.flush()
        event = [p for t, p in CAPTURED if t == "event"][-1]
        print(f"  {label}: Sentry event has a stack trace = {'exception' in event}")


def dict_tracebacks_locals():
    """structlog's dict_tracebacks includes frame locals by default."""
    logging.basicConfig(level=logging.INFO, format="%(message)s", force=True)
    structlog.configure(
        processors=[structlog.processors.dict_tracebacks, structlog.processors.JSONRenderer()],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )
    log = structlog.get_logger("demo")
    transcript_text = "PII-TX-LOCAL".lower().upper()  # noqa: F841 (a local variable)
    try:
        1 / 0
    except ZeroDivisionError:
        log.exception("boom")
    print("  ^ look for \"locals\" and transcript_text in the console line above")


if __name__ == "__main__":
    {"reserved_keys": reserved_keys,
     "traceback_in_chain": traceback_in_chain,
     "dict_tracebacks_locals": dict_tracebacks_locals}[sys.argv[1]]()
