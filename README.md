# structlog + Sentry Python SDK 3.x: structured logs without leaking PII

This repo answers one question with a runnable test:

> structlog renders every log record into one JSON line before Sentry's logging integration sees it. Is parsing that JSON back apart in `before_send`, `before_send_log` and `before_breadcrumb` the expected approach, or is there a supported way to give Sentry the structured fields and keep PII out?

**Short answer:** you don't need to parse JSON. End the structlog chain with `structlog.stdlib.render_to_log_kwargs` and render JSON only for the console. Sentry then gets every field as a separate value, and errors get their stack trace back. A small allowlist (one function, used by all three hooks) keeps PII fields out. A few `data_collection` settings stop the SDK's own PII collection. The whole setup is one shared module, [`recommended/sentry_logging.py`](recommended/sentry_logging.py), used by every app and environment.

Server-side scrubbing (Advanced Data Scrubbing) is still useful as a second layer. But regex rules can only match patterns like emails, phone numbers and tokens. They cannot find names, addresses or free-text transcripts. Those have to be filtered in the SDK, and the allowlist does that.

Tested with sentry-sdk 3.1.0, structlog 26.1.0, Python 3.12, FastAPI, and @sentry/nextjs 11.27. All personal data in this repo is fake (strings starting with `PII-`).

## Why the JSON line causes the extra code

| With JSON rendered in structlog (current) | With `render_to_log_kwargs` (recommended) |
|---|---|
| Sentry gets one string, so every field (names, transcripts) ends up in the log body and the error message | Each field becomes a separate log attribute, error "Additional Data" value and breadcrumb data value, so it can be allowed or dropped by name |
| `log.error(..., exc_info=True)` and `log.warning(..., exc_info=True)` lose the stack trace, because `format_exc_info` turns it into text inside the JSON | `exc_info` reaches Sentry, so every logged error (ERROR and above, with `event_level=ERROR`) creates an issue with a full stack trace. Warnings stay logs and breadcrumbs. |
| Warnings with an exception store the full traceback text in the log body | The log body is just the event name |
| Helpers have to parse JSON and rewrite the message, the formatted line and the params | No parsing |

The SDK code behind this (sentry-sdk 3.1.0):

- `sentry_sdk/integrations/logging.py:250`: `_extra_from_record` reads stdlib `extra`. It is used for error extra (`:343`), breadcrumb data (`:380`) and log attributes (`:416`). Keys starting with `_` are skipped.
- `logging.py:292`: `exc_info` on the record becomes a full exception with stack trace.
- `structlog/stdlib.py:978`: `render_to_log_kwargs` passes the event as the message, the fields as `extra`, and `exc_info` / `stack_info` / `stacklevel` as real arguments.
- `structlog/stdlib.py:1145`: `ProcessorFormatter` copies the record before it clears `exc_info` for console output. Sentry still sees the exception.

## The recommended module

[`recommended/sentry_logging.py`](recommended/sentry_logging.py) is about 140 lines including comments. Call `setup()` once at startup. If your spans reach Sentry through `OTLPIntegration`, call `setup(otlp=True)` after your OpenTelemetry TracerProvider is set up, so the module adds that integration too (see the OpenTelemetry section).

What it does:

1. **structlog chain** ends with `render_to_log_kwargs`. There is no traceback processor in this chain (see the traps section below).
2. **Console output** uses `structlog.stdlib.ProcessorFormatter`, so console JSON still has every field and the traceback (without frame locals).
3. **One allowlist** (`_allow`), used by `before_send` (error extra), `before_send_log` (log attributes) and `before_breadcrumb` (log breadcrumb data). It keeps:
   - the business fields `organization_id`, `conversation_id`, `integration`, `operation`, `error_type`
   - the SDK's own attributes (`sentry.*`, `code.*`, `logger.*`, `thread.*`, `process.*`, `server.*`, `os.*`)

   Everything else is dropped. Edit `SAFE_FIELDS` to change what is kept. `before_send` also copies the business fields to tags, because error "Additional Data" is not searchable in Issues and tags are. It takes them from the log call, or from structlog contextvars for errors that were not logged (unhandled exceptions). Fields bound only with `log.bind()` are not visible to unhandled errors: use `structlog.contextvars.bind_contextvars()` for those.
4. **Reserved field names are renamed** (`name` becomes `name_`, and so on), so a log call with a field like `name=` doesn't crash.
5. **Noisy library loggers are quieted:**
   - `httpx` and `httpcore` log every request URL, query string included, at INFO. They are raised to WARNING. This also hides those lines on your console.
   - `uvicorn.access` (client IP plus path and query) is excluded from Sentry Logs and from breadcrumbs. These need two separate calls in SDK 3.x: `ignore_logger` only covers Sentry Logs.
6. **Library log messages keep their template, not their values.** When another library logs with `%`-style arguments (`log.info("fetched caller %s", name)`), Sentry gets `fetched caller %s` in the error message, breadcrumb and log body.
7. **URL query strings inside exception messages are filtered.** For example, `httpx.HTTPStatusError` puts the full URL in its message.
8. **`data_collection`** turns off what SDK 3.x collects by default:
   - request bodies, stack frame variables, user IP and identity, cookies, URL query strings
   - AI prompts and responses, MCP inputs and outputs, GraphQL documents, DB query data, queue payloads

   Request headers use an allowlist (`content-type`, `content-length`, `accept`, `host`). The SDK matches these terms as substrings of the header name, so `accept` also keeps `accept-language` and `accept-encoding`, and `host` also keeps `x-forwarded-host`. Headers whose names contain none of the terms, including `Referer` (which holds the calling URL and its query), are stored as `[Filtered]`. Unknown `data_collection` keys are ignored without a warning, so a typo fails open: check the spelling.

Change the allowlist and `data_collection` to fit your data. Everything else should not need changes.

**Other log backends:** the allowlist only filters what goes to Sentry. If an OpenTelemetry `LoggingHandler` is attached to stdlib logging (for another backend), it turns every `extra` field into a log attribute (opentelemetry-instrumentation-logging 0.67b1, `handler.py:156`), including fields like `caller_name` and `transcript`. Before this change those values were inside the JSON string instead. Filter them in that pipeline too, for example with a `logging.Filter` on the OTel handler or a processor in your Collector.

## Test results

The test app ([`harness/app_routes.py`](harness/app_routes.py)) has these endpoints:

- an info log with a caller name, address and transcript
- `log.exception` with a transcript in a local variable
- a POST body with a transcript, then an unhandled error
- an outbound httpx call with `?token=...&caller=...` in the URL, then an error
- `log.warning(..., exc_info=True)`
- `log.exception` followed by re-raise
- `log.error(..., exc_info=True)`

Where the fake PII ends up in what the SDK sends:

| Fake PII | current setup | recommended |
|---|---|---|
| caller name (log field) | log body, error message | not sent |
| address (log field) | log body | not sent |
| transcript (log field) | log body | not sent |
| transcript in a local variable | stack frame variables | not sent |
| transcript in the request body | error request data, stack frame variables | not sent |
| token in an outbound URL | httpx / uvicorn log bodies and parameters, log breadcrumb | not sent |
| name in an outbound URL query | same as above, plus HTTP breadcrumb URL | not sent |
| client IP | `user.ip_address` on every log, error user | not sent |

Other checks:

| Check | current | recommended |
|---|---|---|
| `log.exception` has a stack trace | yes | yes |
| `log.error(exc_info=True)` has a stack trace | **no** | yes |
| Duplicate events for log-then-re-raise | none | none |
| Logs searchable by `organization_id`, `conversation_id`, `operation`, `error_type` | no | yes (log attributes) |
| Issues searchable by the same fields | no | yes (copied to tags) |
| Console JSON has every field and the traceback | yes | yes (no frame locals) |

We also sent both variants to a real Sentry project, with default server settings. The stored data matched the table above.

**Edge cases** ([`edge_cases/`](edge_cases/)). An independent review tried to break the recommended module: run `python -m edge_cases.web`, `python -m edge_cases.worker` and `python -m edge_cases.probes <case>`, where the cases are `structlog_fields positional foreign_logger exc_variants async_and_threads warnings reserved capture_api exception_values`. These covered:

- `bind()` and contextvars
- nested dicts
- async loggers, asyncio tasks and threads
- `exc_info` variants and `stack_info`
- library loggers with `%`-args
- uvicorn's access log on failing requests
- request headers
- background tasks
- batch-style top-level errors

No structlog field outside the allowlist reached Sentry, and there was one event per failure. The remaining leaks all come from code that a logging setup cannot see. They are listed in the next section.

## What a logging setup cannot catch

These need a coding rule or a setting in the app, not more filtering code:

- **Exception messages built from data:** `raise ValueError(f"no caller {name}")` and `KeyError(name)`. Sentry stores the exception message. Keep personal data out of exception messages.
- **pydantic validation errors** include the bad input value. Set `model_config = ConfigDict(hide_input_in_errors=True)` on models that hold call data.
- **Log messages that are already formatted:** f-strings, `logging.captureWarnings` output, asyncio's "Task exception was never retrieved". Log a fixed event name and put values in fields: `log.info("call_started", caller_name=...)`, not `log.info(f"call started for {name}")`.
- **Personal data in URL paths** (for example `/callers/<name>`). Query strings are removed, paths are not. If your routes do this, replace `event["request"]["url"]` with `event["transaction"]` (the route template) in `before_send`.
- **Explicit `sentry_sdk.set_tag()` / `set_context()` / `set_user()` calls** are sent as written.
- **Log-then-re-raise:** the issue is marked "handled" (the logging capture wins dedupe), even though the request returned 500. Keep this in mind if you alert on unhandled errors. Dedupe matches the same exception object, so `raise NewError() from e` creates a second event. And if `before_send` drops the logged event, the re-raised one is dropped too, because dedupe has already marked it.

## Traps to avoid

Run `python -m harness.pitfalls <name>` to see each one.

1. **`reserved_keys`**: once structlog fields go through `extra`, a field named `name`, `message`, `filename`, `module`, `process`, `args` and so on makes Python logging raise `KeyError: "Attempt to overwrite 'name' in LogRecord"`, and the log call fails. The recommended module renames these fields.
2. **`traceback_in_chain`**: if `format_exc_info`, `dict_tracebacks` or any `ExceptionRenderer` runs before `render_to_log_kwargs`, the exception is used up and Sentry gets no stack trace. Put traceback rendering only in the console `ProcessorFormatter`.
3. **`dict_tracebacks_locals`**: structlog's `dict_tracebacks` includes frame local variables by default (`structlog/tracebacks.py:49`, `SHOW_LOCALS = True`). That puts local variables (like a transcript) into your console and log pipeline. Use `ExceptionRenderer(ExceptionDictTransformer(show_locals=False))`, or `format_exc_info` if you prefer a traceback string.

Two more things to know in SDK 3.x:

- `LoggingIntegration` has to be added explicitly, and `event_level` defaults to `None`. Without `event_level=logging.ERROR`, `log.exception` creates a Sentry log but no issue.
- `capture_exception` is not needed for logged errors. With `exc_info` reaching stdlib, the logging integration creates the error with a full stack trace. Sentry's built-in dedupe drops the second copy when the same exception object is also raised.

## OpenTelemetry spans: a separate path that needs its own fix

If tracing comes from OpenTelemetry and reaches Sentry through `OTLPIntegration`, the spans do **not** go through any of the settings above. `sentry_sdk/integrations/otlp.py` (lines 76 to 99) attaches a plain OTLP exporter to your TracerProvider. `data_collection` and `before_send_span` are never applied to those spans.

We tested this with FastAPI and httpx OTel instrumentation ([`otel/`](otel/)), capturing exactly what would be sent to Sentry:

| | default | restrictive `data_collection` + `before_send_span` | with `otel/otel_redaction.py` |
|---|---|---|---|
| token / name in inbound URL query | in `http.url` / `url.query` | **still there** (`before_send_span` called 0 times) | `[Filtered]` |
| token / name in outbound httpx URL | in `http.url` / `url.full` | **still there** | `[Filtered]` |
| client IP | in `net.peer.ip` / `client.address` | **still there** | `[Filtered]` |
| request body, headers | not captured | not captured | not captured |

There are two ways to fix this:

- **In your OpenTelemetry Collector (one place for every app).** If you already run a Collector, point the integration at it with `OTLPIntegration(collector_url=...)` and forward to Sentry from there. One `transform` or `redaction` processor in the Collector then cleans spans from every app and environment, and for every other backend too. See the [OTLP integration docs](https://docs.sentry.io/platforms/python/integrations/otlp/).
- **In the app:** [`otel/otel_redaction.py`](otel/otel_redaction.py) is about 50 lines that hook the FastAPI and httpx instrumentation and remove query values and the client IP before export. Call `instrument(app)` where you instrument today. It also protects any other OTLP backend you export to.

Filter the client IP before export either way. Sentry most likely derives `user.geo.*` on spans from `client.address` before server-side scrubbing runs, so "Prevent Storing of IP Addresses" may still leave the location on spans.

Two notes:

- If you instrument httpx `AsyncClient`, the async hook must be `async def`. A plain function is silently ignored.
- Don't set the `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_*` environment variables unless you also sanitize them. Custom headers would then be exported.

Code that calls `span.set_attribute(...)` with a transcript or name bypasses all of this. Keep personal data out of custom span attributes.

To run: `cd otel && python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt && ./run_all.sh`

## Next.js dashboard: console breadcrumbs

In @sentry/nextjs 11.x, console calls are recorded as breadcrumbs by the `Console` integration, in the browser, Node and edge runtimes. The breadcrumb `message` is just text like `conversation loaded [object Object]`. The logged object itself is stored in `data.arguments`, so a scrubbing rule on `$breadcrumb.message` does not reach it.

Remove the integration in `instrumentation-client.ts`, `sentry.server.config.ts` and `sentry.edge.config.ts`. (11.27 flags `sentry.client.config` as deprecated, and it is not loaded under Turbopack.)

```js
Sentry.init({
  // ...
  integrations: (defaults) => defaults.filter((i) => i.name !== "Console"),
});
```

Console output only becomes Sentry Logs if you add `consoleLoggingIntegration()`. There is no `enableLogs` option in v11 (it was removed, see the [v11 migration guide](https://github.com/getsentry/sentry-javascript/blob/11.27.0/MIGRATION.md)).

Test: `cd nextjs && npm install && npm test`.

## Server-side scrubbing: still worth having

Server-side scrubbing is a good second layer, but by default it barely touches the places where the current JSON line ends up. The exception value (`$error.value`) gets no default scrubbing at all, and the error message (`$logentry.formatted`) only gets pattern replacements (emails, card numbers, JWTs and so on). That is why server-side scrubbing alone could not catch the JSON. The SDK allowlist is still needed.

Settings are in Organization Settings > Security & Privacy (or per project):

- **Data Scrubber and Use Default Scrubbers:** keep both on. Log attributes get the full defaults. The log message (body) only gets the pattern replacements: email, card, IBAN, SSN, Bearer tokens and JWTs.
- **Additional Sensitive Fields:** add your exact PII field names, for example `caller_name`, `caller_address`, `transcript`. This removes any field whose name contains the term and any value that contains it. It does not reach the error message, the exception value or the log message. Avoid short terms like `name`: they would also match keys like `logger.name` and values like "filename".
- **Prevent Storing of IP Addresses:** on. Sentry still derives the city and country, so for errors also add a rule: Remove, Anything, source `$user.geo.**`. For spans, filter the IP before export (see the OpenTelemetry section).
- **Advanced Data Scrubbing, Errors:** keep your regex rules. Consider widening the source to `$string`, which covers messages, exception values, breadcrumbs and extra, but not the request URL. Add `$breadcrumb.data.url` and `$http.headers.referer` for `token=` and JWTs. Preview rules on a real event with the event ID box first: a broad phone regex can match numeric IDs.
- **Built-in data types:** add Credit card numbers, US social security numbers and Auth in URLs on `$string` to extend them to exception values, which the defaults skip.
- **Logs:** rules target one attribute at a time. To scrub the log message itself, choose "message" in the Logs dataset (`$log.body`). `$string` and `**` cover attributes but not the log message.
- **Spans:** there is no Spans dataset in the UI. Under "Errors, Transactions, Attachments", add the `token=` and JWT rules with sources `attributes.'url.full'.value`, `attributes.'url.query'.value` and `attributes.'http.url'.value`. Plain `url.full` does not match. The event ID preview only takes error events, so send a test request and check the span's attributes in Explore > Traces. This is a backup to the OTel fix.

Rules only apply to data received after you save them.

## How to run

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m harness.run current
.venv/bin/python -m harness.run recommended
.venv/bin/python -m harness.report current recommended
```

With no `SENTRY_DSN` set, nothing leaves your machine: payloads are captured in memory and written to `out/`. Set `SENTRY_DSN` to a test project to also send them to Sentry.
