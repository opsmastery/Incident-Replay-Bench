"""OpenHands baseline runner (IRB-311b): one OpenHands SDK agent against one MCP server.

This file runs in its own Python (3.12+, with ``openhands-sdk`` installed), started by the
``openhands`` adapter as ``python -I openhands_runner.py ...``. It imports nothing from
``replay_bench``, so the harness never imports the SDK and the SDK never needs the
harness. ``-I`` keeps this folder off ``sys.path``.

The agent gets no built-in tools: ``tools=[]`` (no terminal, file editor, browser or task
tracker) and ``include_default_tools=["FinishTool"]`` (only the tool that ends the turn).
Its only other tools come from the run's MCP server. Before the first model call the
runner compares the agent's tool list with the server's (``--allowed-tools-file``, written
by the adapter) and stops with exit code 3 if anything else is there.

Inputs come from the environment the adapter sets: ``IRB_MCP_URL``, ``IRB_PROMPT_FILE``
and ``IRB_OUTPUT_FILE``. The answer goes to the output file as
``{"final_text": ..., "usage": [...], "meta": {...}}``. ``--list-tools`` prints the tool
names as JSON and exits without calling a model.

``--max-budget-usd`` is the SDK's ``max_budget_per_run``: it is checked between steps, so a
run can pass it by one model call, and it counts only cost LiteLLM can price. The runner
refuses to start with a budget for a model LiteLLM has no price for.

Written against openhands-sdk 1.68.0. ``_ensure_agent_ready`` is a private method of
that release's ``LocalConversation``; it is the only way to see the tools before ``run``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

SERVER_NAME = "incident"
FINISH_TOOL = "finish"


def _args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="openhands_runner")
    p.add_argument("--model", required=True, help="LiteLLM model string")
    p.add_argument("--api-key-env", default="", help="environment variable holding the key")
    p.add_argument("--max-iterations", type=int, default=40)
    p.add_argument("--max-budget-usd", type=float, default=None, help="stop once spend reaches it")
    p.add_argument("--instructions-file", default="", help="text appended to the system prompt")
    p.add_argument(
        "--allowed-tools-file", default="", help="JSON list of the run server's tool names"
    )
    p.add_argument("--list-tools", action="store_true", help="print tool names and exit")
    return p.parse_args(argv)


def build(args: argparse.Namespace, workspace: Path) -> Any:
    """The conversation for one run: only the run server's tools and finish."""
    from openhands.sdk import LLM, Agent, AgentContext, Conversation
    from pydantic import SecretStr

    key = os.environ.get(args.api_key_env) if args.api_key_env else None
    llm = LLM(
        model=args.model,
        api_key=SecretStr(key) if key else None,
        usage_id="agent",
        log_completions_to_file=False,
    )
    instructions = (
        Path(args.instructions_file).read_text(encoding="utf-8") if args.instructions_file else None
    )
    agent = Agent(
        llm=llm,
        tools=[],
        include_default_tools=["FinishTool"],
        mcp_config={
            SERVER_NAME: {"url": os.environ["IRB_MCP_URL"], "transport": "streamable-http"}
        },
        agent_context=AgentContext(system_message_suffix=instructions) if instructions else None,
    )
    return Conversation(
        agent=agent,
        workspace=str(workspace),
        visualizer=None,
        max_iteration_per_run=args.max_iterations,
        max_budget_per_run=args.max_budget_usd,
    )


def priced(model: str) -> bool:
    """True when LiteLLM has a price for the model, so the SDK's budget check can work."""
    import litellm

    try:
        info = litellm.get_model_info(model)
    except Exception:  # noqa: BLE001 - LiteLLM raises its own types for unknown models
        return False
    return bool(info.get("input_cost_per_token") or info.get("output_cost_per_token"))


def stop_code(conversation: Any) -> str | None:
    """The code of the last run-limit or error event (MaxBudgetReached, say), if any."""
    code = None
    for event in conversation.state.events:
        if type(event).__name__ == "ConversationErrorEvent":
            code = getattr(event, "code", None)
    return code


def tool_names(conversation: Any) -> list[str]:
    conversation._ensure_agent_ready()
    return sorted(conversation.agent.tools_map)


def final_text(conversation: Any) -> str | None:
    """The finish tool's message, else the agent's last plain message."""
    from openhands.sdk.event import ActionEvent, MessageEvent
    from openhands.sdk.tool.builtins import FinishAction

    text = None
    for event in conversation.state.events:
        if isinstance(event, ActionEvent) and isinstance(event.action, FinishAction):
            text = event.action.message
        elif isinstance(event, MessageEvent) and event.source == "agent":
            parts = [getattr(c, "text", "") for c in event.llm_message.content]
            text = "\n".join(p for p in parts if p) or text
    return text


def usage(conversation: Any) -> list[dict[str, Any]]:
    """One entry per LLM (sorted by usage id), cached tokens moved out of input."""
    out = []
    stats = conversation.conversation_stats.usage_to_metrics
    for usage_id in sorted(stats):
        m = stats[usage_id]
        t = m.accumulated_token_usage
        if t is None or not (t.prompt_tokens or t.completion_tokens):
            continue
        read, write = t.cache_read_tokens or 0, t.cache_write_tokens or 0
        cost = float(m.accumulated_cost or 0)
        out.append(
            {
                "model": m.model_name or t.model or usage_id,
                "input_tokens": max((t.prompt_tokens or 0) - read - write, 0),
                "output_tokens": t.completion_tokens or 0,
                "cache_read_tokens": read,
                "cache_write_tokens": write,
                "cost_usd": cost if cost > 0 else None,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    workspace = Path.cwd() / "workspace"
    conversation = build(args, workspace)
    names = tool_names(conversation)
    if args.list_tools:
        print(json.dumps(names))
        return 0
    allowed = {FINISH_TOOL}
    if args.allowed_tools_file:
        allowed |= set(json.loads(Path(args.allowed_tools_file).read_text(encoding="utf-8")))
    extra = sorted(set(names) - allowed)
    if extra or FINISH_TOOL not in names or not args.allowed_tools_file:
        print(f"refusing to run: unexpected tools {extra or names}", file=sys.stderr)
        return 3
    if args.max_budget_usd is not None and not priced(args.model):
        print(
            f"refusing to run: no LiteLLM price for {args.model}, so max_budget_usd can't apply",
            file=sys.stderr,
        )
        return 3
    page = Path(os.environ["IRB_PROMPT_FILE"]).read_text(encoding="utf-8")
    conversation.send_message(page)
    conversation.run()
    status = getattr(conversation.state.execution_status, "value", None)
    answer = {
        "final_text": final_text(conversation),
        "usage": usage(conversation),
        "meta": {
            "openhands_status": status,
            "stop_code": stop_code(conversation),
            "tools": len(names),
        },
    }
    Path(os.environ["IRB_OUTPUT_FILE"]).write_text(json.dumps(answer), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
