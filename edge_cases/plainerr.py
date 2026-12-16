import logging
import structlog
from edge_cases.common import events, leaks, setup
setup()
structlog.get_logger("app").error("plain_error", operation="x")
logging.getLogger("lib").error("plain stdlib error")
leaks("plainerr")
for e in events():
    print(e["logentry"]["message"], "threads" in e, [len(t["stacktrace"]["frames"]) for t in e.get("threads", {}).get("values", [])])
