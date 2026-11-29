"""Seal truth.yaml away from an agent-facing process (IRB-206, invariant 1).

:func:`seal_truth` installs a Python audit hook that refuses to open any file named
``truth.yaml``, whether through ``open()``, ``io.open``, ``os.open``, ``Path.read_text`` or a
symlink with another name. Audit hooks cannot be removed, so call it only in a process
whose whole job is serving an agent (``bench serve``), after loading the pack with
:func:`replay_bench.pack.load_pack_for_agent`.

This is a guard against harness bugs, not a sandbox: the agent never runs code inside the
server process, and the tools only read pack files they know about.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from .pack import TRUTH

_SEALED = False


class TruthSealedError(PermissionError):
    """Something in an agent-facing process tried to open truth.yaml."""


def _is_truth(path: Any) -> bool:
    if isinstance(path, int):  # an already-open file descriptor
        return False
    try:
        raw = os.fsdecode(path)
    except TypeError:
        return False
    # Case-insensitive: macOS and Windows file systems open TRUTH.YAML as truth.yaml.
    if os.path.basename(raw).casefold() == TRUTH:
        return True
    try:
        return os.path.basename(os.path.realpath(raw)).casefold() == TRUTH
    except (OSError, ValueError):
        return False


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event == "open" and args and _is_truth(args[0]):
        raise TruthSealedError(f"{TRUTH} is sealed in this process: {os.fsdecode(args[0])}")


def seal_truth() -> None:
    """Refuse every attempt to open truth.yaml in this process from now on. Idempotent."""
    global _SEALED
    if not _SEALED:
        sys.addaudithook(_hook)
        _SEALED = True


def is_sealed() -> bool:
    return _SEALED
