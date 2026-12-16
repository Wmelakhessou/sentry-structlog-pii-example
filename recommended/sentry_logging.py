"""Shared Sentry + structlog setup for every app and environment.

structlog hands stdlib logging the message, the fields (as `extra`) and a
real exc_info. Sentry's LoggingIntegration turns `extra` into log attributes,
error Additional Data and breadcrumb data. JSON is rendered only for the
console. One allowlist keeps PII fields out of Sentry.
"""

import logging
import os
import re
import sys

import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger, ignore_logger_for_events
from structlog.tracebacks import ExceptionDictTransformer

SAFE_FIELDS = {"organization_id", "conversation_id", "integration", "operation", "error_type"}
SDK_PREFIXES = ("sentry.", "code.", "logger.", "thread.", "process.", "server.", "os.")
# LogRecord attribute names: a structlog field with one of these names makes
# stdlib raise KeyError("Attempt to overwrite ...") once fields become `extra`.
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
# A URL's query string inside free text, e.g. an httpx error message.
_URL_QUERY = re.compile(r"(https?://[^\s'\"?#]+)[?#][^\s'\"]*")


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
    # Additional Data isn't searchable in Issues; tags are. Copy the safe fields from the
    # log call (extra) or, for errors not logged (unhandled), from structlog contextvars.
    fields = {**structlog.contextvars.get_contextvars(), **event.get("extra", {})}
    tags = event.setdefault("tags", {})
    for key in SAFE_FIELDS & fields.keys():
        tags.setdefault(key, str(fields[key])[:200])
    record = hint.get("log_record")
    if record is not None and record.args:  # library log with %-args: keep the template, drop the values
        event["logentry"] = {"message": str(record.msg), "formatted": str(record.msg), "params": []}
    for exc in (event.get("exception") or {}).get("values", []):
        if exc.get("value"):  # e.g. httpx.HTTPStatusError puts the full URL in its message
            exc["value"] = _URL_QUERY.sub(r"\1?[Filtered]", exc["value"])
    return event


def _before_send_log(log, hint):
    log["attributes"] = _allow(log.get("attributes"))
    if "sentry.message.template" in log["attributes"]:  # library log with %-args: template only
        log["body"] = log["attributes"]["sentry.message.template"]
    return log


def _before_breadcrumb(crumb, hint):
    if crumb.get("type") == "log":
        crumb["data"] = _allow(crumb.get("data"))
        record = hint.get("log_record")
        if record is not None and record.args:
            crumb["message"] = str(record.msg)
    return crumb


def setup(transport=None, dsn=None, variant="recommended", otlp=False):
    """otlp=True adds OTLPIntegration (call setup() after your TracerProvider is set)."""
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
    # httpx logs full URLs at INFO. This also hides those lines on the console.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    ignore_logger("uvicorn.access")  # client IP + path?query; spans already cover requests
    ignore_logger_for_events("uvicorn.access")  # ignore_logger only covers Sentry Logs, not breadcrumbs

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

    integrations = [LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)]
    if otlp:
        from sentry_sdk.integrations.otlp import OTLPIntegration

        integrations.append(OTLPIntegration())  # spans skip data_collection: see otel/otel_redaction.py

    sentry_sdk.init(
        dsn=dsn or os.environ.get("SENTRY_DSN"),
        transport=transport,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "dev"),
        release=f"structlog-test@{variant}",
        integrations=integrations,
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
            # allowlist, matched by substring: "accept" also keeps accept-language, "host" keeps
            # x-forwarded-host. Headers containing none of these terms (Referer, User-Agent) become [Filtered].
            # Unknown data_collection keys are ignored without a warning, so check spelling.
            "http_headers": {"request": {"mode": "allowlist", "terms": ["content-type", "content-length", "accept", "host"]}},
        },
    )
    sentry_sdk.set_tag("variant", variant)
