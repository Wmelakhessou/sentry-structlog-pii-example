"""Remove query-string values from OpenTelemetry HTTP spans before export.

Why: sentry-sdk's OTLPIntegration exports your OTel spans as-is. The SDK's
`data_collection` settings and `before_send_span` do not apply to them. So a
URL like /calls?caller=<name>&token=<token> reaches Sentry (and any other OTLP
backend) word for word in `http.url` / `url.full` / `url.query`.

Usage, where you instrument today:

    from otel_redaction import instrument
    instrument(app)          # instead of FastAPIInstrumentor / HTTPXClientInstrumentor

Query parameter names are kept and values become [Filtered], e.g.
/calls?caller=[Filtered]&token=[Filtered]. The client IP becomes [Filtered].
Tested in run.py, mode "g".
"""

from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

URL_KEYS = ("http.url", "http.target", "url.full", "url.query")  # old and stable semconv
IP_KEYS = ("client.address", "net.peer.ip", "http.client_ip")


def scrub_url(value):
    if not isinstance(value, str) or ("?" not in value and "=" not in value):
        return value
    prefix, query = ("", value)
    if "?" in value:
        base, _, query = value.partition("?")
        prefix = base + "?"
    parts = []
    for part in query.split("&"):
        name, sep, _ = part.partition("=")
        parts.append(f"{name}=[Filtered]" if sep else part)
    return prefix + "&".join(parts)


def _scrub_span(span, *_):
    if span is not None and span.is_recording() and span.attributes:
        for key in URL_KEYS:
            if key in span.attributes:
                span.set_attribute(key, scrub_url(span.attributes[key]))
        for key in IP_KEYS:
            if key in span.attributes:
                span.set_attribute(key, "[Filtered]")


async def _scrub_span_async(span, *_):
    # Must be `async def`: the httpx instrumentor silently ignores a plain
    # function passed as async_request_hook.
    _scrub_span(span)


def instrument(app):
    FastAPIInstrumentor.instrument_app(app, server_request_hook=_scrub_span)
    HTTPXClientInstrumentor().instrument(request_hook=_scrub_span, async_request_hook=_scrub_span_async)
