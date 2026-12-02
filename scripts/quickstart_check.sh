#!/usr/bin/env bash
# Clean-machine quickstart check: run the README quickstart from a fresh checkout and fail
# if it breaks or takes longer than 15 minutes. CI runs this on every build; run it
# yourself from a fresh clone with uv installed.
set -euo pipefail

start=$(date +%s)
out=$(mktemp -d)

uv venv
# shellcheck disable=SC1091
source .venv/bin/activate
uv pip install -e ".[dev,telemetry,mcp]"
bench pack validate packs/example-checkout-latency
bench pack info packs/example-checkout-latency
bench run --pack example-checkout-latency --agent mcp-command \
    --config examples/scripted-run.yaml --runs 3 --out "$out"
bench score "$out"/*/
bench compare "$out"/*/ --html "$out/report.html"
test -s "$out/report.html"

elapsed=$(( $(date +%s) - start ))
echo "quickstart finished in ${elapsed}s"
if [ "$elapsed" -gt 900 ]; then
    echo "FAIL  the quickstart took longer than 15 minutes"
    exit 1
fi
