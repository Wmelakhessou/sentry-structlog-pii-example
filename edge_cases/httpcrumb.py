import httpx
import structlog

from edge_cases.common import events, leaks, setup

setup()
log = structlog.get_logger("app")
c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
c.get("https://api.example.invalid/lookup/FAKEPII-pathseg", params={"caller": "FAKEPII-q", "token": "FAKEPII-t"})
log.error("after_http", operation="x")
leaks("httpcrumb")
print([c for c in events()[0]["breadcrumbs"]["values"]])
