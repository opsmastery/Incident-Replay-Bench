"""Harness card: what a run was, written next to its transcript (IRB-306).

A score is only comparable with another score run under the same conditions. The card
records those conditions for one run: harness and pack versions, a fingerprint of the
agent-visible pack files, the agent (model, prompt hash, temperature, adapter version, as
the adapter describes itself), the tool set the agent was offered (names plus a hash of
their schemas), limits, latency, approval script, prices and the seed.

Two runs with equal cards except ``run`` and ``seed`` ran under the same conditions. The
card holds no wall-clock time, so it is itself deterministic (invariant 4).

The pack fingerprint never opens ``truth.yaml`` (invariant 1: ``bench run`` is
truth-free); the truth's version is tracked by the pack's git history and canary.
"""

from __future__ import annotations

import hashlib
import json
import platform
from pathlib import Path
from typing import Any

import yaml

from . import PACK_SPEC_VERSION, __version__
from .pack import TRUTH, Pack
from .transcript import TRANSCRIPT_VERSION

CARD_VERSION = 1
CARD_FILE = "harness-card.yaml"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack_fingerprint(root: str | Path) -> dict[str, Any]:
    """sha256 of every agent-visible pack file, and one digest over all of them.

    ``truth.yaml`` is skipped by name before anything is read. Hidden files are skipped.
    """
    root = Path(root)
    files = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if (
            not p.is_file()
            or p.name.casefold() == TRUTH
            or any(s.startswith(".") for s in rel.parts)
        ):
            continue
        files[rel.as_posix()] = _sha256(p.read_bytes())
    digest = _sha256(json.dumps(files, sort_keys=True).encode())
    return {"sha256": digest, "files": len(files)}


def tools_fingerprint(tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Tool names, and a hash over names, descriptions and input schemas: a changed tool
    description is a changed benchmark."""
    canonical = sorted(
        (
            {
                "name": t["name"],
                "description": t.get("description") or "",
                "input_schema": t.get("input_schema") or {},
            }
            for t in tools
        ),
        key=lambda t: t["name"],
    )
    return {
        "names": [t["name"] for t in canonical],
        "sha256": _sha256(json.dumps(canonical, sort_keys=True).encode()),
    }


async def list_offered_tools(endpoint: Any) -> list[dict[str, Any]]:
    """The tools an MCP endpoint offers, as plain dicts (follows pagination)."""
    out: list[dict[str, Any]] = []
    async with endpoint.client() as client:
        cursor = None
        while True:
            page = await client.list_tools(cursor=cursor)
            out += [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "input_schema": t.input_schema,
                }
                for t in page.tools
            ]
            cursor = page.next_cursor
            if not cursor:
                return out


def build_card(
    pack: Pack,
    agent: dict[str, Any],
    tools: list[dict[str, Any]],
    settings: Any,
    run: int,
    seed: int,
    latency: dict[str, Any],
) -> dict[str, Any]:
    """The card for one run. ``settings`` is a :class:`~replay_bench.runs.RunSettings`."""
    limits = settings.limits
    return {
        "card_version": CARD_VERSION,
        "run": run,
        "seed": seed,
        "harness": {
            "version": __version__,
            "pack_spec_version": PACK_SPEC_VERSION,
            "transcript_version": TRANSCRIPT_VERSION,
            "python": platform.python_version(),
        },
        "pack": {
            "id": pack.id,
            "spec_version": str(pack.manifest.get("spec_version", "")),
            "novelty": pack.manifest.get("novelty"),
            "start_offset_minutes": (
                settings.start_offset_minutes
                if settings.start_offset_minutes is not None
                else pack.manifest.get("start_offset_minutes", 0)
            ),
            **pack_fingerprint(pack.path),
        },
        "agent": dict(agent),
        "tools": tools_fingerprint(tools),
        "limits": {
            "wall_seconds": limits.wall_seconds,
            "max_tool_calls": limits.max_tool_calls,
            "max_sim_minutes": limits.max_sim_minutes,
        },
        "latency": latency,
        "approvals": settings.approvals.describe(),
        "pricing": {name: vars(price) for name, price in sorted(settings.prices.models.items())},
    }


def write_card(folder: Path, card: dict[str, Any]) -> Path:
    path = Path(folder) / CARD_FILE
    path.write_text(
        yaml.safe_dump(card, sort_keys=True, default_flow_style=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path
