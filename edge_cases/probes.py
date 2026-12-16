"""usage: .venv/bin/python -m edge_cases.probes <case>"""
import asyncio
import logging
import sys
import threading
import warnings

import sentry_sdk
import structlog

from edge_cases.common import CAPTURED, events, leaks, logs, setup

case = sys.argv[1]
m = setup()
log = structlog.get_logger("app.probe")
P = "FAKEPII"


def boom():
    transcript_text = P + "-local"  # noqa: F841
    raise ValueError("plain message")


if case == "structlog_fields":
    structlog.contextvars.bind_contextvars(organization_id="org_1", caller_phone=P + "-ctxvar")
    b = log.bind(caller_name=P + "-bound", conversation_id="c1")
    b.info("call_started", address=P + "-addr", integration="tel")
    b.warning("call_warn", transcript=P + "-tx")
    try:
        boom()
    except ValueError:
        b.exception("call_failed", note=P + "-note", error_type="ValueError")
    b.error("err_no_exc", payload={"nested": P + "-nested"})
    leaks(case)
    for e in events():
        print("event extra keys:", sorted(e.get("extra", {})), "crumb data:", [c.get("data") for c in e.get("breadcrumbs", {}).get("values", [])], file=sys.stderr)

elif case == "positional":
    log.info("caller is %s", P + "-posarg")
    log.error("caller is %s", P + "-posarg-err")
    leaks(case)
    print("event logentry:", [e["logentry"] for e in events()], file=sys.stderr)
    print("log bodies:", [l["body"] for l in logs()], file=sys.stderr)

elif case == "foreign_logger":
    lib = logging.getLogger("somelib")
    lib.info("fetched caller %s", P + "-info-arg", extra={"caller": P + "-extra"})
    lib.info("dict args %(who)s", {"who": P + "-dictarg"})
    lib.error("failed for caller %s", P + "-err-arg", extra={"organization_id": "org_1"})
    leaks(case)
    for e in events():
        print("event logentry:", e["logentry"], file=sys.stderr)
        print("event breadcrumbs:", [(c.get("category"), c.get("message"), c.get("data")) for c in e.get("breadcrumbs", {}).get("values", [])], file=sys.stderr)
    for l in logs():
        print("log:", l["body"], sorted(l["attributes"]), file=sys.stderr)

elif case == "exc_variants":
    try:
        boom()
    except ValueError as exc:
        saved = exc
    log.error("exc_instance", exc_info=saved)  # outside except, instance
    log.exception("exception_outside_except")  # no active exception
    log.info("with_stack", stack_info=True)
    log.error("err_with_stack", stack_info=True)
    leaks(case)
    for e in events():
        ex = (e.get("exception") or {}).get("values") or []
        th = (e.get("threads") or {}).get("values") or []
        frames = [f for x in ex for f in x.get("stacktrace", {}).get("frames", [])] + [f for t in th for f in t.get("stacktrace", {}).get("frames", [])]
        print(f"event {e['logentry']['message']}: exc={[x['type'] for x in ex]} threads={len(th)} frames={len(frames)} any_vars={any('vars' in f for f in frames)}", file=sys.stderr)

elif case == "async_and_threads":
    async def main():
        await log.ainfo("async_info", caller=P + "-ainfo", organization_id="o1")
        alog = structlog.stdlib.AsyncBoundLogger(logging.getLogger("app.async"), processors=structlog.get_config()["processors"], context={}) if hasattr(structlog.stdlib, "AsyncBoundLogger") else None
        if alog:
            await alog.error("asyncbound_err", caller=P + "-asyncbound")

        async def task():
            log.error("in_task", caller=P + "-task", operation="t")
        await asyncio.create_task(task())

        async def failing():
            raise RuntimeError("task failed")
        asyncio.ensure_future(failing())
        await asyncio.sleep(0.05)

    asyncio.run(main())
    import gc; gc.collect()

    def worker():
        log.error("in_thread", caller=P + "-thread", operation="w")
    t = threading.Thread(target=worker); t.start(); t.join()
    leaks(case)
    for e in events():
        print("event:", e.get("logger"), e["logentry"]["formatted"][:80], sorted(e.get("extra", {})), file=sys.stderr)

elif case == "warnings":
    logging.captureWarnings(True)
    warnings.warn("value looked odd: " + P + "-warn")
    leaks(case)

elif case == "reserved":
    import logging as L
    names = sorted(m._RESERVED | {"taskName", "asctime", "message", "msg", "args", "stacklevel", "extra", "stack_info", "exc_info"})
    print("_RESERVED:", sorted(m._RESERVED), file=sys.stderr)
    for k in names:
        try:
            log.info("probe", **{k: "v"})
            res = "ok"
        except Exception as e:
            res = f"{type(e).__name__}: {e}"
        if res != "ok":
            print(f"  field {k!r}: {res}", file=sys.stderr)
    # dict-only names (contextvars) and collisions
    log.info("collide", name="a", name_="b")

elif case == "capture_api":
    sentry_sdk.set_extra("caller", P + "-set_extra")
    sentry_sdk.set_extra("organization_id", "org_1")
    sentry_sdk.set_context("call", {"caller": P + "-context"})
    sentry_sdk.set_tag("caller", P + "-tag")
    sentry_sdk.capture_message("plain message")
    try:
        boom()
    except ValueError:
        sentry_sdk.capture_exception()
    leaks(case)

elif case == "exception_values":
    import httpx
    import pydantic

    class Call(pydantic.BaseModel):
        duration: int
    try:
        Call(duration=P + "-pydantic-input")
    except pydantic.ValidationError:
        log.exception("validate_failed")
    req = httpx.Request("GET", "https://api.example.invalid/lookup?caller=" + P + "-q")
    resp = httpx.Response(404, request=req)
    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError:
        log.exception("lookup_failed")
    try:
        {}[P + "-dictkey"]
    except KeyError:
        log.exception("missing_key")
    leaks(case)
