"""A small, dependency-free PromQL/MetricsQL-subset parser.

Scope: everything the Re8ch rule set and dashboards use (selectors, range
vectors, subqueries, offset, functions, aggregations with by/without,
binary operators with bool/on/ignoring/group_left/group_right).  It is not a
full MetricsQL parser: unknown syntax raises ``ParseError`` and the linter
reports it instead of guessing.  Precedence follows the Prometheus grammar.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, Optional

AGGREGATIONS = {
    "sum", "avg", "min", "max", "count", "group", "stddev", "stdvar",
    "topk", "bottomk", "quantile", "count_values", "limitk", "mad",
}
# Binary operator precedence (low -> high); "^" is right-associative.
PRECEDENCE = [
    {"or"},
    {"and", "unless"},
    {"==", "!=", ">", "<", ">=", "<="},
    {"+", "-"},
    {"*", "/", "%", "atan2"},
    {"^"},
]
COMPARISONS = {"==", "!=", ">", "<", ">=", "<="}
SET_OPS = {"and", "or", "unless"}

_DUR = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d|w|y)")
_DUR_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def parse_duration(text: str) -> float:
    """Return seconds for a PromQL duration like ``5m`` or ``1h30m``."""
    pos, total = 0, 0.0
    for m in _DUR.finditer(text):
        if m.start() != pos:
            raise ParseError(f"bad duration {text!r}")
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos != len(text) or not text:
        raise ParseError(f"bad duration {text!r}")
    return total


class ParseError(ValueError):
    pass


# ---------------------------------------------------------------- AST nodes
@dataclass
class Node:
    def children(self) -> list["Node"]:
        return []

    def walk(self) -> Iterator["Node"]:
        yield self
        for c in self.children():
            yield from c.walk()


@dataclass
class Number(Node):
    value: float


@dataclass
class String(Node):
    value: str


@dataclass
class Matcher:
    label: str
    op: str  # = != =~ !~
    value: str


@dataclass
class Selector(Node):
    name: Optional[str]
    matchers: list[Matcher] = field(default_factory=list)
    range: Optional[float] = None  # seconds, for range vectors
    offset: float = 0.0

    def matcher(self, label: str) -> Optional[Matcher]:
        for m in self.matchers:
            if m.label == label:
                return m
        return None


@dataclass
class Call(Node):
    func: str
    args: list[Node]

    def children(self):
        return list(self.args)


@dataclass
class Aggregate(Node):
    op: str
    args: list[Node]
    grouping: list[str] = field(default_factory=list)
    without: bool = False
    has_grouping: bool = False

    def children(self):
        return list(self.args)

    @property
    def expr(self) -> Node:
        return self.args[-1]


@dataclass
class Binary(Node):
    op: str
    lhs: Node
    rhs: Node
    bool_mod: bool = False
    on: Optional[list[str]] = None
    ignoring: Optional[list[str]] = None
    group: Optional[str] = None  # "left" / "right"
    group_labels: list[str] = field(default_factory=list)

    def children(self):
        return [self.lhs, self.rhs]


@dataclass
class Unary(Node):
    op: str
    expr: Node

    def children(self):
        return [self.expr]


@dataclass
class Paren(Node):
    expr: Node

    def children(self):
        return [self.expr]


@dataclass
class Subquery(Node):
    expr: Node
    range: float
    step: Optional[float]

    def children(self):
        return [self.expr]


# ---------------------------------------------------------------- lexer
_TOKEN = re.compile(
    r"""
    (?P<ws>\s+|\#[^\n]*)
  | (?P<dur>\d+(?:\.\d+)?(?:ms|s|m|h|d|w|y)(?:\d+(?:\.\d+)?(?:ms|s|m|h|d|w|y))*(?![\w.]))
  | (?P<num>0x[0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|[Nn]a[Nn]\b|[Ii]nf\b)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)
  | (?P<op>==|!=|>=|<=|=~|!~|[-+*/%^<>=(){}\[\],:@])
  | (?P<ident>[a-zA-Z_:][a-zA-Z0-9_:.]*)
    """,
    re.VERBOSE,
)


def _tokens(text: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise ParseError(f"unexpected character {text[pos]!r} at {pos}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        out.append((kind, m.group(kind)))
    out.append(("eof", ""))
    return out


def _unquote(s: str) -> str:
    if s[0] == "`":
        return s[1:-1]
    body = s[1:-1]
    return bytes(body, "utf-8").decode("unicode_escape")


# ---------------------------------------------------------------- parser
class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = _tokens(text)
        self.i = 0

    def peek(self, k: int = 0) -> tuple[str, str]:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self) -> tuple[str, str]:
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, value: str) -> None:
        kind, v = self.next()
        if v != value:
            raise ParseError(f"expected {value!r}, got {v!r} in {self.text!r}")

    def accept(self, value: str) -> bool:
        if self.peek()[1] == value and self.peek()[0] in ("op", "ident"):
            self.i += 1
            return True
        return False

    # binary expressions by precedence climbing
    def parse(self) -> Node:
        node = self.binary(0)
        if self.peek()[0] != "eof":
            raise ParseError(f"trailing input {self.peek()[1]!r} in {self.text!r}")
        return node

    def _is_binop(self, level: int) -> Optional[str]:
        kind, v = self.peek()
        if kind in ("op", "ident") and v.lower() in PRECEDENCE[level]:
            return v.lower()
        return None

    def binary(self, level: int) -> Node:
        if level == len(PRECEDENCE):
            return self.unary()
        lhs = self.binary(level + 1)
        while True:
            op = self._is_binop(level)
            if not op:
                return lhs
            self.next()
            node = Binary(op, lhs, Number(0))
            self.modifiers(node)
            # "^" is right associative
            rhs = self.binary(level if op == "^" else level + 1)
            node.rhs = rhs
            lhs = node

    def label_list(self) -> list[str]:
        self.expect("(")
        labels = []
        while not self.accept(")"):
            kind, v = self.next()
            if kind not in ("ident", "str"):
                raise ParseError(f"bad label {v!r}")
            labels.append(_unquote(v) if kind == "str" else v)
            self.accept(",")
        return labels

    def modifiers(self, node: Binary) -> None:
        if self.accept("bool"):
            node.bool_mod = True
        if self.accept("on"):
            node.on = self.label_list()
        elif self.accept("ignoring"):
            node.ignoring = self.label_list()
        for side in ("group_left", "group_right"):
            if self.accept(side):
                node.group = side.split("_")[1]
                if self.peek()[1] == "(":
                    node.group_labels = self.label_list()

    def unary(self) -> Node:
        if self.peek() in (("op", "-"), ("op", "+")):
            op = self.next()[1]
            inner = self.unary()
            if op == "-" and isinstance(inner, Number):
                return Number(-inner.value)
            return Unary(op, inner) if op == "-" else inner
        return self.postfix(self.primary())

    def postfix(self, node: Node) -> Node:
        while True:
            if self.peek()[1] == "[":
                self.next()
                kind, v = self.next()
                if kind not in ("dur", "num"):
                    raise ParseError(f"bad range {v!r}")
                rng = parse_duration(v) if kind == "dur" else float(v)
                step = None
                if self.accept(":"):
                    if self.peek()[1] != "]":
                        kind, v = self.next()
                        step = parse_duration(v) if kind == "dur" else float(v)
                    self.expect("]")
                    node = Subquery(node, rng, step)
                    continue
                self.expect("]")
                if isinstance(node, Selector) and node.range is None:
                    node.range = rng
                else:
                    raise ParseError("range on non-selector; use a subquery")
                continue
            if self.accept("offset"):
                neg = self.accept("-")
                kind, v = self.next()
                off = parse_duration(v)
                for n in node.walk():
                    if isinstance(n, Selector):
                        n.offset = -off if neg else off
                continue
            if self.peek()[1] == "@":
                self.next()
                self.next()
                continue
            return node

    def primary(self) -> Node:
        kind, v = self.peek()
        if kind == "num":
            self.next()
            return Number(float(v.lower().replace("inf", "inf")) if not v.lower().startswith("0x") else int(v, 16))
        if kind == "dur":  # bare durations are numbers of seconds in MetricsQL
            self.next()
            return Number(parse_duration(v))
        if kind == "str":
            self.next()
            return String(_unquote(v))
        if v == "(":
            self.next()
            inner = self.binary(0)
            self.expect(")")
            return Paren(inner)
        if v == "{":
            return self.selector(None)
        if kind == "ident":
            self.next()
            low = v.lower()
            if low in AGGREGATIONS and self.peek()[1] in ("(", "by", "without"):
                return self.aggregation(low)
            if self.peek()[1] == "(":
                return Call(v, self.args())
            return self.selector(v)
        raise ParseError(f"unexpected token {v!r} in {self.text!r}")

    def args(self) -> list[Node]:
        self.expect("(")
        out: list[Node] = []
        while not self.accept(")"):
            out.append(self.binary(0))
            self.accept(",")
        return out

    def aggregation(self, op: str) -> Node:
        agg = Aggregate(op, [])
        if self.peek()[1] in ("by", "without"):
            agg.without = self.next()[1] == "without"
            agg.grouping = self.label_list()
            agg.has_grouping = True
        agg.args = self.args()
        if self.peek()[1] in ("by", "without"):
            agg.without = self.next()[1] == "without"
            agg.grouping = self.label_list()
            agg.has_grouping = True
        if self.peek()[1] == "limit":  # MetricsQL "limit N"
            self.next()
            self.next()
        return agg

    def selector(self, name: Optional[str]) -> Selector:
        sel = Selector(name)
        if self.peek()[1] == "{":
            self.next()
            while not self.accept("}"):
                kind, label = self.next()
                if kind not in ("ident", "str"):
                    raise ParseError(f"bad matcher label {label!r}")
                label = _unquote(label) if kind == "str" else label
                op = self.next()[1]
                if op not in ("=", "!=", "=~", "!~"):
                    raise ParseError(f"bad matcher op {op!r}")
                kind, val = self.next()
                if kind != "str":
                    raise ParseError(f"matcher value must be quoted: {val!r}")
                if label == "__name__" and op == "=":
                    sel.name = _unquote(val)
                else:
                    sel.matchers.append(Matcher(label, op, _unquote(val)))
                self.accept(",")
                if self.peek()[1] == "or":  # MetricsQL {a="1" or b="2"}
                    raise ParseError("MetricsQL 'or' filters are not supported")
        return sel


def parse(text: str) -> Node:
    return _Parser(text).parse()


def strip(node: Node) -> Node:
    while isinstance(node, Paren):
        node = node.expr
    return node


def selectors(node: Node) -> list[Selector]:
    return [n for n in node.walk() if isinstance(n, Selector)]


def metric_names(node: Node) -> set[str]:
    out = set()
    for s in selectors(node):
        if s.name:
            out.add(s.name)
        else:
            m = s.matcher("__name__")
            if m and m.op == "=":
                out.add(m.value)
    return out


def output_labels(node: Node) -> Optional[set[str]]:
    """Best-effort set of labels guaranteed to survive ``node``.

    Returns ``None`` when the label set is open (e.g. a raw selector).
    """
    node = strip(node)
    if isinstance(node, Aggregate):
        if node.has_grouping and not node.without:
            return set(node.grouping)
        if not node.has_grouping:
            return set()
        return None
    if isinstance(node, Call):
        if node.func == "label_replace" and len(node.args) >= 2:
            inner = output_labels(node.args[0])
            dst = node.args[1]
            if inner is not None and isinstance(dst, String):
                return inner | {dst.value}
            return inner
        if node.func in ("vector", "time", "scalar"):
            return set()
        if node.func == "histogram_quantile" and len(node.args) >= 2:
            inner = output_labels(node.args[1])
            return None if inner is None else inner - {"le"}
        for a in node.args:
            if not isinstance(strip(a), (Number, String)):
                return output_labels(a)
        return set()
    if isinstance(node, Binary):
        if node.op in SET_OPS:
            left = output_labels(node.lhs)
            if node.op == "or":
                right = output_labels(node.rhs)
                if left is None or right is None:
                    return None
                return left & right
            return left
        left, right = output_labels(node.lhs), output_labels(node.rhs)
        if isinstance(strip(node.lhs), Number):
            return right
        if isinstance(strip(node.rhs), Number):
            return left
        if node.group == "right":
            return right
        return left
    if isinstance(node, (Unary, Subquery)):
        return output_labels(node.expr)
    if isinstance(node, Number):
        return set()
    return None
