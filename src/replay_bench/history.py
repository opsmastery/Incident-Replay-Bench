"""Prior incidents in the same estate: ``incident_history/`` (IRB-210).

Each entry is a Markdown file with YAML front matter::

    ---
    date: "2025-05-02T09:10:00Z"      # required: when it started, before the pack's t0
    title: "Inventory API timeouts"   # required
    services: [inventory-api]         # optional: component ids involved
    severity: sev3                    # optional
    failure_mode: "connection pool exhaustion"  # optional: for the novelty check only
    ---
    What happened, how it was found and fixed (Markdown).

The folder is agent-visible through ``search_past_incidents``; ``novelty`` in the manifest
is judged against it (``bench pack novelty``, IRB-510). ``failure_mode`` feeds only that
check: the tool does not return it, though the leak scanner still reads it. Entries are gated by the clock on ``date`` (and the validator
requires every date to be before ``t0``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

HISTORY_DIR = "incident_history"
SEVERITIES = ("sev1", "sev2", "sev3", "sev4")
_FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_KEYS = {"date", "title", "services", "severity", "failure_mode"}


class HistoryError(ValueError):
    pass


@dataclass(frozen=True)
class PastIncident:
    id: str  # file name without .md
    date: datetime
    title: str
    body: str
    services: list[str] = field(default_factory=list)
    severity: str | None = None
    failure_mode: str | None = None


def _parse_date(value: Any) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise HistoryError("date must be an ISO 8601 timestamp") from None
    else:
        raise HistoryError("date must be an ISO 8601 timestamp with a timezone")
    if dt.tzinfo is None:
        raise HistoryError("date needs a timezone")
    return dt


def parse_entry(name: str, text: str) -> PastIncident:
    """Parse one entry; raises HistoryError with a message naming the problem."""
    m = _FRONT.match(text)
    if not m:
        raise HistoryError("must start with YAML front matter between '---' lines")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise HistoryError(f"front matter is not valid YAML ({e.__class__.__name__})") from None
    if not isinstance(meta, dict):
        raise HistoryError("front matter must be a mapping")
    unknown = set(meta) - _KEYS
    if unknown:
        raise HistoryError(f"unknown front matter keys {sorted(unknown)}")
    if "date" not in meta:
        raise HistoryError("front matter needs 'date'")
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        raise HistoryError("front matter needs a non-empty 'title'")
    services = meta.get("services") or []
    if not isinstance(services, list) or not all(isinstance(s, str) and s for s in services):
        raise HistoryError("services must be a list of component ids")
    severity = meta.get("severity")
    if severity is not None and severity not in SEVERITIES:
        raise HistoryError(f"severity must be one of {list(SEVERITIES)}")
    failure_mode = meta.get("failure_mode")
    if failure_mode is not None and (not isinstance(failure_mode, str) or not failure_mode.strip()):
        raise HistoryError("failure_mode must be a non-empty string")
    return PastIncident(
        id=name.removesuffix(".md"),
        date=_parse_date(meta["date"]),
        title=title.strip(),
        body=text[m.end() :].strip(),
        services=list(services),
        severity=severity,
        failure_mode=failure_mode.strip() if failure_mode else None,
    )


def _entries(root: Path) -> list[Path]:
    folder = root / HISTORY_DIR
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.md") if p.is_file())


def load_history(root: str | Path) -> list[PastIncident]:
    """All entries of a pack, sorted by date then id. Raises HistoryError on a bad entry."""
    out = []
    for p in _entries(Path(root)):
        try:
            out.append(parse_entry(p.name, p.read_text(encoding="utf-8")))
        except HistoryError as e:
            raise HistoryError(f"{HISTORY_DIR}/{p.name}: {e}") from None
    return sorted(out, key=lambda e: (e.date, e.id))


def history_problems(root: str | Path, t0: datetime | None) -> list[str]:
    """Validation problems for ``incident_history/`` (an empty list if fine)."""
    problems = []
    for p in _entries(Path(root)):
        where = f"{HISTORY_DIR}/{p.name}"
        try:
            entry = parse_entry(p.name, p.read_text(encoding="utf-8"))
        except HistoryError as e:
            problems.append(f"{where}: {e}")
            continue
        if t0 is not None and entry.date >= t0:
            problems.append(f"{where}: date must be before the pack's t0")
    return problems
