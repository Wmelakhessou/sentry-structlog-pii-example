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
| `log.error(..., exc_info=True)` and `log.warning(..., exc_info=True)` lose the stack trace, because `format_exc_info` turns it into text inside the JSON | `exc_info` reaches Sentry, so every error has a full stack trace |
| Warnings with an exception store the full traceback text in the log body | The log body is just the event name |
| Helpers have to parse JSON and rewrite the message, the formatted line and the params | No parsing |

The SDK code behind this (sentry-sdk 3.1.0):

- `sentry_sdk/integrations/logging.py:250`: `_extra_from_record` reads stdlib `extra`. It is used for error extra (`:343`), breadcrumb data (`:380`) and log attributes (`:416`). Keys starting with `_` are skipped.
- `logging.py:292`: `exc_info` on the record becomes a full exception with stack trace.
- `structlog/stdlib.py:978`: `render_to_log_kwargs` passes the event as the message, the fields as `extra`, and `exc_info` / `stack_info` / `stacklevel` as real arguments.
- `structlog/stdlib.py:1145`: `ProcessorFormatter` copies the record before it clears `exc_info` for console output. Sentry still sees the exception.

## The recommended module

[`recommended/sentry_logging.py`](recommended/sentry_logging.py) is about 110 lines including comments. Call `setup()` once at startup, after your OpenTelemetry TracerProvider is set up.

What it does:

1. **structlog chain** ends with `render_to_log_kwargs`. There is no traceback processor in this chain (see the traps section below).
2. **Console output** uses `structlog.stdlib.ProcessorFormatter`, so console JSON still has every field and the traceback (without frame locals).
3. **One allowlist** (`_allow`), used by `before_send` (error extra), `before_send_log` (log attributes) and `before_breadcrumb` (log breadcrumb data). It keeps:
   - the business fields `organization_id`, `conversation_id`, `integration`, `operation`, `error_type`
   - the SDK's own attributes (`sentry.*`, `code.*`, `logger.*`, `thread.*`, `process.*`, `server.*`, `os.*`)

   Everything else is dropped. Edit `SAFE_FIELDS` to change what is kept.
4. **Reserved field names are renamed** (`name` becomes `name_`, and so on), so a log call with a field like `name=` doesn't crash.
5. **Noisy library loggers are quieted:**
   - `httpx` and `httpcore` log every request URL, query string included, at INFO. They are raised to WARNING.
   - `uvicorn.access` (client IP plus path and query) is excluded from Sentry Logs.
6. **`data_collection`** turns off what SDK 3.x collects by default: request bodies, stack frame variables, user IP and identity, cookies, URL query strings, AI prompts and responses, MCP inputs and outputs, GraphQL documents, DB query data and queue payloads.

Change the allowlist and `data_collection` to fit your data. Everything else should not need changes.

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
| Errors searchable by `organization_id`, `conversation_id`, `operation`, `error_type` | no | yes |
| Console JSON has every field and the traceback | yes | yes (no frame locals) |

We also sent both variants to a real Sentry project, with default server settings. The stored data matched the table above.

## Traps to avoid

Run `python -m harness.pitfalls <name>` to see each one.

1. **`reserved_keys`**: once structlog fields go through `extra`, a field named `name`, `message`, `filename`, `module`, `process`, `args` and so on makes Python logging raise `KeyError: "Attempt to overwrite 'name' in LogRecord"`, and the log call fails. The recommended module renames these fields.
2. **`traceback_in_chain`**: if `format_exc_info`, `dict_tracebacks` or any `ExceptionRenderer` runs before `render_to_log_kwargs`, the exception is used up and Sentry gets no stack trace. Put traceback rendering only in the console `ProcessorFormatter`.
3. **`dict_tracebacks_locals`**: structlog's `dict_tracebacks` includes frame local variables by default (`structlog/tracebacks.py:49`, `SHOW_LOCALS = True`). That puts local variables (like a transcript) into your console and log pipeline. Use `ExceptionRenderer(ExceptionDictTransformer(show_locals=False))`, or `format_exc_info` if you prefer a traceback string.

Two more things to know in SDK 3.x:

- `LoggingIntegration` has to be added explicitly, and `event_level` defaults to `None`. Without `event_level=logging.ERROR`, `log.exception` creates a Sentry log but no issue.
- `capture_exception` is not needed for logged errors. With `exc_info` reaching stdlib, the logging integration creates the error with a full stack trace. Sentry's built-in dedupe drops the second copy when the same exception is also raised.

## Next.js dashboard: console breadcrumbs

In @sentry/nextjs 11.x, console calls are recorded as breadcrumbs by the `Console` integration, on both the browser and the server. The breadcrumb `message` is just text like `conversation loaded [object Object]`. The logged object itself is stored in `data.arguments`, so a scrubbing rule on `$breadcrumb.message` does not reach it.

Remove the integration in both `sentry.client.config` and `sentry.server.config`:

```js
Sentry.init({
  // ...
  integrations: (defaults) => defaults.filter((i) => i.name !== "Console"),
});
```

Console output only becomes Sentry Logs if you add `consoleLoggingIntegration`. `enableLogs: true` alone does not do it.

Test: `cd nextjs && npm install && npm test`.

## Server-side scrubbing: still worth having

Keep your Advanced Data Scrubbing rules as a second layer:

- **Errors:** your regex rules on `$message`, `$error.value` and `$breadcrumb.message`. Add `$breadcrumb.data.url` for `token=` and JWTs. The SDK already filters `token` query keys and drops query strings with the settings above, so this is a backup.
- **Logs:** rules target individual log attributes. A rule on `message` does not scrub other attributes, so add rules for any attribute that can carry free text.
- **Organization setting:** "Prevent Storing of IP Addresses", if you don't want any IP-derived data stored.

## How to run

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m harness.run current
.venv/bin/python -m harness.run recommended
.venv/bin/python -m harness.report current recommended
```

With no `SENTRY_DSN` set, nothing leaves your machine: payloads are captured in memory and written to `out/`. Set `SENTRY_DSN` to a test project to also send them to Sentry.
