#!/bin/sh
# Runs every mode in its own process, old (default) and stable HTTP semconv.
cd "$(dirname "$0")"
rm -rf results
for m in a b c0 c d e f g; do .venv/bin/python run.py $m 2>/dev/null | grep -v '^\[sentry\]'; done
for m in a b c d f g; do OTEL_SEMCONV_STABILITY_OPT_IN=http .venv/bin/python run.py $m 2>/dev/null | grep -v '^\[sentry\]'; done
.venv/bin/python summarize.py
