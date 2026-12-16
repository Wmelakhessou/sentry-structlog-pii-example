"""Shared Sentry + structlog setup for every app and environment.

structlog hands stdlib logging the message, the fields (as `extra`) and a
real exc_info. Sentry's LoggingIntegration turns `extra` into log attributes,
error Additional Data and breadcrumb data. JSON is rendered only for the
console. One allowlist keeps PII fields out of Sentry.
"""

import logging
import os
import sys

import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger
from structlog.tracebacks import ExceptionDictTransformer

SAFE_FIELDS = {"organization_id", "conversation_id", "integration", "operation", "error_type"}
SDK_PREFIXES = ("sentry.", "code.", "logger.", "thread.", "process.", "server.", "os.")
# LogRecord attribute names: a structlog field with one of these names makes
# stdlib raise KeyError("Attempt to overwrite ...") once fields become `extra`.
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


def _rename_reserved(_, __, event_dict):
    for key in [k for k in event_dict if k in _RESERVED and k not in ("exc_info", "stack_info")]:
        event_dict[f"{key}_"] = event_dict.pop(key)
    return event_dict


def _allow(fields):
    return {
        k: v for k, v in (fields or {}).items()
        if k in SAFE_FIELDS or (k.startswith(SDK_PREFIXES) and not k.startswith("sentry.message.parameter."))
    }


def _before_send(event, hint):
    if "extra" in event:
        event["extra"] = _allow(event["extra"])
    return event


def _before_send_log(log, hint):
    log["attributes"] = _allow(log.get("attributes"))
    return log


def _before_breadcrumb(crumb, hint):
    if crumb.get("type") == "log":
        crumb["data"] = _allow(crumb.get("data"))
    return crumb


def setup(transport=None, dsn=None, variant="recommended"):
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[
            structlog.stdlib.ExtraAdder(),
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.ExceptionRenderer(ExceptionDictTransformer(show_locals=False)),
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # logs full URLs at INFO
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    ignore_logger("uvicorn.access")  # client IP + path?query; spans already cover requests

    structlog.configure(
        processors=[  # no format_exc_info / dict_tracebacks here: exc_info must reach stdlib
            structlog.contextvars.merge_contextvars,
            _rename_reserved,
            structlog.stdlib.render_to_log_kwargs,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    sentry_sdk.init(
        dsn=dsn or os.environ.get("SENTRY_DSN"),
        transport=transport,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "dev"),
        release=f"structlog-test@{variant}",
        integrations=[LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)],
        before_send=_before_send,
        before_send_log=_before_send_log,
        before_breadcrumb=_before_breadcrumb,
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "stack_frame_variables": False,
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "graphql": {"document": False, "variables": False},
            "database_query_data": False,
            "queues": False,
            "cookies": {"mode": "off"},
            "url_query_params": {"mode": "off"},
            "http_headers": {"request": {"mode": "denylist", "terms": ["forwarded", "-ip", "remote-", "via", "-user"]}},
        },
        _experiments={"agent_setup_complete": True},
    )
    sentry_sdk.set_tag("variant", variant)
