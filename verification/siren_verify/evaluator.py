"""A small instant-query evaluator for the parsed PromQL subset.

Purpose: run the *production* rule expressions against synthetic scenarios
whose ground truth is known, so a rule can be checked end to end ("when node
X loses its cilium agent, does Re8chCiliumAgentMissing produce a series?").

It is a model, not an engine. ``conformance.py`` diffs it against a real
VictoriaMetrics so that disagreements are visible rather than silent.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Optional

from . import promql as P
from . import semantics as S

Labels = tuple[tuple[str, str], ...]


def L(**kv: str) -> Labels:
    return tuple(sorted(kv.items()))


def ldict(l: Labels) -> dict[str, str]:
    return dict(l)


def drop_name(l: Labels) -> Labels:
    return tuple((k, v) for k, v in l if k != "__name__")


@dataclass
class Series:
    labels: Labels
    samples: S.Samples


class TSDB:
    def __init__(self) -> None:
        self.series: dict[Labels, S.Samples] = {}

    def add(self, name: str, labels: dict[str, str], samples: S.Samples) -> None:
        key = tuple(sorted({**labels, "__name__": name}.items()))
        self.series.setdefault(key, []).extend(samples)
        self.series[key].sort()

    def add_const(self, name: str, labels: dict[str, str], value: float, t0: float, t1: float,
                  step: float = 30.0) -> None:
        n = int((t1 - t0) // step) + 1
        self.add(name, labels, [(t0 + i * step, value) for i in range(n)])

    def select(self, sel: P.Selector) -> list[Series]:
        out = []
        for key, samples in self.series.items():
            d = dict(key)
            if sel.name and d.get("__name__") != sel.name:
                continue
            ok = True
            for m in sel.matchers:
                val = d.get(m.label, "")
                if m.op == "=":
                    ok = val == m.value
                elif m.op == "!=":
                    ok = val != m.value
                elif m.op == "=~":
                    ok = re.fullmatch(m.value, val) is not None
                elif m.op == "!~":
                    ok = re.fullmatch(m.value, val) is None
                if not ok:
                    break
            if ok:
                out.append(Series(key, samples))
        return out


Vector = list[tuple[Labels, float]]


class EvalError(RuntimeError):
    pass


class Evaluator:
    """Evaluate an expression at time ``t``.

    ``flavor`` selects counter semantics: ``"prom"`` (extrapolated) or ``"vm"``
    (MetricsQL, previous sample, no extrapolation).
    """

    def __init__(self, db: TSDB, flavor: str = "vm", lookback: float = 300.0,
                 max_prev: float = 300.0):
        self.db = db
        self.flavor = flavor
        self.lookback = lookback
        self.max_prev = max_prev

    def __call__(self, expr: str | P.Node, t: float) -> Vector:
        node = P.parse(expr) if isinstance(expr, str) else expr
        res = self.eval(node, t)
        if isinstance(res, float):
            return [((), res)]
        return res

    # -------------------------------------------------------------- core
    def eval(self, n: P.Node, t: float):
        if isinstance(n, P.Paren):
            return self.eval(n.expr, t)
        if isinstance(n, P.Number):
            return float(n.value)
        if isinstance(n, P.String):
            return n.value
        if isinstance(n, P.Selector):
            if n.range is not None:
                raise EvalError("range vector outside of a function")
            out: Vector = []
            for s in self.db.select(n):
                pts = [(ts, v) for ts, v in s.samples if t - n.offset - self.lookback < ts <= t - n.offset]
                if pts:
                    out.append((s.labels, pts[-1][1]))
            return out
        if isinstance(n, P.Unary):
            v = self.eval(n.expr, t)
            return -v if isinstance(v, float) else [(drop_name(l), -x) for l, x in v]
        if isinstance(n, P.Call):
            return self.call(n, t)
        if isinstance(n, P.Aggregate):
            return self.aggregate(n, t)
        if isinstance(n, P.Binary):
            return self.binary(n, t)
        raise EvalError(f"unsupported node {type(n).__name__}")

    # -------------------------------------------------------------- functions
    def _range(self, node: P.Node, t: float) -> list[tuple[Labels, S.Samples, float]]:
        node = P.strip(node)
        if not isinstance(node, P.Selector) or node.range is None:
            raise EvalError("expected a range selector")
        out = []
        for s in self.db.select(node):
            end = t - node.offset
            out.append((s.labels, [p for p in s.samples if p[0] <= end], node.range))
        return out

    def call(self, n: P.Call, t: float):
        f = n.func
        if f in ("rate", "increase"):
            out = []
            for labels, samples, rng in self._range(n.args[0], t):
                end = t
                if self.flavor == "prom":
                    v = S.prom_increase(samples, end, rng, is_rate=(f == "rate"))
                else:
                    v = S.vm_increase(samples, end, rng, self.max_prev)
                    if v is not None and f == "rate":
                        v = v / rng
                if v is not None:
                    out.append((drop_name(labels), v))
            return out
        if f.endswith("_over_time"):
            agg: dict[str, Callable[[list[float]], float]] = {
                "max_over_time": max, "min_over_time": min,
                "avg_over_time": lambda xs: sum(xs) / len(xs),
                "sum_over_time": sum, "count_over_time": lambda xs: float(len(xs)),
                "last_over_time": lambda xs: xs[-1],
            }
            if f not in agg:
                raise EvalError(f"unsupported {f}")
            out = []
            for labels, samples, rng in self._range(n.args[0], t):
                xs = [v for ts, v in samples if t - rng < ts <= t]
                if xs:
                    keep = labels if f == "last_over_time" else drop_name(labels)
                    out.append((keep, agg[f](xs)))
            return out
        if f == "vector":
            return [((), float(self.eval(n.args[0], t)))]
        if f == "time":
            return float(t)
        if f == "absent":
            v = self.eval(n.args[0], t)
            if v:
                return []
            inner = P.strip(n.args[0])
            labels = {}
            if isinstance(inner, P.Selector):
                labels = {m.label: m.value for m in inner.matchers if m.op == "="}
            return [(tuple(sorted(labels.items())), 1.0)]
        if f in ("clamp_min", "clamp_max", "clamp"):
            v = self.eval(n.args[0], t)
            lo = float(self.eval(n.args[1], t)) if f != "clamp_max" else -math.inf
            hi = math.inf
            if f == "clamp_max":
                hi = float(self.eval(n.args[1], t))
            if f == "clamp":
                hi = float(self.eval(n.args[2], t))
            return [(drop_name(l), min(max(x, lo), hi)) for l, x in v]
        if f in ("abs", "ceil", "floor", "sqrt", "ln", "log2", "log10", "exp"):
            fn = {"abs": abs, "ceil": math.ceil, "floor": math.floor, "sqrt": math.sqrt,
                  "ln": math.log, "log2": math.log2, "log10": math.log10, "exp": math.exp}[f]
            return [(drop_name(l), float(fn(x))) for l, x in self.eval(n.args[0], t)]
        if f == "label_replace":
            v = self.eval(n.args[0], t)
            dst, repl, src, regex = (self.eval(a, t) for a in n.args[1:5])
            out = []
            for l, x in v:
                d = dict(l)
                m = re.fullmatch(regex, d.get(src, ""))
                if m:
                    new = m.expand(repl.replace("$", "\\")) if repl else ""
                    if new:
                        d[dst] = new
                    else:
                        d.pop(dst, None)
                out.append((tuple(sorted(d.items())), x))
            return out
        if f == "histogram_quantile":
            q = float(self.eval(n.args[0], t))
            v = self.eval(n.args[1], t)
            groups: dict[Labels, list[tuple[float, float]]] = defaultdict(list)
            for l, x in v:
                d = dict(l)
                if "le" not in d:
                    continue
                le = float(d.pop("le").replace("+Inf", "inf"))
                d.pop("__name__", None)
                groups[tuple(sorted(d.items()))].append((le, x))
            return [(k, S.histogram_quantile(q, b)) for k, b in groups.items()]
        raise EvalError(f"unsupported function {f}")

    # -------------------------------------------------------------- aggregation
    def aggregate(self, n: P.Aggregate, t: float) -> Vector:
        v = self.eval(n.expr, t)
        if isinstance(v, float):
            v = [((), v)]
        groups: dict[Labels, list[float]] = defaultdict(list)
        for l, x in v:
            d = dict(l)
            d.pop("__name__", None)
            if n.has_grouping and not n.without:
                d = {k: d[k] for k in n.grouping if k in d}
            elif n.has_grouping and n.without:
                d = {k: x2 for k, x2 in d.items() if k not in n.grouping}
            else:
                d = {}
            groups[tuple(sorted(d.items()))].append(x)
        fns: dict[str, Callable[[list[float]], float]] = {
            "sum": sum, "max": max, "min": min, "count": lambda xs: float(len(xs)),
            "avg": lambda xs: sum(xs) / len(xs), "group": lambda xs: 1.0,
        }
        if n.op not in fns:
            raise EvalError(f"unsupported aggregation {n.op}")
        return [(k, fns[n.op](xs)) for k, xs in groups.items()]

    # -------------------------------------------------------------- binary ops
    def binary(self, n: P.Binary, t: float):
        lhs, rhs = self.eval(n.lhs, t), self.eval(n.rhs, t)
        op = n.op
        if isinstance(lhs, float) and isinstance(rhs, float):
            r = _arith(op, lhs, rhs)
            if op in P.COMPARISONS:
                return float(r) if n.bool_mod else (lhs if r else [])  # type: ignore[return-value]
            return r
        if isinstance(lhs, float) or isinstance(rhs, float):
            scalar_left = isinstance(lhs, float)
            vec = rhs if scalar_left else lhs
            sc = lhs if scalar_left else rhs
            out = []
            for l, x in vec:
                a, b = (sc, x) if scalar_left else (x, sc)
                r = _arith(op, a, b)
                if op in P.COMPARISONS:
                    if n.bool_mod:
                        out.append((drop_name(l), float(bool(r))))
                    elif r:
                        out.append((l, x))
                else:
                    out.append((drop_name(l), r))
            return out
        def sig(l: Labels) -> Labels:
            d = dict(l)
            d.pop("__name__", None)
            if n.on is not None:
                return tuple(sorted((k, d.get(k, "")) for k in n.on))
            ign = set(n.ignoring or [])
            return tuple(sorted((k, v) for k, v in d.items() if k not in ign))
        if op in P.SET_OPS:
            rsigs = {sig(l) for l, _ in rhs}
            if op == "and":
                return [(l, x) for l, x in lhs if sig(l) in rsigs]
            if op == "unless":
                return [(l, x) for l, x in lhs if sig(l) not in rsigs]
            lsigs = {sig(l) for l, _ in lhs}
            return list(lhs) + [(l, x) for l, x in rhs if sig(l) not in lsigs]
        rindex: dict[Labels, list[tuple[Labels, float]]] = defaultdict(list)
        for l, x in rhs:
            rindex[sig(l)].append((l, x))
        out = []
        seen: set[Labels] = set()
        for l, x in lhs:
            matches = rindex.get(sig(l), [])
            if not matches:
                continue
            if len(matches) > 1 and n.group != "left":
                raise EvalError(f"many-to-one match without group_left for {ldict(l)}")
            rl, y = matches[0]
            r = _arith(op, x, y)
            res_labels = drop_name(l) if op not in P.COMPARISONS or n.bool_mod else l
            if n.group == "left" and n.group_labels:
                d = dict(res_labels)
                rd = dict(rl)
                for k in n.group_labels:
                    if k in rd:
                        d[k] = rd[k]
                res_labels = tuple(sorted(d.items()))
            if op in P.COMPARISONS:
                if n.bool_mod:
                    out.append((res_labels, float(bool(r))))
                elif r:
                    out.append((res_labels, x))
            else:
                if res_labels in seen and n.group is None:
                    raise EvalError(f"duplicate series after matching: {ldict(res_labels)}")
                seen.add(res_labels)
                out.append((res_labels, r))
        return out


def _arith(op: str, a: float, b: float):
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            return math.nan if a == 0 else math.copysign(math.inf, a)
        return a / b
    if op == "%":
        return math.fmod(a, b) if b else math.nan
    if op == "^":
        return a ** b
    if op == "atan2":
        return math.atan2(a, b)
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
    if op == "<=":
        return a <= b
    raise EvalError(f"unsupported operator {op}")
