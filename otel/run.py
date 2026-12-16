"""Does PII in OTel span attributes reach Sentry via sentry-sdk's OTLPIntegration?

Usage:  python run.py <mode>

  a  default sentry_sdk.init (OTLPIntegration only, no traces_sample_rate)
  b  restrictive data_collection + before_send_span that deletes url attributes
  c0 like (a) + a SpanProcessor that rewrites url attributes in on_start (pitfall demo)
  c  like (a) + OTel-side fix: a SpanProcessor that rewrites url attributes in on_end
  d  like (a) + OTel-side fix: FastAPI server_request_hook + httpx (async_)request_hook
  f  OTLPIntegration(setup_otlp_traces_exporter=False) + our own OTLPSpanExporter to the
     same DSN-derived endpoint, wrapped by a redacting exporter (public APIs only)
  g  like (d), using the reusable otel_redaction.instrument(app)
  e  like (a) + OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_* env vars (header capture on,
     Authorization sanitized) to show what header capture does

Each mode runs in its own process because the TracerProvider and the Sentry client
are process-global. The DSN points at a local recorder (collector.py), so the exact
OTLP protobuf that would go to Sentry is captured and decoded. Nothing is sent to a
real Sentry or OTLP endpoint.
"""

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

MODE = sys.argv[1] if len(sys.argv) > 1 else "a"

if MODE == "e":
    # Must be set before the instrumentors are imported/instantiated.
    os.environ["OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST"] = ".*"
    os.environ["OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SANITIZE_FIELDS"] = "authorization,cookie"

import collector  # noqa: E402

COLLECTOR = collector.start()
CPORT = COLLECTOR.server_address[1]
FAKE_DSN = f"http://fakepublickey@127.0.0.1:{CPORT}/4242"

MARKERS = [
    "FAKE-NAME-1", "FAKE-TOKEN-1",          # inbound query string on GET /x
    "FAKE-TOKEN-3", "FAKE-NAME-3", "FAKE-COOKIE-1",  # inbound headers on GET /x
    "FAKE-TRANSCRIPT-1",                    # inbound JSON body on POST /transcript
    "FAKE-TOKEN-2", "FAKE-NAME-2",          # outbound httpx query string
    "FAKE-TOKEN-4",                         # outbound httpx Authorization header
    "FAKE-NAME-5", "FAKE-TOKEN-5",          # inbound query string on GET /boom (raises)
]

# ---------------------------------------------------------------------------
# 1. OpenTelemetry tracing set up first, as in the customer's service
# ---------------------------------------------------------------------------
from opentelemetry import trace  # noqa: E402
from opentelemetry.sdk.resources import Resource  # noqa: E402
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider  # noqa: E402

provider = TracerProvider(resource=Resource.create({"service.name": "otel-span-check"}))

URL_KEYS_TO_SCRUB = {
    # old (default) HTTP semconv
    "http.url", "http.target",
    # stable HTTP semconv
    "url.full", "url.query",
}


def scrub_url(value):
    """Replace every query-param value with [Filtered]; keep names for debuggability."""
    if not isinstance(value, str) or "?" not in value and "=" not in value:
        return value
    if "?" in value:
        base, _, query = value.partition("?")
        prefix = base + "?"
    else:
        prefix, query = "", value
    parts = []
    for part in query.split("&"):
        name, sep, _ = part.partition("=")
        parts.append(f"{name}=[Filtered]" if sep else part)
    return prefix + "&".join(parts)


def scrubbed(attrs):
    return {k: (scrub_url(v) if k in URL_KEYS_TO_SCRUB else v) for k, v in (attrs or {}).items()}


class ScrubUrlOnStartProcessor(SpanProcessor):
    """Mode c0: rewrite in on_start. Shown as a pitfall: the ASGI middleware calls
    span.set_attributes(attributes) again right after starting the server span
    (opentelemetry/instrumentation/asgi/__init__.py ~line 789), undoing this."""

    def on_start(self, span, parent_context=None):
        for key in URL_KEYS_TO_SCRUB:
            val = span.attributes.get(key) if span.attributes else None
            if val is not None:
                span.set_attribute(key, scrub_url(val))


class ScrubUrlOnEndProcessor(SpanProcessor):
    """Mode c: rewrite in on_end, before the (batched) OTLP exporter serializes the span.
    Registered on the provider before sentry_sdk.init, so it runs before Sentry's
    BatchSpanProcessor. Uses the private span._attributes because ended spans are
    read-only through the public API."""

    def on_end(self, span):
        if any(k in URL_KEYS_TO_SCRUB for k in (span.attributes or {})):
            span._attributes = scrubbed(span.attributes)


if MODE == "c0":
    provider.add_span_processor(ScrubUrlOnStartProcessor())
if MODE == "c":
    provider.add_span_processor(ScrubUrlOnEndProcessor())

trace.set_tracer_provider(provider)

# ---------------------------------------------------------------------------
# 2. The app: FastAPI + httpx, instrumented with OTel
# ---------------------------------------------------------------------------
import httpx  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: E402
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # noqa: E402

app = FastAPI()


@app.get("/x")
async def x(caller: str, token: str):
    async with httpx.AsyncClient() as client:
        await client.get(
            f"http://127.0.0.1:{CPORT}/thirdparty",
            params={"token": "FAKE-TOKEN-2", "caller": "FAKE-NAME-2"},
            headers={"Authorization": "Bearer FAKE-TOKEN-4"},
        )
    return {"ok": True}


@app.post("/transcript")
async def transcript(request: Request):
    body = await request.json()
    return {"len": len(body.get("transcript", ""))}


@app.get("/boom")
async def boom(caller: str, token: str):
    raise RuntimeError("boom")


def server_request_hook(span, scope):
    """OTel-side fix (mode d) for inbound requests."""
    if span and span.is_recording():
        for key in URL_KEYS_TO_SCRUB:
            val = span.attributes.get(key) if span.attributes else None
            if val is not None:
                span.set_attribute(key, scrub_url(val))


def httpx_request_hook(span, request):
    """OTel-side fix (mode d) for outbound sync httpx.Client calls."""
    if span and span.is_recording():
        for key in URL_KEYS_TO_SCRUB:
            val = span.attributes.get(key) if span.attributes else None
            if val is not None:
                span.set_attribute(key, scrub_url(val))


async def httpx_async_request_hook(span, request):
    """OTel-side fix (mode d) for httpx.AsyncClient. MUST be `async def`: a plain
    function passed as async_request_hook is silently dropped by the instrumentor
    (opentelemetry/instrumentation/httpx/__init__.py, iscoroutinefunction check)."""
    httpx_request_hook(span, request)


if MODE == "g":
    # The reusable module from this folder (otel_redaction.py).
    from otel_redaction import instrument

    instrument(app)
elif MODE == "d":
    FastAPIInstrumentor.instrument_app(app, server_request_hook=server_request_hook)
    HTTPXClientInstrumentor().instrument(
        request_hook=httpx_request_hook, async_request_hook=httpx_async_request_hook
    )
else:
    FastAPIInstrumentor.instrument_app(app)
    HTTPXClientInstrumentor().instrument()

# ---------------------------------------------------------------------------
# 3. sentry_sdk.init AFTER the TracerProvider, OTLPIntegration with defaults
# ---------------------------------------------------------------------------
import sentry_sdk  # noqa: E402
from sentry_sdk.integrations.otlp import OTLPIntegration  # noqa: E402

BEFORE_SEND_SPAN_CALLS = []


def before_send_span(span, hint):
    BEFORE_SEND_SPAN_CALLS.append(span.get("name"))
    attrs = span.get("attributes") or {}
    for key in list(attrs):
        if key.startswith("url.") or key.startswith("http.url") or key == "http.target":
            del attrs[key]
    return span


init_kwargs = dict(dsn=FAKE_DSN, integrations=[OTLPIntegration()], debug=False)

if MODE == "f":
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
    from sentry_sdk.consts import VERSION, EndpointType
    from sentry_sdk.utils import Dsn

    class RedactingExporter(SpanExporter):
        def __init__(self, inner):
            self.inner = inner

        def export(self, spans):
            return self.inner.export([
                ReadableSpan(
                    name=s.name, context=s.context, parent=s.parent, resource=s.resource,
                    attributes=scrubbed(s.attributes), events=s.events, links=s.links,
                    kind=s.kind, status=s.status, start_time=s.start_time,
                    end_time=s.end_time, instrumentation_scope=s.instrumentation_scope,
                )
                for s in spans
            ])

        def shutdown(self):
            self.inner.shutdown()

        def force_flush(self, timeout_millis=30000):
            return self.inner.force_flush(timeout_millis)

    # Same endpoint + auth header that otlp.py lines 92-94 derive from the DSN.
    auth = Dsn(FAKE_DSN).to_auth(f"sentry.python/{VERSION}")
    provider.add_span_processor(BatchSpanProcessor(RedactingExporter(OTLPSpanExporter(
        endpoint=auth.get_api_url(EndpointType.OTLP_TRACES),
        headers={"X-Sentry-Auth": auth.to_header()},
    ))))
    init_kwargs["integrations"] = [OTLPIntegration(setup_otlp_traces_exporter=False)]
if MODE == "b":
    init_kwargs.update(
        data_collection={
            "url_query_params": {"mode": "off"},
            "http_bodies": [],
            "user_info": False,
            "http_headers": {"request": {"mode": "denylist"}},
        },
        before_send_span=before_send_span,
    )
sentry_sdk.init(**init_kwargs)

# ---------------------------------------------------------------------------
# 4. Run the server and send traffic with urllib (not instrumented)
# ---------------------------------------------------------------------------
import uvicorn  # noqa: E402

config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
server = uvicorn.Server(config)
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)
APORT = server.servers[0].sockets[0].getsockname()[1]
BASE = f"http://127.0.0.1:{APORT}"


def call(method, path, body=None, headers=None):
    req = urllib.request.Request(BASE + path, method=method, data=body, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


statuses = {
    "GET /x": call(
        "GET",
        "/x?" + urllib.parse.urlencode({"caller": "FAKE-NAME-1", "token": "FAKE-TOKEN-1"}),
        headers={
            "Authorization": "Bearer FAKE-TOKEN-3",
            "X-Caller-Name": "FAKE-NAME-3",
            "Cookie": "session=FAKE-COOKIE-1",
        },
    ),
    "POST /transcript": call(
        "POST",
        "/transcript",
        body=json.dumps({"transcript": "FAKE-TRANSCRIPT-1"}).encode(),
        headers={"Content-Type": "application/json"},
    ),
    "GET /boom": call("GET", "/boom?" + urllib.parse.urlencode({"caller": "FAKE-NAME-5", "token": "FAKE-TOKEN-5"})),
}

provider.force_flush()
sentry_sdk.flush(timeout=5)
time.sleep(0.5)

# ---------------------------------------------------------------------------
# 5. Decode what the local "Sentry" received
# ---------------------------------------------------------------------------
from google.protobuf.json_format import MessageToDict  # noqa: E402
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest  # noqa: E402


def any_value(v):
    for k in ("string_value", "int_value", "bool_value", "double_value"):
        if v.HasField(k):
            return getattr(v, k)
    if v.HasField("array_value"):
        return [any_value(x) for x in v.array_value.values]
    return MessageToDict(v)


otlp_requests, otlp_spans, envelope_hits, other = [], [], [], []
for r in collector.RECEIVED:
    if "/integration/otlp/v1/traces" in r["path"]:
        otlp_requests.append({"path": r["path"], "x_sentry_auth": r["headers"].get("X-Sentry-Auth", "")[:60] + "..."})
        msg = ExportTraceServiceRequest()
        msg.ParseFromString(r["body"])
        for rs in msg.resource_spans:
            for ss in rs.scope_spans:
                for s in ss.spans:
                    attrs = {a.key: any_value(a.value) for a in s.attributes}
                    events = [
                        {"name": e.name, "attributes": {a.key: any_value(a.value) for a in e.attributes}}
                        for e in s.events
                    ]
                    otlp_spans.append({"scope": ss.scope.name, "name": s.name, "attributes": attrs, "events": events})
    elif "/envelope/" in r["path"]:
        text = r["body"].decode("utf-8", "replace")
        for line in text.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict) or "request" not in item:
                continue
            envelope_hits.append({"event_type": item.get("type", "error"), "request": item["request"]})
    elif r["path"].startswith("/thirdparty"):
        pass
    else:
        other.append(r["path"])


def find_markers(obj, path=""):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += find_markers(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += find_markers(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        for m in MARKERS:
            if m in obj:
                out.append((m, path, obj))
    return out


marker_map = {m: [] for m in MARKERS}
for s in otlp_spans:
    for m, path, val in find_markers({"name": s["name"], "attributes": s["attributes"], "events": s["events"]}):
        marker_map[m].append(f'span "{s["name"]}" -> {path} = {val!r}')

envelope_marker_map = {m: [] for m in MARKERS}
for ev in envelope_hits:
    for m, path, val in find_markers(ev["request"], "request"):
        envelope_marker_map[m].append(f"error event -> {path} = {val!r}")

result = {
    "mode": MODE,
    "statuses": statuses,
    "otlp_requests": otlp_requests,
    "otlp_span_count": len(otlp_spans),
    "otlp_spans": otlp_spans,
    "before_send_span_calls": len(BEFORE_SEND_SPAN_CALLS),
    "markers_in_otlp_spans": marker_map,
    "markers_in_error_events": envelope_marker_map,
    "error_event_requests": envelope_hits,
    "other_requests": other,
}
TAG = MODE + ("-stable-semconv" if os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN") else "")
result["semconv_opt_in"] = os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "")
os.makedirs("results", exist_ok=True)
with open(f"results/{TAG}.json", "w") as f:
    json.dump(result, f, indent=2, default=str)

print(f"=== mode {TAG} ===")
print("inbound statuses:", statuses)
print("OTLP export requests to local 'Sentry':", [r["path"] for r in otlp_requests])
print("spans exported:", len(otlp_spans), "| before_send_span called:", len(BEFORE_SEND_SPAN_CALLS), "times")
print("-- markers found in OTLP span payload --")
for m, hits in marker_map.items():
    print(f"  {m}: {'NOT PRESENT' if not hits else ''}")
    for h in hits:
        print("     ", h)
print("-- markers found in Sentry error event (envelope) --")
for m, hits in envelope_marker_map.items():
    if hits:
        print(f"  {m}:")
        for h in hits:
            print("     ", h)
server.should_exit = True
