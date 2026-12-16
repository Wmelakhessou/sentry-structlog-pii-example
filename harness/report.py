"""Compare captured payloads across variants.

usage: python -m harness.report current recommended
"""

import json
import sys

MARKERS = {
    "PII-NAME": "caller name (log field)",
    "PII-ADDR": "address (log field)",
    "PII-TX-LOG": "transcript (log field)",
    "PII-TX-LOCAL": "transcript (frame local)",
    "PII-TX-BODY": "transcript (request body)",
    "PII-TOKEN": "token (outbound URL)",
    "PII-QNAME": "name (outbound URL query)",
}


def walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def area(item_type, path):
    """Map a JSON path to a human area name."""
    if item_type == "log":
        if ".body" in path:
            return "log body"
        if ".attributes." in path:
            key = path.split(".attributes.", 1)[1].split(".value")[0]
            return f"log attr `{key}`"
        return "log other"
    if path.startswith("logentry"):
        return "event logentry"
    if path.startswith("extra"):
        return "event extra"
    if path.startswith("request"):
        return "event request." + path.split(".")[1].split("[")[0]
    if path.startswith("breadcrumbs"):
        return "breadcrumb " + ("data" if ".data" in path else "message")
    if ".vars" in path:
        return "stack frame vars"
    if path.startswith("exception"):
        return "exception value"
    return path.split(".")[0]


def find(variant):
    data = json.load(open(f"out/{variant}.json"))
    hits = {m: set() for m in MARKERS}
    for ty, payload in data:
        for path, val in walk(payload):
            if not isinstance(val, str):
                continue
            for m in MARKERS:
                if m in val:
                    hits[m].add(area(ty, path))
    return data, hits


def checks(variant, data):
    events = [p for t, p in data if t == "event"]
    logs = [it for t, p in data if t == "log" for it in p["items"]]
    print(f"\n### {variant}: {len(events)} events, {len(logs)} logs")
    for e in events:
        ex = (e.get("exception") or {}).get("values") or []
        desc = [
            f"{x['type']} frames={len((x.get('stacktrace') or {}).get('frames', []))}"
            for x in ex
        ]
        msg = (e.get("logentry") or {}).get("formatted") or (e.get("logentry") or {}).get("message")
        print(
            f"- event logger={e.get('logger')} level={e.get('level')} "
            f"exc={desc or 'none'} mechanism={[x.get('mechanism', {}).get('type') for x in ex]}"
        )
        if msg:
            print(f"    logentry: {msg[:140]}")
        print(f"    extra keys: {sorted((e.get('extra') or {}).keys())}")
        req = e.get("request") or {}
        print(f"    request keys: {sorted(req.keys())} data={str(req.get('data'))[:80]}")
    for lg in logs:
        print(f"- log [{lg['level']}] {lg['logger_name'] if 'logger_name' in lg else lg['attributes'].get('logger.name', {}).get('value')}: {lg['body'][:110]}")
        print(f"    attrs: {sorted(lg['attributes'].keys())}")


if __name__ == "__main__":
    variants = sys.argv[1:]
    results = {v: find(v) for v in variants}
    print("| PII item | " + " | ".join(variants) + " |")
    print("|---|" + "---|" * len(variants))
    for m, label in MARKERS.items():
        cells = []
        for v in variants:
            h = results[v][1][m]
            cells.append("**present**: " + ", ".join(sorted(h)) if h else "absent")
        print(f"| {label} | " + " | ".join(cells) + " |")
    for v in variants:
        checks(v, results[v][0])
