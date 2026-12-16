"""CURRENT: the common setup this repo starts from.

structlog renders JSON (JSONRenderer) before stdlib logging, so Sentry's
LoggingIntegration sees one JSON string as the log message. Sentry init uses
sentry-sdk 3.x defaults for data collection and has no filtering hooks.
"""

import logging
import os
import sys

import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration


def setup(transport, dsn):
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    sentry_sdk.init(
        dsn=dsn,
        transport=transport,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "dev"),
        release="structlog-test@current",
        integrations=[
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR)
        ],
        _experiments={"agent_setup_complete": True},
    )
    sentry_sdk.set_tag("variant", "current")
