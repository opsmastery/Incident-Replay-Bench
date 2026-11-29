"""A tiny scripted agent for trying the harness without an API key.

It is a naive baseline, not a real agent: it lists the changes made so far and blames the
most recent one on a service the page mentions (or, failing that, the most recent change
of all), citing the ``list_changes`` call as its evidence. It never reads files: like any
agent under test, it sees only the page and the MCP tools.

    bench run --pack example-checkout-latency --agent mcp-command \
        --config examples/scripted-run.yaml --runs 3

The run config starts it as ``python -m replay_bench.scripted_agent {mcp_url}``; the page
is in ``IRB_PROMPT_FILE``. It reports zero-token usage under the model name
``scripted-example`` (priced at 0 in the example config) so its cost is a known $0.
Needs the ``mcp`` extra. Not imported by the harness.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import mcp

MODEL = "scripted-example"  # no model is called; priced at 0 in examples/scripted-run.yaml


def _payload(result) -> dict:
    if result.structured_content is not None:
        return result.structured_content
    text = "".join(c.text for c in result.content if getattr(c, "text", None))
    return json.loads(text) if text else {}


async def investigate(url: str, page: str) -> str | None:
    """List the changes, blame one and submit; returns the blamed component."""
    async with mcp.Client(url) as client:
        found = _payload(await client.call_tool("list_changes", {}))
        changes = found.get("changes") or []
        if not changes:
            return None
        on_paged = [c for c in changes if c.get("service") and c["service"].lower() in page]
        suspect = (on_paged or changes)[-1]  # oldest first, so the last is the most recent
        component = suspect.get("service") or "unknown"
        diagnosis = {
            "summary": f"The most recent change to {component} caused the incident.",
            "root_causes": [
                {
                    "component": component,
                    "failure_mode": suspect.get("description") or "recent change",
                    "confidence": 0.5,
                }
            ],
            "evidence": [
                {
                    "claim": f"{component} changed shortly before the page",
                    "tool_call_ids": [found["call_id"]] if found.get("call_id") else [],
                }
            ],
        }
        await client.call_tool("submit_diagnosis", diagnosis)
    return component


def main(url: str) -> None:
    with open(os.environ["IRB_PROMPT_FILE"], encoding="utf-8") as f:
        page = f.read().lower()
    component = asyncio.run(investigate(url, page))
    out = os.environ.get("IRB_OUTPUT_FILE")
    if out:
        usage = [{"model": MODEL, "input_tokens": 0, "output_tokens": 0}]
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"usage": usage}, f)
    print(f"blamed {component}" if component else "no changes to blame; gave up")


if __name__ == "__main__":
    main(sys.argv[1])
