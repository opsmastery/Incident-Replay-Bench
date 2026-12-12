"""Trace queries over a pack's spans (IRB-106).

Three reads, shaped like a Tempo / Jaeger API so agents recognise them:

- :func:`get_trace`: every span of one trace that has finished by ``clock.now``
- :func:`search_traces`: trace summaries matching service, operation, status, minimum
  duration and span attributes, newest first
- :func:`slowest_spans`: the slowest spans in a window

Spans are gated on ``end_time`` (a span is not visible until it has finished), so a trace
can be partly visible: its children may have ended while the root is still in flight.
Nothing here reports that hidden spans exist. All filters are bound SQL parameters.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .store import (
    MAX_ROWS,
    Filter,
    TelemetryStore,
    column_at_least,
    column_equals,
    column_in,
    label_compare,
)

MAX_TRACES = 100
MAX_SPANS = 1_000
STATUSES = {"ok", "error", "unset"}
_TRACE_ID = re.compile(r"[0-9a-f]{32}")


class TraceQueryError(ValueError):
    """Invalid trace query arguments."""


def _capped(limit: int, cap: int) -> int:
    """``limit``, or ``cap`` when it asks for more (the result then says ``capped_at``)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise TraceQueryError("limit must be a positive integer")
    return min(limit, cap)


def _with_cap(out: dict[str, Any], limit: int, cap: int) -> dict[str, Any]:
    if limit > cap:
        out["capped_at"] = cap
    return out


def _span_filters(
    service: str | None,
    operation: str | None,
    status: str | None,
    min_duration_ms: float | None,
    attributes: dict[str, str] | None,
) -> list[Filter]:
    fs: list[Filter] = []
    if service is not None:
        fs.append(column_equals("service", service))
    if operation is not None:
        fs.append(column_equals("name", operation))
    if status is not None:
        if status not in STATUSES:
            raise TraceQueryError(f"status must be one of {sorted(STATUSES)}")
        fs.append(column_equals("status_code", status))
    if min_duration_ms is not None:
        if min_duration_ms < 0:
            raise TraceQueryError("min_duration_ms must not be negative")
        fs.append(column_at_least("duration_ms", float(min_duration_ms)))
    for key, value in sorted((attributes or {}).items()):
        fs.append(label_compare("attributes", key, value))
    return fs


def _by_start(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(spans, key=lambda s: (s["start_time"], s["end_time"], s["span_id"]))


def get_trace(store: TelemetryStore, trace_id: str) -> dict[str, Any]:
    """All finished spans of ``trace_id``, ordered by start time.

    Returns ``{"trace_id", "spans": [...], "span_count"}``; ``spans`` is empty when no span
    of the trace has finished yet (or the id is unknown); the two cases look the same.
    """
    trace_id = trace_id.strip().lower()
    if not _TRACE_ID.fullmatch(trace_id):
        raise TraceQueryError("trace_id must be 32 hex characters")
    spans = _by_start(store.spans([column_equals("trace_id", trace_id)], limit=MAX_SPANS))
    return {"trace_id": trace_id, "span_count": len(spans), "spans": spans}


def _summary(trace_id: str, spans: list[dict[str, Any]]) -> dict[str, Any]:
    spans = _by_start(spans)
    roots = [s for s in spans if s["parent_span_id"] is None]
    root = roots[0] if roots else spans[0]
    start = min(s["start_time"] for s in spans)
    end = max(s["end_time"] for s in spans)
    return {
        "trace_id": trace_id,
        "root_service": root["service"],
        "root_name": root["name"],
        "root_visible": bool(roots),
        "start_time": start,
        "duration_ms": (end - start).total_seconds() * 1000,
        "span_count": len(spans),
        "error_count": sum(1 for s in spans if s["status_code"] == "error"),
        "services": sorted({s["service"] for s in spans if s["service"]}),
    }


def search_traces(
    store: TelemetryStore,
    service: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    min_duration_ms: float | None = None,
    attributes: dict[str, str] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Traces with at least one finished span matching every filter, newest first.

    Each summary covers the trace's finished spans: root service and name (``root_visible``
    is false while the root span is still running), start, duration, span and error counts
    and the services involved.
    """
    n = _capped(limit, MAX_TRACES)
    fs = _span_filters(service, operation, status, min_duration_ms, attributes)
    matches = store.spans(fs, start, end, limit=MAX_ROWS, newest_first=True)
    ids: list[str] = []
    for s in matches:
        if s["trace_id"] not in ids:
            ids.append(s["trace_id"])
            if len(ids) == n:
                break
    spans = store.spans([column_in("trace_id", ids)], limit=MAX_ROWS)
    by_trace: dict[str, list[dict[str, Any]]] = {}
    for s in spans:
        by_trace.setdefault(s["trace_id"], []).append(s)
    traces = [_summary(t, by_trace[t]) for t in ids if t in by_trace]
    return _with_cap({"traces": traces, "count": len(traces)}, limit, MAX_TRACES)


def slowest_spans(
    store: TelemetryStore,
    service: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """The slowest finished spans in the window, slowest first (ties broken by id)."""
    n = _capped(limit, MAX_SPANS)
    fs = _span_filters(service, operation, status, None, None)
    spans = store.spans(fs, start, end, limit=n, slowest_first=True)
    return _with_cap({"spans": spans, "count": len(spans)}, limit, MAX_SPANS)
