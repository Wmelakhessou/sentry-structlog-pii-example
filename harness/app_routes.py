"""The same FastAPI routes for "current" and "recommended". Only logging setup differs.

PII markers (all fake, so we can grep for them in what the SDK sends):
  PII-NAME      caller name in a log field
  PII-ADDR      street address in a log field
  PII-TX-LOG    transcript text in a log field
  PII-TX-LOCAL  transcript text held in a local variable when an error happens
  PII-TX-BODY   transcript text in a POST body
  PII-TOKEN     token in an outbound URL query string
  PII-QNAME     caller name in an outbound URL query string
"""

import httpx
import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from harness import fixtures as fx

log = structlog.get_logger("app.calls")
app = FastAPI()
PORT = {"value": 0}


def _bind():
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        organization_id="org_123", conversation_id="conv_456"
    )


@app.get("/ping")
async def ping():
    return {"ok": True}


@app.get("/a-info")
async def info_log():
    _bind()
    log.info(
        "call_started",
        caller_name=fx.NAME,
        caller_address=fx.ADDR,
        transcript=fx.TX_LOG,
        integration="telephony",
        operation="inbound_call",
    )
    return {"ok": True}


@app.get("/b-handled-exception")
async def handled_exception():
    _bind()
    transcript_text = fx.TX_LOCAL  # noqa: F841
    try:
        1 / 0
    except ZeroDivisionError:
        log.exception(
            "score_failed",
            operation="score_call",
            error_type="ZeroDivisionError",
            caller_name=fx.NAME,
        )
    return JSONResponse({"ok": False}, status_code=500)


@app.post("/c-body-then-raise")
async def body_then_raise(request: Request):
    _bind()
    payload = await request.json()  # noqa: F841
    raise RuntimeError("could not process call payload")


@app.get("/d-outbound-then-raise")
async def outbound_then_raise():
    _bind()
    async with httpx.AsyncClient() as client:
        await client.get(
            f"http://127.0.0.1:{PORT['value']}/ping",
            params={"token": fx.TOKEN, "caller": fx.QNAME},
        )
    raise ValueError("downstream step failed")


@app.get("/e-warning-with-exception")
async def warning_with_exception():
    _bind()
    transcript_text = fx.TX_LOCAL  # noqa: F841
    try:
        {}["missing"]
    except KeyError:
        log.warning(
            "retrying_call", exc_info=True, caller_name=fx.NAME
        )
    return {"ok": True}


@app.get("/f-log-exception-then-reraise")
async def log_then_reraise():
    _bind()
    try:
        int("not-a-number")
    except ValueError:
        log.exception("parse_failed", operation="parse", error_type="ValueError")
        raise


@app.get("/g-error-with-exc-info")
async def error_with_exc_info():
    _bind()
    transcript_text = fx.TX_LOCAL  # noqa: F841
    try:
        [][1]
    except IndexError:
        log.error("lookup_failed", exc_info=True, operation="lookup", error_type="IndexError")
    return JSONResponse({"ok": False}, status_code=500)
