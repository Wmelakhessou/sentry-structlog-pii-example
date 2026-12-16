"""Print a marker x mode matrix from results/*.json."""
import glob
import json
import os

os.chdir(os.path.dirname(os.path.abspath(__file__)))
order = ["a", "b", "c0", "c", "d", "e", "f", "g"]
files = sorted(glob.glob("results/*.json"), key=lambda p: (("stable" in p), order.index(os.path.basename(p).split("-")[0].replace(".json", ""))))
rows = []
for f in files:
    r = json.load(open(f))
    tag = os.path.basename(f)[:-5]
    span_hits = {m: sorted({h.split("-> ")[1].split(" = ")[0] for h in hits}) for m, hits in r["markers_in_otlp_spans"].items()}
    err_hits = {m: hits for m, hits in r["markers_in_error_events"].items() if hits}
    rows.append((tag, r["before_send_span_calls"], span_hits, err_hits, r["otlp_span_count"]))

markers = list(rows[0][2])
print("\nMARKER -> span attribute(s) carrying it in the OTLP payload sent to the Sentry endpoint ('-' = absent)")
for tag, bss, span_hits, err_hits, n in rows:
    print(f"\n[{tag}]  spans exported={n}  before_send_span calls={bss}")
    for m in markers:
        print(f"   {m:18s} {', '.join(span_hits[m]) or '-'}")
    if err_hits:
        print("   (Sentry error event for /boom:)", "; ".join(h for v in err_hits.values() for h in v))
    else:
        print("   (Sentry error event for /boom: no marker present)")
