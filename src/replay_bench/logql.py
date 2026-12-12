"""A documented LogQL subset over a pack's logs (IRB-105).

As with :mod:`replay_bench.promql`, selection happens in SQL through the
:class:`TelemetryStore` (clock bounds always applied, label values and filter text bound
as parameters) and the small amount of evaluation left runs in Python with Loki semantics.

Supported:

- stream selectors ``{service="checkout-api", level=~"error|warn"}`` (``= != =~ !~``; regexes
  fully anchored); at least one matcher must not match the empty string, as in Loki
- line filters ``|= "text"``, ``!= "text"``, ``|~ "re"``, ``!~ "re"`` (regex unanchored)
- log queries returning streams, newest first by default, at most 5,000 lines
- metric queries ``count_over_time(<log query>[5m])`` and ``rate(<log query>[5m])``, wrapped
  in ``sum``, ``avg``, ``min``, ``max``, ``count``, ``topk`` or ``bottomk`` with
  ``by (...)`` / ``without (...)``

Anything else (parser stages such as ``| json`` or ``| logfmt``, label filters,
``line_format``, ``unwrap``, ``offset``, binary operators, other functions) raises
:class:`LogQLError`. Query times after ``clock.now`` are clamped to ``clock.now``.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .promql import MAX_POINTS, Matcher, PromQLError, parse_duration
from .store import Filter, TelemetryStore, contains, label_compare, label_regex, regex_match

MAX_LINES = 5_000
DEFAULT_LIMIT = 100
DEFAULT_SINCE = timedelta(hours=1)

AGGREGATIONS = {"sum", "avg", "min", "max", "count", "topk", "bottomk"}
RANGE_FUNCTIONS = {"count_over_time", "rate"}
_OTHER_LOKI_FUNCTIONS = {
    "bytes_over_time",
    "bytes_rate",
    "avg_over_time",
    "sum_over_time",
    "min_over_time",
    "max_over_time",
    "quantile_over_time",
    "absent_over_time",
    "first_over_time",
    "last_over_time",
    "stddev_over_time",
    "rate_counter",
}


class LogQLError(ValueError):
    """The query is invalid or uses a feature outside the supported subset."""


# -- lexer ------------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<duration>(?:\d+(?:ms|s|m|h|d|w|y))+)
  | (?P<number>\d+\.?\d*|\.\d+)
  | (?P<ident>[a-zA-Z_][a-zA-Z0-9_]*)
  | (?P<string>"(?:[^"\\]|\\.)*"|`[^`]*`)
  | (?P<op>\|=|\|~|!=|=~|!~|[|(){}\[\],=+\-*/<>])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int


def tokenize(query: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    while pos < len(query):
        m = _TOKEN.match(query, pos)
        if not m:
            raise LogQLError(f"unexpected character {query[pos]!r} at position {pos}")
        if m.lastgroup != "ws":
            tokens.append(Token(m.lastgroup or "", m.group(), pos))
        pos = m.end()
    tokens.append(Token("eof", "", pos))
    return tokens


def _unquote(s: str) -> str:
    if s.startswith("`"):
        return s[1:-1]  # raw string, as in Loki
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), s[1:-1])


# -- AST --------------------------------------------------------------------------------


@dataclass(frozen=True)
class LineFilter:
    op: str  # |= != |~ !~
    text: str


@dataclass(frozen=True)
class LogQuery:
    matchers: tuple[Matcher, ...]
    filters: tuple[LineFilter, ...] = ()


@dataclass(frozen=True)
class RangeAggregation:
    func: str
    query: LogQuery
    range: timedelta


@dataclass(frozen=True)
class VectorAggregation:
    op: str
    expr: MetricExpr
    param: int | None = None
    grouping: tuple[str, ...] = ()
    without: bool = False


MetricExpr = RangeAggregation | VectorAggregation
Expr = LogQuery | MetricExpr


# -- parser -----------------------------------------------------------------------------


class _Parser:
    def __init__(self, query: str) -> None:
        self.tokens = tokenize(query)
        self.i = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def take(self, text: str | None = None, kind: str | None = None) -> Token:
        t = self.tok
        if (text is not None and t.text != text) or (kind is not None and t.kind != kind):
            want = repr(text) if text else kind
            got = repr(t.text) if t.text else "end of query"
            raise LogQLError(f"expected {want} at position {t.pos}, got {got}")
        self.i += 1
        return t

    def parse(self) -> Expr:
        node = self.expr()
        if self.tok.kind != "eof":
            t = self.tok
            if t.text in {"+", "-", "*", "/", ">", "<", "=", "!=", "and", "or", "unless"}:
                raise LogQLError(f"binary operator {t.text!r} is not supported")
            if t.text == "offset":
                raise LogQLError("'offset' is not supported")
            raise LogQLError(f"unexpected {t.text!r} at position {t.pos}")
        return node

    def expr(self) -> Expr:
        t = self.tok
        if t.text == "{":
            return self.log_query()
        if t.text == "(":
            self.take("(")
            node = self.expr()
            self.take(")")
            return node
        if t.kind == "ident":
            if t.text in AGGREGATIONS:
                return self.vector_aggregation()
            if t.text in RANGE_FUNCTIONS:
                return self.range_aggregation()
            if t.text in _OTHER_LOKI_FUNCTIONS:
                raise LogQLError(f"function {t.text!r} is not supported")
            raise LogQLError(f"unknown function or keyword {t.text!r} at position {t.pos}")
        got = repr(t.text) if t.text else "end of query"
        raise LogQLError(f"expected a stream selector or function at position {t.pos}, got {got}")

    def log_query(self) -> LogQuery:
        self.take("{")
        matchers: list[Matcher] = []
        while self.tok.text != "}":
            label = self.take(kind="ident").text
            op = self.tok.text
            if op not in {"=", "!=", "=~", "!~"}:
                raise LogQLError(f"expected a label matcher operator at position {self.tok.pos}")
            self.take()
            value = _unquote(self.take(kind="string").text)
            if op in {"=~", "!~"}:
                _check_regex(value)
            matchers.append(Matcher(label, op, value))
            if self.tok.text == ",":
                self.take(",")
            elif self.tok.text != "}":
                raise LogQLError(f"expected ',' or '}}' at position {self.tok.pos}")
        self.take("}")
        if not any(_selective(m) for m in matchers):
            raise LogQLError(
                "a stream selector needs at least one matcher that does not match the empty "
                'string, e.g. {service="checkout-api"}'
            )
        filters: list[LineFilter] = []
        while self.tok.text in {"|=", "!=", "|~", "!~", "|"}:
            op = self.take().text
            if op == "|":
                stage = self.tok.text or "end of query"
                raise LogQLError(
                    f"pipeline stage '| {stage}' is not supported; use line filters |= != |~ !~"
                )
            text = _unquote(self.take(kind="string").text)
            if op in {"|~", "!~"}:
                _check_regex(text)
            filters.append(LineFilter(op, text))
        return LogQuery(tuple(matchers), tuple(filters))

    def range_aggregation(self) -> RangeAggregation:
        func = self.take().text
        self.take("(")
        if self.tok.text != "{":
            raise LogQLError(f'{func}() needs a log query such as {{service="x"}}[5m]')
        query = self.log_query()
        self.take("[")
        rng = parse_duration_or_fail(self.take(kind="duration").text)
        self.take("]")
        if self.tok.text == "offset":
            raise LogQLError("'offset' is not supported")
        self.take(")")
        return RangeAggregation(func, query, rng)

    def grouping(self) -> tuple[tuple[str, ...], bool]:
        without = self.take().text == "without"
        self.take("(")
        labels: list[str] = []
        while self.tok.text != ")":
            labels.append(self.take(kind="ident").text)
            if self.tok.text == ",":
                self.take(",")
        self.take(")")
        return tuple(labels), without

    def vector_aggregation(self) -> VectorAggregation:
        op = self.take().text
        grouping: tuple[str, ...] = ()
        without = seen = False
        if self.tok.text in {"by", "without"}:
            grouping, without = self.grouping()
            seen = True
        self.take("(")
        param = None
        if op in {"topk", "bottomk"}:
            param = int(float(self.take(kind="number").text))
            self.take(",")
        inner = self.expr()
        if isinstance(inner, LogQuery):
            raise LogQLError(f"{op}() needs a metric query such as count_over_time(...[5m])")
        self.take(")")
        if self.tok.text in {"by", "without"}:
            if seen:
                raise LogQLError("grouping given twice")
            grouping, without = self.grouping()
        return VectorAggregation(op, inner, param, grouping, without)


def parse_duration_or_fail(text: str) -> timedelta:
    try:
        d = parse_duration(text)
    except PromQLError as e:
        raise LogQLError(str(e)) from None
    if d <= timedelta(0):
        raise LogQLError("range must be positive")
    return d


def _check_regex(pattern: str) -> None:
    try:
        re.compile(pattern)
    except re.error as e:
        raise LogQLError(f"bad regex {pattern!r}: {e}") from None


def _selective(m: Matcher) -> bool:
    """True when the matcher cannot match a missing label (empty string)."""
    if m.op == "=":
        return m.value != ""
    if m.op == "=~":
        return re.fullmatch(m.value, "") is None
    return False


def parse(query: str) -> Expr:
    """Parse a query, raising :class:`LogQLError` outside the subset."""
    return _Parser(query).parse()


# -- evaluation -------------------------------------------------------------------------

Labels = tuple[tuple[str, str], ...]
Vector = dict[Labels, float]


def _filters(q: LogQuery) -> list[Filter]:
    out: list[Filter] = []
    for m in q.matchers:
        if m.op in {"=", "!="}:
            out.append(label_compare("labels", m.label, m.value, negate=m.op == "!="))
        else:
            out.append(label_regex("labels", m.label, m.value, negate=m.op == "!~"))
    for f in q.filters:
        if f.op in {"|=", "!="}:
            out.append(contains("body", f.text, negate=f.op == "!="))
        else:
            out.append(regex_match("body", f.text, negate=f.op == "!~"))
    return out


def _labels(row: dict[str, Any]) -> Labels:
    return tuple(sorted((row["labels"] or {}).items()))


def _clamp(store: TelemetryStore, t: datetime | None) -> datetime:
    now = store.upper_bound()
    return now if t is None or t > now else t


def _dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=timezone.utc)


def _range_aggs(node: MetricExpr) -> list[RangeAggregation]:
    if isinstance(node, RangeAggregation):
        return [node]
    return _range_aggs(node.expr)


class _Evaluator:
    def __init__(self, store: TelemetryStore, node: MetricExpr, start: float, end: float):
        self.times: dict[RangeAggregation, dict[Labels, list[float]]] = {}
        for agg in _range_aggs(node):
            rows = store.log_records(_filters(agg.query), _dt(start) - agg.range, _dt(end))
            streams: dict[Labels, list[float]] = {}
            for r in rows:
                streams.setdefault(_labels(r), []).append(r["timestamp"].timestamp())
            for ts in streams.values():
                ts.sort()
            self.times[agg] = streams

    def eval(self, node: MetricExpr, t: float) -> Vector:
        if isinstance(node, RangeAggregation):
            lo = t - node.range.total_seconds()
            out: Vector = {}
            for labels, ts in self.times[node].items():
                n = bisect_right(ts, t) - bisect_right(ts, lo)
                if n:
                    out[labels] = n / node.range.total_seconds() if node.func == "rate" else n
            return {k: float(v) for k, v in out.items()}
        vec = self.eval(node.expr, t)
        groups: dict[Labels, list[tuple[Labels, float]]] = {}
        for labels, v in sorted(vec.items()):
            if node.without:
                key = tuple(kv for kv in labels if kv[0] not in node.grouping)
            else:
                key = tuple(kv for kv in labels if kv[0] in node.grouping)
            groups.setdefault(key, []).append((labels, v))
        res: Vector = {}
        for key, members in groups.items():
            values = [v for _, v in members]
            if node.op in {"topk", "bottomk"}:
                k = node.param or 0
                top = node.op == "topk"
                ranked = sorted(members, key=lambda m: (-m[1] if top else m[1], m[0]))
                res.update(dict(ranked[: max(k, 0)]))
            elif node.op == "sum":
                res[key] = math.fsum(values)
            elif node.op == "avg":
                res[key] = math.fsum(values) / len(values)
            elif node.op == "min":
                res[key] = min(values)
            elif node.op == "max":
                res[key] = max(values)
            else:  # count
                res[key] = float(len(values))
        return res


# -- public API -------------------------------------------------------------------------


def log_query(
    store: TelemetryStore,
    query: str,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = DEFAULT_LIMIT,
    direction: str = "backward",
) -> dict[str, Any]:
    """Run a log query; returns ``{"resultType": "streams", "result": [...]}``.

    Each stream is ``{"stream": {labels}, "values": [(ts, line), ...]}``. ``end`` defaults to
    (and is clamped to) now; ``start`` defaults to one hour before ``end``. ``direction``
    ``"backward"`` returns the newest ``limit`` lines, ``"forward"`` the oldest. A ``limit``
    above :data:`MAX_LINES` is capped, and the result then says ``capped_at``.
    """
    node = parse(query)
    if not isinstance(node, LogQuery):
        raise LogQLError("this is a metric query; use instant_query or range_query")
    if direction not in {"backward", "forward"}:
        raise LogQLError("direction must be 'backward' or 'forward'")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise LogQLError("limit must be a positive integer")
    end_dt = _clamp(store, end)
    start_dt = start if start is not None else end_dt - DEFAULT_SINCE
    rows = store.logs(
        _filters(node),
        start_dt,
        end_dt,
        limit=min(limit, MAX_LINES),
        newest_first=direction == "backward",
    )
    streams: dict[Labels, list[tuple[datetime, str]]] = {}
    for r in rows:
        streams.setdefault(_labels(r), []).append((r["timestamp"], r["body"]))
    out: dict[str, Any] = {
        "resultType": "streams",
        "result": [{"stream": dict(k), "values": v} for k, v in sorted(streams.items())],
    }
    if limit > MAX_LINES:
        out["capped_at"] = MAX_LINES
    return out


def _metric(query: str) -> MetricExpr:
    node = parse(query)
    if isinstance(node, LogQuery):
        raise LogQLError("this is a log query; use log_query, or wrap it in count_over_time()")
    return node


def instant_query(
    store: TelemetryStore, query: str, time: datetime | None = None
) -> dict[str, Any]:
    """Evaluate a metric query at ``time`` (default and maximum: now); returns a vector."""
    node = _metric(query)
    at = _clamp(store, time)
    t = at.timestamp()
    vec = _Evaluator(store, node, t, t).eval(node, t)
    return {
        "resultType": "vector",
        "result": [{"metric": dict(k), "value": (at, v)} for k, v in sorted(vec.items())],
    }


def range_query(
    store: TelemetryStore,
    query: str,
    start: datetime,
    end: datetime | None = None,
    step: timedelta = timedelta(minutes=1),
) -> dict[str, Any]:
    """Evaluate a metric query at every ``step`` from ``start`` to ``end`` (clamped to now)."""
    node = _metric(query)
    if step <= timedelta(0):
        raise LogQLError("step must be positive")
    end_dt = _clamp(store, end)
    if start > end_dt:
        return {"resultType": "matrix", "result": []}
    t0, t1, dt = start.timestamp(), end_dt.timestamp(), step.total_seconds()
    points = int((t1 - t0) // dt) + 1
    if points > MAX_POINTS:
        raise LogQLError(f"{points} points per series exceeds {MAX_POINTS}; use a larger step")
    ev = _Evaluator(store, node, t0, t1)
    matrix: dict[Labels, list[tuple[datetime, float]]] = {}
    for i in range(points):
        t = t0 + i * dt
        for k, v in ev.eval(node, t).items():
            matrix.setdefault(k, []).append((_dt(t), v))
    return {
        "resultType": "matrix",
        "result": [{"metric": dict(k), "values": vs} for k, vs in sorted(matrix.items())],
    }
