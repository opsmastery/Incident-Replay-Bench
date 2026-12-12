"""A documented PromQL subset over a pack's metrics (IRB-104).

Selection happens in SQL: each vector selector becomes a parameterized query through
:meth:`TelemetryStore.samples`, so the clock bounds and the telemetry window always apply
(invariant 2) and label values are bound, never formatted into SQL. Evaluation of
functions, aggregations and arithmetic then runs in plain Python over those samples, with
the same semantics as Prometheus for everything listed below.

Supported:

- selectors ``name{label="v", label!="v", label=~"re", label!~"re"}`` (RE2, fully anchored),
  and selectors without a name such as ``{service="x"}`` or ``{__name__=~"http_.+"}``
  (at least one matcher must not match the empty string, as in Prometheus)
  with an optional range ``[5m]``; instant selectors look back 5 minutes
- functions ``rate``, ``increase`` (Prometheus extrapolation and counter-reset handling),
  ``avg_over_time``, ``min_over_time``, ``max_over_time``, ``sum_over_time``,
  ``count_over_time``, ``histogram_quantile``, ``abs``, ``time()`` (the evaluation time in
  Unix seconds) and ``vector(scalar)``
- aggregations ``sum``, ``avg``, ``min``, ``max``, ``count``, ``topk``, ``bottomk`` with
  ``by (...)`` or ``without (...)``, before or after the arguments
- arithmetic ``+ - * /`` between scalars and vectors; vector-to-vector matches one-to-one on
  identical label sets (after dropping the metric name), or on the labels listed in
  ``on (...)``, or on all but those in ``ignoring (...)``; ``group_left`` / ``group_right``
  (optionally with labels to copy from the "one" side) allow many-to-one matching
- comparisons ``== != > < >= <=`` (lowest precedence), as Prometheus: without ``bool`` they
  filter, keeping the vector's samples (and labels) where the comparison holds; with
  ``bool`` they return 1 or 0 and drop the metric name. Two scalars need ``bool``. So a
  staleness alert such as ``time() - last_success_timestamp_seconds > 600`` works as written
- set operators ``and``, ``or``, ``unless`` between vectors (``or`` lowest, then ``and`` and
  ``unless``, then comparisons), with ``on (...)`` or ``ignoring (...)``, as Prometheus

Anything else (``offset``, ``@``, subqueries, ``%``, ``^``, other functions) raises :class:`PromQLError` instead of returning
wrong data. Query times after ``clock.now`` are clamped to ``clock.now``.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from typing import Any

from .store import (
    Filter,
    TelemetryStore,
    column_equals,
    column_full_match,
    label_compare,
    label_regex,
)

LOOKBACK = timedelta(minutes=5)
MAX_POINTS = 11_000  # per series in a range query, as Prometheus
NAME = "__name__"

AGGREGATIONS = {"sum", "avg", "min", "max", "count", "topk", "bottomk"}
RANGE_FUNCTIONS = {
    "rate",
    "increase",
    "avg_over_time",
    "min_over_time",
    "max_over_time",
    "sum_over_time",
    "count_over_time",
}
FUNCTIONS = RANGE_FUNCTIONS | {"histogram_quantile", "abs", "time", "vector"}
COMPARISONS = {"==", "!=", ">", "<", ">=", "<="}
SET_OPERATORS = {"and", "or", "unless"}
_ARITY = {"histogram_quantile": 2, "time": 0}


class PromQLError(ValueError):
    """The query is invalid or uses a feature outside the supported subset."""


# -- lexer ------------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<duration>(?:\d+(?:ms|s|m|h|d|w|y))+)
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|(?:[Ii]nf|NaN)(?![a-zA-Z0-9_:]))
  | (?P<ident>[a-zA-Z_:][a-zA-Z0-9_:]*)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<op>=~|!~|!=|==|>=|<=|[-+*/%^(){}\[\],=<>@])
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
            raise PromQLError(f"unexpected character {query[pos]!r} at position {pos}")
        kind = m.lastgroup or ""
        if kind != "ws":
            tokens.append(Token(kind, m.group(), pos))
        pos = m.end()
    tokens.append(Token("eof", "", pos))
    return tokens


_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def parse_duration(text: str) -> timedelta:
    parts = re.findall(r"(\d+)(ms|s|m|h|d|w|y)", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise PromQLError(f"bad duration {text!r}")
    return timedelta(seconds=sum(int(n) * _UNITS[u] for n, u in parts))


def _unquote(s: str) -> str:
    body = s[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), body)


# -- AST --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Matcher:
    label: str
    op: str  # = != =~ !~
    value: str


@dataclass(frozen=True)
class Selector:
    metric: str | None  # None: no metric name; the matchers (maybe on __name__) select
    matchers: tuple[Matcher, ...] = ()
    range: timedelta | None = None


@dataclass(frozen=True)
class Number:
    value: float


@dataclass(frozen=True)
class Call:
    func: str
    args: tuple[Node, ...]


@dataclass(frozen=True)
class Aggregate:
    op: str
    expr: Node
    param: Node | None = None
    grouping: tuple[str, ...] = ()
    without: bool = False


@dataclass(frozen=True)
class Binary:
    op: str
    lhs: Node
    rhs: Node
    bool_mod: bool = False  # comparisons only: return 1/0 instead of filtering
    # vector matching: on (...) when ``on``, else ignoring (...); the default is ignoring ()
    matching: tuple[str, ...] = ()
    on: bool = False
    # many-to-one: "left" (group_left) or "right" (group_right), and labels to copy over
    group: str | None = None
    include: tuple[str, ...] = ()


@dataclass(frozen=True)
class Negate:
    expr: Node


Node = Selector | Number | Call | Aggregate | Binary | Negate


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
            raise PromQLError(f"expected {want} at position {t.pos}, got {got}")
        self.i += 1
        return t

    def parse(self) -> Node:
        node = self.or_expr()
        if self.tok.kind != "eof":
            self._unsupported_or_fail()
        return node

    def _unsupported_or_fail(self) -> None:
        t = self.tok
        if t.text in {"%", "^"}:
            raise PromQLError(f"operator {t.text!r} is not supported")
        raise PromQLError(f"unexpected {t.text!r} at position {t.pos}")

    def or_expr(self) -> Node:
        node = self.and_expr()
        while self.tok.text == "or":
            self.take()
            labels, on = self._set_matching("or")
            node = Binary("or", node, self.and_expr(), False, labels, on)
        return node

    def and_expr(self) -> Node:
        node = self.comparison()
        while self.tok.text in {"and", "unless"}:
            op = self.take().text
            labels, on = self._set_matching(op)
            node = Binary(op, node, self.comparison(), False, labels, on)
        return node

    def comparison(self) -> Node:
        node = self.expr()
        while self.tok.text in COMPARISONS:
            op = self.take().text
            bool_mod = False
            if self.tok.text == "bool":
                self.take()
                bool_mod = True
            m = self._matching()
            node = Binary(op, node, self.expr(), bool_mod, *m)
        return node

    def expr(self) -> Node:
        node = self.term()
        while self.tok.text in {"+", "-"}:
            op = self.take().text
            m = self._matching()
            node = Binary(op, node, self._operand(), False, *m)
        return node

    def term(self) -> Node:
        node = self.unary()
        while self.tok.text in {"*", "/"}:
            op = self.take().text
            m = self._matching()
            node = Binary(op, node, self._operand(unary=True), False, *m)
        return node

    def _label_list(self) -> tuple[str, ...]:
        self.take("(")
        labels: list[str] = []
        while self.tok.text != ")":
            labels.append(self.take(kind="ident").text)
            if self.tok.text == ",":
                self.take(",")
        self.take(")")
        return tuple(labels)

    def _matching(self) -> tuple[tuple[str, ...], bool, str | None, tuple[str, ...]]:
        """An optional ``on (...)`` or ``ignoring (...)`` after a binary operator, then an
        optional ``group_left`` or ``group_right`` with an optional label list."""
        if self.tok.text not in {"on", "ignoring"}:
            return (), False, None, ()
        on = self.take().text == "on"
        labels = self._label_list()
        group: str | None = None
        include: tuple[str, ...] = ()
        if self.tok.text in {"group_left", "group_right"}:
            group = "left" if self.take().text == "group_left" else "right"
            if self.tok.text == "(":
                include = self._label_list()
            if on and set(include) & set(labels):
                both = sorted(set(include) & set(labels))
                raise PromQLError(f"label {both[0]!r} is in both on (...) and group_*(...)")
        return labels, on, group, include

    def _set_matching(self, op: str) -> tuple[tuple[str, ...], bool]:
        labels, on, group, _ = self._matching()
        if group:
            raise PromQLError(f"no group_left or group_right allowed for {op!r}")
        return labels, on

    def _operand(self, unary: bool = False) -> Node:
        if self.tok.text == "bool":
            raise PromQLError("'bool' applies only to comparisons")
        return self.unary() if unary else self.term()

    def unary(self) -> Node:
        if self.tok.text == "-":
            self.take()
            inner = self.unary()
            return Number(-inner.value) if isinstance(inner, Number) else Negate(inner)
        if self.tok.text == "+":
            self.take()
        return self.postfix(self.primary())

    def postfix(self, node: Node) -> Node:
        if self.tok.text == "offset":
            raise PromQLError("'offset' is not supported")
        if self.tok.text == "@":
            raise PromQLError("'@' modifiers are not supported")
        if self.tok.text == "[":
            raise PromQLError("subqueries are not supported; apply a range only to a selector")
        return node

    def primary(self) -> Node:
        t = self.tok
        if t.kind == "number":
            self.take()
            return Number(float(t.text))
        if t.text == "(":
            self.take()
            node = self.comparison()
            self.take(")")
            return node
        if t.text == "{":
            return self.selector()
        if t.kind == "ident":
            if t.text in AGGREGATIONS:
                return self.aggregate()
            if self.tokens[self.i + 1].text == "(":
                return self.call()
            return self.selector()
        if t.kind == "duration":
            raise PromQLError(f"unexpected duration {t.text!r} at position {t.pos}")
        got = repr(t.text) if t.text else "end of query"
        raise PromQLError(f"expected an expression at position {t.pos}, got {got}")

    def selector(self) -> Selector:
        name = self.take(kind="ident").text if self.tok.kind == "ident" else None
        matchers: list[Matcher] = []
        if self.tok.text == "{":
            self.take("{")
            while self.tok.text != "}":
                label = self.take(kind="ident").text
                op = self.tok.text
                if op not in {"=", "!=", "=~", "!~"}:
                    raise PromQLError(
                        f"expected a label matcher operator at position {self.tok.pos}"
                    )
                self.take()
                value = _unquote(self.take(kind="string").text)
                if label == NAME and name is not None:
                    raise PromQLError(
                        f"metric name set twice: {name!r} and a __name__ matcher; use one"
                    )
                if op in {"=~", "!~"}:
                    try:
                        re.compile(value)
                    except re.error as e:
                        raise PromQLError(f"bad regex {value!r}: {e}") from None
                matchers.append(Matcher(label, op, value))
                if self.tok.text == ",":
                    self.take(",")
                elif self.tok.text != "}":
                    raise PromQLError(f"expected ',' or '}}' at position {self.tok.pos}")
            self.take("}")
        if name is None and all(_matches_empty(m) for m in matchers):
            # Prometheus's rule: without it the selector would read every series.
            raise PromQLError(
                "a selector without a metric name needs at least one matcher that does not "
                'match the empty string, such as {service="checkout-api"} or {__name__=~"http_.+"}'
            )
        rng = None
        if self.tok.text == "[":
            self.take("[")
            d = self.take(kind="duration").text
            if self.tok.text == ":":
                raise PromQLError("subqueries are not supported")
            self.take("]")
            rng = parse_duration(d)
            if rng <= timedelta(0):
                raise PromQLError("range must be positive")
        return Selector(name, tuple(matchers), rng)

    def args(self) -> list[Node]:
        self.take("(")
        out: list[Node] = []
        while self.tok.text != ")":
            out.append(self.comparison())
            if self.tok.text == ",":
                self.take(",")
            elif self.tok.text != ")":
                raise PromQLError(f"expected ',' or ')' at position {self.tok.pos}")
        self.take(")")
        return out

    def call(self) -> Call:
        t = self.take(kind="ident")
        if t.text not in FUNCTIONS:
            raise PromQLError(f"function {t.text!r} is not supported")
        args = self.args()
        want = _ARITY.get(t.text, 1)
        if len(args) != want:
            raise PromQLError(f"{t.text}() takes {want} argument(s), got {len(args)}")
        if t.text in RANGE_FUNCTIONS and not (
            isinstance(args[0], Selector) and args[0].range is not None
        ):
            raise PromQLError(f"{t.text}() needs a range selector such as metric[5m]")
        if t.text == "histogram_quantile" and not isinstance(args[0], Number):
            raise PromQLError("histogram_quantile() needs a number as its first argument")
        return Call(t.text, tuple(args))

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

    def aggregate(self) -> Aggregate:
        op = self.take().text
        grouping: tuple[str, ...] = ()
        without = False
        seen = False
        if self.tok.text in {"by", "without"}:
            grouping, without = self.grouping()
            seen = True
        args = self.args()
        if self.tok.text in {"by", "without"}:
            if seen:
                raise PromQLError("grouping given twice")
            grouping, without = self.grouping()
        param = None
        if op in {"topk", "bottomk"}:
            if len(args) != 2 or not isinstance(args[0], Number):
                raise PromQLError(f"{op}() takes a number and an expression")
            param, args = args[0], args[1:]
        if len(args) != 1:
            raise PromQLError(f"{op}() takes one expression")
        return Aggregate(op, args[0], param, grouping, without)


def parse(query: str) -> Node:
    """Parse a query into an AST, raising :class:`PromQLError` outside the subset."""
    node = _Parser(query).parse()
    _check_types(node)
    return node


def _check_types(node: Node) -> None:
    """Reject range selectors anywhere except as the argument of a range function."""
    if isinstance(node, Selector):
        if node.range is not None:
            raise PromQLError(
                "a range selector must be wrapped in a function such as rate() or avg_over_time()"
            )
    elif isinstance(node, Call):
        for a in node.args:
            if not (node.func in RANGE_FUNCTIONS and isinstance(a, Selector)):
                _check_types(a)
    elif isinstance(node, Aggregate):
        _check_types(node.expr)
    elif isinstance(node, Binary):
        _check_types(node.lhs)
        _check_types(node.rhs)
    elif isinstance(node, Negate):
        _check_types(node.expr)


# -- evaluation -------------------------------------------------------------------------

Labels = tuple[tuple[str, str], ...]
Vector = dict[Labels, float]


@dataclass
class _Series:
    times: list[float] = field(default_factory=list)
    values: list[float] = field(default_factory=list)


def _epoch(dt: datetime) -> float:
    return dt.timestamp()


def _dt(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=timezone.utc)


def _matches_empty(m: Matcher) -> bool:
    if m.op == "=":
        return m.value == ""
    if m.op == "!=":
        return m.value != ""
    hit = re.fullmatch(m.value, "") is not None
    return hit if m.op == "=~" else not hit


def _filters(sel: Selector) -> list[Filter]:
    out: list[Filter] = []
    for m in sel.matchers:
        if m.label == NAME:  # the metric name is a column, not a label
            if m.op in {"=", "!="}:
                out.append(column_equals("metric", m.value, negate=m.op == "!="))
            else:
                out.append(column_full_match("metric", m.value, negate=m.op == "!~"))
        elif m.op in {"=", "!="}:
            out.append(label_compare("labels", m.label, m.value, negate=m.op == "!="))
        else:
            out.append(label_regex("labels", m.label, m.value, negate=m.op == "!~"))
    return out


def _selectors(node: Node) -> list[Selector]:
    if isinstance(node, Selector):
        return [node]
    if isinstance(node, Call):
        return [s for a in node.args for s in _selectors(a)]
    if isinstance(node, Aggregate):
        return _selectors(node.expr)
    if isinstance(node, Binary):
        return _selectors(node.lhs) + _selectors(node.rhs)
    if isinstance(node, Negate):
        return _selectors(node.expr)
    return []


def _drop_name(labels: Labels) -> Labels:
    return tuple(kv for kv in labels if kv[0] != NAME)


class _Evaluator:
    def __init__(self, store: TelemetryStore, node: Node, start: float, end: float) -> None:
        self.node = node
        self.data: dict[Selector, dict[Labels, _Series]] = {}
        for sel in _selectors(node):
            if sel in self.data:
                continue
            reach = sel.range if sel.range is not None else LOOKBACK
            rows = store.samples(sel.metric, _filters(sel), _dt(start) - reach, _dt(end))
            series: dict[Labels, _Series] = {}
            for r in rows:
                labels = tuple(sorted({**(r["labels"] or {}), NAME: r["metric"]}.items()))
                s = series.setdefault(labels, _Series())
                ts = _epoch(r["timestamp"])
                if s.times and s.times[-1] == ts:
                    # A second sample at the same timestamp in one series (imported data can
                    # repeat rows). Prometheus keeps the first and rejects the rest; so do we.
                    # Rows come ordered by timestamp with a fixed tie-break, so the pick is stable.
                    continue
                s.times.append(ts)
                s.values.append(float(r["value"]))
            self.data[sel] = series

    def eval(self, node: Node, t: float) -> float | Vector:
        if isinstance(node, Number):
            return node.value
        if isinstance(node, Selector):
            return self._instant(node, t)
        if isinstance(node, Negate):
            v = self.eval(node.expr, t)
            return -v if isinstance(v, float) else {_drop_name(k): -x for k, x in v.items()}
        if isinstance(node, Binary):
            return self._binary(node, t)
        if isinstance(node, Call):
            return self._call(node, t)
        if isinstance(node, Aggregate):
            return self._aggregate(node, t)
        raise PromQLError(f"cannot evaluate {node!r}")  # pragma: no cover

    def _instant(self, sel: Selector, t: float) -> Vector:
        out: Vector = {}
        lo = t - LOOKBACK.total_seconds()
        for labels, s in self.data[sel].items():
            i = bisect_right(s.times, t) - 1
            if i >= 0 and s.times[i] > lo:
                out[labels] = s.values[i]
        return out

    def _window(self, sel: Selector, t: float) -> dict[Labels, tuple[list[float], list[float]]]:
        assert sel.range is not None
        lo = t - sel.range.total_seconds()
        out = {}
        for labels, s in self.data[sel].items():
            a, b = bisect_right(s.times, lo), bisect_right(s.times, t)
            if b > a:
                out[labels] = (s.times[a:b], s.values[a:b])
        return out

    def _call(self, node: Call, t: float) -> float | Vector:
        f = node.func
        if f == "time":
            return t
        if f == "vector":
            value = self.eval(node.args[0], t)
            if not isinstance(value, float):
                raise PromQLError("vector() needs a scalar, such as a number or time()")
            return {(): value}
        if f == "histogram_quantile":
            q = node.args[0]
            assert isinstance(q, Number)
            vec = self.eval(node.args[1], t)
            if not isinstance(vec, dict):
                raise PromQLError("histogram_quantile() needs a vector of _bucket series")
            return _histogram_quantile(q.value, vec)
        if f == "abs":
            vec = self.eval(node.args[0], t)
            if not isinstance(vec, dict):
                raise PromQLError("abs() needs a vector")
            return {_drop_name(k): abs(v) for k, v in vec.items()}
        sel = node.args[0]
        assert isinstance(sel, Selector) and sel.range is not None
        out: Vector = {}
        for labels, (ts, vs) in self._window(sel, t).items():
            value: float | None
            if f in {"rate", "increase"}:
                value = _extrapolated(ts, vs, t, sel.range.total_seconds(), f == "rate")
            elif f == "avg_over_time":
                value = math.fsum(vs) / len(vs)
            elif f == "min_over_time":
                value = min(vs)
            elif f == "max_over_time":
                value = max(vs)
            elif f == "sum_over_time":
                value = math.fsum(vs)
            else:  # count_over_time
                value = float(len(vs))
            if value is not None:
                out[_drop_name(labels)] = value
        return out

    def _aggregate(self, node: Aggregate, t: float) -> Vector:
        vec = self.eval(node.expr, t)
        if not isinstance(vec, dict):
            raise PromQLError(f"{node.op}() needs a vector, not a scalar")
        groups: dict[Labels, list[tuple[Labels, float]]] = {}
        for labels, v in sorted(vec.items()):
            if node.without:
                key = tuple(kv for kv in labels if kv[0] not in node.grouping and kv[0] != NAME)
            else:
                key = tuple(kv for kv in labels if kv[0] in node.grouping)
            groups.setdefault(key, []).append((labels, v))
        out: Vector = {}
        for key, members in groups.items():
            values = [v for _, v in members]
            if node.op in {"topk", "bottomk"}:
                assert isinstance(node.param, Number)
                k = int(node.param.value)
                reverse = node.op == "topk"
                ranked = sorted(members, key=lambda m: (-m[1] if reverse else m[1], m[0]))
                out.update(dict(ranked[: max(k, 0)]))
                continue
            if node.op == "sum":
                out[key] = math.fsum(values)
            elif node.op == "avg":
                out[key] = math.fsum(values) / len(values)
            elif node.op == "min":
                out[key] = min(values)
            elif node.op == "max":
                out[key] = max(values)
            else:  # count
                out[key] = float(len(values))
        return out

    def _binary(self, node: Binary, t: float) -> float | Vector:
        lhs, rhs = self.eval(node.lhs, t), self.eval(node.rhs, t)
        op = node.op
        if (node.matching or node.on) and not (isinstance(lhs, dict) and isinstance(rhs, dict)):
            raise PromQLError("'on' and 'ignoring' are only allowed between two vectors")
        if op in SET_OPERATORS:
            if not (isinstance(lhs, dict) and isinstance(rhs, dict)):
                raise PromQLError(f"set operator {op!r} needs a vector on both sides")
            return _set_op(op, lhs, rhs, node)
        if op in COMPARISONS:
            return _compare(op, lhs, rhs, node)
        if isinstance(lhs, float) and isinstance(rhs, float):
            return _arith(op, lhs, rhs)
        if isinstance(lhs, dict) and isinstance(rhs, float):
            return {_drop_name(k): _arith(op, v, rhs) for k, v in lhs.items()}
        if isinstance(lhs, float) and isinstance(rhs, dict):
            return {_drop_name(k): _arith(op, lhs, v) for k, v in rhs.items()}
        assert isinstance(lhs, dict) and isinstance(rhs, dict)
        return {k: _arith(op, lv, rv) for k, lv, rv in _matched(lhs, rhs, node, drop_name=True)}


def _matched(
    lhs: Vector, rhs: Vector, node: Binary, drop_name: bool
) -> list[tuple[Labels, float, float]]:
    """Matching samples as ``(result labels, lhs value, rhs value)``: one-to-one, or
    many-to-one with ``group_left`` / ``group_right``."""
    if node.group:
        return _many_to_one(lhs, rhs, node, drop_name)
    return [
        (_result_labels(k, node, drop_name), lv, rv) for k, lv, rv in _one_to_one(lhs, rhs, node)
    ]


def _many_to_one(
    lhs: Vector, rhs: Vector, node: Binary, drop_name: bool
) -> list[tuple[Labels, float, float]]:
    """Prometheus ``group_left`` / ``group_right``: each sample on the "many" side matches at
    most one on the "one" side. Result labels are the many side's (without the metric name
    for arithmetic and ``bool``), plus the ``group_*(...)`` labels copied from the one side
    (removed when the one side lacks them)."""
    left = node.group == "left"
    many, one = (lhs, rhs) if left else (rhs, lhs)
    ones: dict[Labels, tuple[dict[str, str], float]] = {}
    for k, v in one.items():
        sig = _signature(k, node)
        if sig in ones:
            side = "right" if left else "left"
            raise PromQLError(
                f"many-to-many matching: the {side}-hand side has more than one sample for "
                f"{dict(sig)}; group_{node.group} needs one sample per match on that side"
            )
        ones[sig] = (dict(k), v)
    out: list[tuple[Labels, float, float]] = []
    seen: set[Labels] = set()
    for k, v in many.items():
        sig = _signature(k, node)
        if sig not in ones:
            continue
        one_labels, one_value = ones[sig]
        labels = dict(k)
        if drop_name:
            labels.pop(NAME, None)
        for name in node.include:
            if name in one_labels:
                labels[name] = one_labels[name]
            else:
                labels.pop(name, None)
        result = tuple(sorted(labels.items()))
        if result in seen:
            raise PromQLError(
                f"two results with labels {dict(result)}; the grouping labels must make "
                "each result unique"
            )
        seen.add(result)
        out.append((result, v, one_value) if left else (result, one_value, v))
    return out


def _signature(labels: Labels, node: Binary) -> Labels:
    """The labels two samples must share to match: those in ``on (...)``, or all but the
    metric name and those in ``ignoring (...)``."""
    if node.on:
        return tuple(kv for kv in labels if kv[0] in node.matching)
    return tuple(kv for kv in labels if kv[0] != NAME and kv[0] not in node.matching)


def _result_labels(labels: Labels, node: Binary, drop_name: bool) -> Labels:
    """Prometheus one-to-one result labels: only the ``on`` labels, or all but the
    ``ignoring`` ones; arithmetic and ``bool`` comparisons also drop the metric name."""
    if node.on:
        return tuple(kv for kv in labels if kv[0] in node.matching)
    return tuple(
        kv for kv in labels if kv[0] not in node.matching and not (drop_name and kv[0] == NAME)
    )


def _one_to_one(lhs: Vector, rhs: Vector, node: Binary) -> list[tuple[Labels, float, float]]:
    """Pairs of matching samples ``(lhs labels, lhs value, rhs value)``, in lhs order."""
    right: dict[Labels, float] = {}
    for k, v in rhs.items():
        sig = _signature(k, node)
        if sig in right:
            raise PromQLError(
                "many-to-many matching on the right-hand side is not supported; "
                "use on (...) or ignoring (...) so each side has one sample per match, "
                "or group_left / group_right for many-to-one"
            )
        right[sig] = v
    pairs: list[tuple[Labels, float, float]] = []
    matched: set[Labels] = set()
    for k, v in lhs.items():
        sig = _signature(k, node)
        if sig not in right:
            continue
        if sig in matched:
            raise PromQLError(
                "many-to-many matching on the left-hand side is not supported; "
                "use on (...) or ignoring (...) so each side has one sample per match, "
                "or group_left / group_right for many-to-one"
            )
        matched.add(sig)
        pairs.append((k, v, right[sig]))
    return pairs


def _set_op(op: str, lhs: Vector, rhs: Vector, node: Binary) -> Vector:
    """Prometheus ``and``, ``or`` and ``unless``: labels are kept as they are."""
    right = {_signature(k, node) for k in rhs}
    if op == "and":
        return {k: v for k, v in lhs.items() if _signature(k, node) in right}
    if op == "unless":
        return {k: v for k, v in lhs.items() if _signature(k, node) not in right}
    left = {_signature(k, node) for k in lhs}
    out = dict(lhs)
    for k, v in rhs.items():
        if _signature(k, node) not in left:
            out.setdefault(k, v)
    return out


def _holds(op: str, a: float, b: float) -> bool:
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == ">":
        return a > b
    if op == "<":
        return a < b
    if op == ">=":
        return a >= b
    return a <= b


def _compare(op: str, lhs: float | Vector, rhs: float | Vector, node: Binary) -> float | Vector:
    """Prometheus comparison semantics (filter, or 1/0 with ``bool``)."""
    bool_mod = node.bool_mod
    if isinstance(lhs, float) and isinstance(rhs, float):
        if not bool_mod:
            raise PromQLError("comparisons between scalars must use bool, e.g. 1 > bool 0")
        return 1.0 if _holds(op, lhs, rhs) else 0.0
    if isinstance(lhs, dict) and isinstance(rhs, float):
        pairs = [(k, v, _holds(op, v, rhs)) for k, v in lhs.items()]
    elif isinstance(lhs, float) and isinstance(rhs, dict):
        pairs = [(k, v, _holds(op, lhs, v)) for k, v in rhs.items()]
    else:
        assert isinstance(lhs, dict) and isinstance(rhs, dict)
        pairs = [
            (k, lv, _holds(op, lv, rv)) for k, lv, rv in _matched(lhs, rhs, node, drop_name=False)
        ]
    if bool_mod:
        return {_drop_name(k): 1.0 if ok else 0.0 for k, _v, ok in pairs}
    return {k: v for k, v, ok in pairs if ok}


def _arith(op: str, a: float, b: float) -> float:
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:  # IEEE semantics, as Prometheus
        return math.nan if a == 0 or math.isnan(a) else math.copysign(math.inf, a)
    return a / b


def _extrapolated(
    ts: list[float], vs: list[float], t: float, rng: float, is_rate: bool
) -> float | None:
    """Prometheus ``extrapolatedRate`` for counters (rate / increase)."""
    if len(vs) < 2:
        return None
    result = vs[-1] - vs[0]
    for prev, cur in pairwise(vs):
        if cur < prev:  # counter reset
            result += prev
    range_start, range_end = t - rng, t
    sampled = ts[-1] - ts[0]
    if sampled <= 0:  # every sample at one instant: no rate to extrapolate
        return None
    avg_step = sampled / (len(ts) - 1)
    to_start = ts[0] - range_start
    to_end = range_end - ts[-1]
    if result > 0 and vs[0] >= 0:
        to_zero = sampled * (vs[0] / result)
        to_start = min(to_start, to_zero)
    threshold = avg_step * 1.1
    interval = sampled
    interval += to_start if to_start < threshold else avg_step / 2
    interval += to_end if to_end < threshold else avg_step / 2
    result *= interval / sampled
    return result / rng if is_rate else result


def _histogram_quantile(q: float, vec: Vector) -> Vector:
    groups: dict[Labels, list[tuple[float, float]]] = {}
    for labels, v in vec.items():
        le = dict(labels).get("le")
        if le is None:
            continue
        try:
            bound = float(le)
        except ValueError:
            continue
        key = tuple(kv for kv in labels if kv[0] not in {"le", NAME})
        groups.setdefault(key, []).append((bound, v))
    out: Vector = {}
    for key, buckets in groups.items():
        buckets.sort()
        if q < 0:
            out[key] = -math.inf
            continue
        if q > 1:
            out[key] = math.inf
            continue
        if not math.isinf(buckets[-1][0]) or len(buckets) < 2:
            out[key] = math.nan
            continue
        counts = []  # enforce monotonic cumulative counts, as Prometheus does
        for _, c in buckets:
            counts.append(max(c, counts[-1]) if counts else c)
        total = counts[-1]
        if total == 0:
            out[key] = math.nan
            continue
        rank = q * total
        i = bisect_left(counts, rank)
        if i == len(buckets) - 1:
            out[key] = buckets[-2][0]
            continue
        if i == 0 and buckets[0][0] <= 0:
            out[key] = buckets[0][0]
            continue
        lower = 0.0 if i == 0 else buckets[i - 1][0]
        below = 0.0 if i == 0 else counts[i - 1]
        upper = buckets[i][0]
        in_bucket = counts[i] - below
        out[key] = upper if in_bucket == 0 else lower + (upper - lower) * (rank - below) / in_bucket
    return out


# -- public API -------------------------------------------------------------------------


def _metric(labels: Labels) -> dict[str, str]:
    return dict(labels)


def _clamp(store: TelemetryStore, t: datetime | None) -> datetime:
    now = store.upper_bound()
    return now if t is None or t > now else t


def instant_query(
    store: TelemetryStore, query: str, time: datetime | None = None
) -> dict[str, Any]:
    """Evaluate ``query`` at ``time`` (default and maximum: the simulated now).

    Returns ``{"resultType": "vector", "result": [{"metric": {...}, "value": (ts, v)}]}`` or
    ``{"resultType": "scalar", "result": (ts, v)}``, sorted by labels.
    """
    node = parse(query)
    at = _clamp(store, time)
    t = _epoch(at)
    value = _Evaluator(store, node, t, t).eval(node, t)
    if isinstance(value, float):
        return {"resultType": "scalar", "result": (at, value)}
    return {
        "resultType": "vector",
        "result": [{"metric": _metric(k), "value": (at, v)} for k, v in sorted(value.items())],
    }


def range_query(
    store: TelemetryStore,
    query: str,
    start: datetime,
    end: datetime | None = None,
    step: timedelta = timedelta(minutes=1),
) -> dict[str, Any]:
    """Evaluate ``query`` at every ``step`` from ``start`` to ``end`` (clamped to now).

    Returns ``{"resultType": "matrix", "result": [{"metric": {...}, "values": [(ts, v)]}]}``.
    """
    node = parse(query)
    if step <= timedelta(0):
        raise PromQLError("step must be positive")
    end_dt = _clamp(store, end)
    if start > end_dt:
        return {"resultType": "matrix", "result": []}
    t0, t1, dt = _epoch(start), _epoch(end_dt), step.total_seconds()
    points = int((t1 - t0) // dt) + 1
    if points > MAX_POINTS:
        raise PromQLError(f"{points} points per series exceeds {MAX_POINTS}; use a larger step")
    ev = _Evaluator(store, node, t0, t1)
    matrix: dict[Labels, list[tuple[datetime, float]]] = {}
    for i in range(points):
        t = t0 + i * dt
        value = ev.eval(node, t)
        if isinstance(value, float):
            value = {(): value}
        for k, v in value.items():
            matrix.setdefault(k, []).append((_dt(t), v))
    return {
        "resultType": "matrix",
        "result": [{"metric": _metric(k), "values": vs} for k, vs in sorted(matrix.items())],
    }
