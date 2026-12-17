"""Live checks: claims that can only be falsified against the running stores.

Split into *plan* (which queries to ask) and *judge* (what the answers mean)
so the same logic runs from CI with a captured snapshot, from an in-cluster
service with direct HTTP access, or from an agent that relays queries through
a Grafana tool.  The snapshot format is plain JSON: ``{query_id: result}``.
"""
from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from . import promql as P
from .lint import COUNTER_FUNCS, Finding, _where
from .model import Model, Query, Rule


@dataclass
class PlannedQuery:
    id: str
    datasource: str
    expr: str
    purpose: str


def _rule_datasource(m: Model) -> tuple[Optional[str], Optional[str]]:
    for va in m.vmalert:
        if va.get("datasource"):
            return m.datasource_for_url(va["datasource"]), m.datasource_for_url(va.get("remote_write") or "")
    return m.default_datasource or "default", None


def _consumers(m: Model):
    read_ds, write_ds = _rule_datasource(m)
    for r in m.rules:
        if r.node is not None:
            yield r, read_ds
    for q in m.queries:
        if q.node is not None:
            yield q, q.datasource


def _vector_binaries(node: P.Node):
    for n in node.walk():
        if isinstance(n, P.Binary) and n.op not in P.SET_OPS:
            l, r = P.strip(n.lhs), P.strip(n.rhs)
            if not isinstance(l, (P.Number, P.String)) and not isinstance(r, (P.Number, P.String)) \
                    and P.selectors(l) and P.selectors(r):
                yield n


def _render(n: P.Node) -> str:
    """Re-render a node to PromQL (enough for coverage probes)."""
    if isinstance(n, P.Paren):
        return f"({_render(n.expr)})"
    if isinstance(n, P.Number):
        return repr(n.value) if not math.isinf(n.value) else ("+Inf" if n.value > 0 else "-Inf")
    if isinstance(n, P.String):
        return json.dumps(n.value)
    if isinstance(n, P.Selector):
        ms = ",".join(f'{m.label}{m.op}{json.dumps(m.value)}' for m in n.matchers)
        s = (n.name or "") + (f"{{{ms}}}" if ms or not n.name else "")
        if n.range:
            s += f"[{int(n.range)}s]"
        if n.offset:
            s += f" offset {int(n.offset)}s"
        return s
    if isinstance(n, P.Call):
        return f"{n.func}({', '.join(_render(a) for a in n.args)})"
    if isinstance(n, P.Aggregate):
        g = ""
        if n.has_grouping:
            g = f" {'without' if n.without else 'by'} ({', '.join(n.grouping)})"
        return f"{n.op}{g} ({', '.join(_render(a) for a in n.args)})"
    if isinstance(n, P.Unary):
        return f"-{_render(n.expr)}"
    if isinstance(n, P.Subquery):
        return f"{_render(n.expr)}[{int(n.range)}s:{int(n.step) if n.step else ''}s]"
    if isinstance(n, P.Binary):
        mod = " bool" if n.bool_mod else ""
        if n.on is not None:
            mod += f" on ({', '.join(n.on)})"
        elif n.ignoring is not None:
            mod += f" ignoring ({', '.join(n.ignoring)})"
        if n.group:
            mod += f" group_{n.group}" + (f" ({', '.join(n.group_labels)})" if n.group_labels else "")
        return f"{_render(n.lhs)} {n.op}{mod} {_render(n.rhs)}"
    raise ValueError(type(n))


def _matching(n: P.Binary) -> str:
    if n.on is not None:
        return f" on ({', '.join(n.on)})"
    if n.ignoring is not None:
        return f" ignoring ({', '.join(n.ignoring)})"
    return ""


def plan(m: Model) -> list[PlannedQuery]:
    out: list[PlannedQuery] = []
    names_by_ds: dict[str, set[str]] = {}
    rated: dict[str, set[str]] = {}
    buckets: set[str] = set()
    read_ds, write_ds = _rule_datasource(m)
    for obj, ds in _consumers(m):
        names = P.metric_names(obj.node)
        for n in names:
            target = write_ds if (n in m.recorded and write_ds) else ds
            if isinstance(obj, Query):
                target = ds
            names_by_ds.setdefault(target, set()).add(n)
        for c in (x for x in obj.node.walk() if isinstance(x, P.Call)):
            if c.func in COUNTER_FUNCS:
                for s in (s for a in c.args for s in P.selectors(a)):
                    if s.name and s.name not in m.recorded:
                        rated.setdefault(ds, set()).add(s.name)
            if c.func == "histogram_quantile":
                buckets |= {x for x in P.metric_names(c) if x.endswith("_bucket")}
    for ds, names in sorted(names_by_ds.items()):
        rx = "|".join(sorted(names))
        out.append(PlannedQuery(f"exists:{ds}", ds, f'count by (__name__) ({{__name__=~"{rx}"}})',
                                "which referenced series exist in the store the formula reads"))
    for ds, names in sorted(rated.items()):
        rx = "|".join(sorted(names))
        out.append(PlannedQuery(f"samples10m:{ds}", ds,
                                f'max by (__name__) (count_over_time({{__name__=~"{rx}"}}[10m]) keep_metric_names)',
                                "empirical scrape interval = 600 / samples per 10m (MetricsQL keep_metric_names)"))
    grouped: dict[str, set[str]] = {}
    for obj, ds in _consumers(m):
        for n in obj.node.walk():
            labels = []
            if isinstance(n, P.Aggregate) and n.has_grouping and not n.without:
                labels = n.grouping
            elif isinstance(n, P.Binary) and n.on:
                labels = n.on
            for lab in labels:
                if lab in ("le", "__name__"):
                    continue
                for x in P.metric_names(n):
                    if x not in m.recorded:
                        grouped.setdefault(lab, set()).add(x)
    if read_ds:
        for lab, names in sorted(grouped.items()):
            rx = "|".join(sorted(names))
            out.append(PlannedQuery(f"collision|{lab}", read_ds,
                                    f'count by (__name__) ({{__name__=~"{rx}", exported_{lab}!=""}})',
                                    f"series whose `{lab}` was overwritten by the scraper (exported_{lab} present)"))
    if buckets and read_ds:
        rx = "|".join(sorted(buckets))
        out.append(PlannedQuery("buckets", read_ds, f'count by (__name__, le) ({{__name__=~"{rx}"}})',
                                "bucket boundaries bound quantile resolution"))
    seen = set()
    for obj, ds in _consumers(m):
        if not isinstance(obj, Rule):
            continue
        for i, b in enumerate(_vector_binaries(obj.node)):
            lhs = _render(b.lhs)
            probe = f"{lhs} and{_matching(b)} {_render(b.rhs)}"
            key = (ds, probe)
            if key in seen:
                continue
            seen.add(key)
            out.append(PlannedQuery(f"coverage|{obj.name}|{i}|lhs", ds, f"count({lhs})",
                                    "series on the left side of a join"))
            out.append(PlannedQuery(f"coverage|{obj.name}|{i}|joined", ds, f"count({probe})",
                                    "left-side series that find a partner"))
            rhs = _render(b.rhs)
            out.append(PlannedQuery(f"coverage|{obj.name}|{i}|rhs", ds, f"count({rhs})",
                                    "series on the right side of a join"))
            out.append(PlannedQuery(f"coverage|{obj.name}|{i}|rjoined", ds,
                                    f"count({rhs} and{_matching(b)} {lhs})",
                                    "right-side series that find a partner"))
    return out


# ------------------------------------------------------------------ runners
def http_runner(urls: dict[str, str], timeout: float = 30.0) -> Callable[[PlannedQuery], list]:
    def run(q: PlannedQuery) -> list:
        base = urls[q.datasource].rstrip("/")
        data = urllib.parse.urlencode({"query": q.expr}).encode()
        with urllib.request.urlopen(f"{base}/api/v1/query", data=data, timeout=timeout) as resp:
            body = json.load(resp)
        return [{"metric": r["metric"], "value": r["value"]} for r in body["data"]["result"]]
    return run


def collect(queries: list[PlannedQuery], runner) -> dict[str, list]:
    out = {}
    for q in queries:
        try:
            out[q.id] = runner(q)
        except Exception as exc:  # noqa: BLE001 -- record and continue
            out[q.id] = {"error": str(exc)}
    return out


# ------------------------------------------------------------------ judge
def _vals(res) -> list[tuple[dict, float]]:
    if not isinstance(res, list):
        return []
    return [(r.get("metric", {}), float(r["value"][1])) for r in res]


def judge(m: Model, answers: dict[str, list]) -> tuple[list[Finding], dict]:
    out: list[Finding] = []
    facts: dict = {"present": {}, "interval": {}, "buckets": {}, "coverage": {}}
    present: dict[str, set[str]] = {}
    for key, res in answers.items():
        if key.startswith("exists:"):
            ds = key.split(":", 1)[1]
            present[ds] = {mt.get("__name__") for mt, v in _vals(res) if v > 0}
    facts["present"] = {k: sorted(v) for k, v in present.items()}
    intervals: dict[str, float] = {}
    for key, res in answers.items():
        if key.startswith("samples10m:"):
            for mt, v in _vals(res):
                if v > 0:
                    intervals[mt["__name__"]] = round(600.0 / v, 1)
    facts["interval"] = intervals
    les: dict[str, list[float]] = {}
    for mt, v in _vals(answers.get("buckets", [])):
        le = mt.get("le", "")
        if le and le != "+Inf":
            les.setdefault(mt["__name__"], []).append(float(le))
    les = {k: sorted(set(v)) for k, v in les.items()}
    facts["buckets"] = {k: sorted(set(v)) for k, v in les.items()}
    raw_le: dict[str, dict[float, set[str]]] = {}
    for mt, v in _vals(answers.get("buckets", [])):
        le = mt.get("le", "")
        if le:
            raw_le.setdefault(mt["__name__"], {}).setdefault(float(le.replace("+Inf", "inf")), set()).add(le)
    for name, forms in raw_le.items():
        split = {k: sorted(v) for k, v in forms.items() if len(v) > 1}
        if split:
            out.append(Finding(
                "le-format-split", "warn", f"metric:{name}",
                f"the same bucket bound is spelled differently by different producers "
                f"({', '.join('/'.join(v) for v in list(split.values())[:4])}); `sum by (le)` keeps them as "
                f"separate buckets, so cumulative counts stop being monotone across producers.",
                "One bucket bound has one label value.",
                "Normalise `le` at scrape time (metric_relabel_configs) or align client library versions; "
                "verify the engine's histogram_quantile merges equal bounds (see conformance).",
                {"forms": {str(k): v for k, v in split.items()}}))
    read_ds, write_ds = _rule_datasource(m)

    def missing_in(obj, ds) -> list[str]:
        names = P.metric_names(obj.node)
        miss = []
        for n in names:
            target = ds
            if isinstance(obj, Rule) and n in m.recorded and write_ds:
                target = write_ds
            if target in present and n not in present[target]:
                miss.append(n)
        return sorted(miss)

    for obj, ds in _consumers(m):
        names = P.metric_names(obj.node)
        if not names:
            continue
        miss = missing_in(obj, ds)
        if not miss:
            continue
        everything = set(miss) == names
        if isinstance(obj, Rule) and obj.kind == "alert":
            sev = "error" if everything else "warn"
            msg = (f"none of its inputs exist in `{ds}` ({miss}); the alert is vacuous: it can never fire, "
                   f"and its silence carries no information.") if everything else (
                   f"inputs {miss} do not exist in `{ds}`; the branches using them can never fire.")
        elif isinstance(obj, Rule):
            sev = "error" if everything else "warn"
            msg = f"inputs {miss} do not exist in `{ds}`; the recording produces nothing" + (
                "." if everything else " for those branches.")
        else:
            sev = "warn"
            msg = f"series {miss} do not exist in `{ds}`; the panel is {'always empty' if everything else 'partially empty'}."
        out.append(Finding("vacuous-input", sev, _where(obj), msg,
                           "Every formula reads at least one series that exists.",
                           "Fix the producer (scrape/exporter/instrumentation) or delete the formula.",
                           {"missing": miss, "datasource": ds}))
    # records that should exist in the write store but don't
    if write_ds and write_ds in present:
        for r in m.rules:
            if r.kind == "record" and r.name not in present[write_ds] and r.node is not None:
                inputs = P.metric_names(r.node) - m.recorded
                if read_ds in present and inputs and inputs <= present[read_ds]:
                    out.append(Finding(
                        "record-not-materialised", "error", _where(r),
                        f"all inputs exist in `{read_ds}` but `{r.name}` is absent from `{write_ds}`: the "
                        f"evaluation or remote-write path is broken, so every consumer of this record is blind.",
                        "A recording whose inputs exist is materialised in its store.",
                        "Check vmalert remote-write errors and the rule group's last evaluation.",
                        {"inputs": sorted(inputs)}))
    # label collisions: the scraper overwrote a label the formula groups by
    for key, res in answers.items():
        if not key.startswith("collision|"):
            continue
        lab = key.split("|", 1)[1]
        hit = sorted(mt.get("__name__") for mt, v in _vals(res) if v > 0)
        facts.setdefault("collisions", {})[lab] = hit
        if not hit:
            continue
        users = [obj for obj, _ in _consumers(m)
                 if any((isinstance(n, P.Aggregate) and lab in n.grouping) or
                        (isinstance(n, P.Binary) and n.on and lab in n.on)
                        for n in obj.node.walk()) and P.metric_names(obj.node) & set(hit)]
        for obj in users:
            out.append(Finding(
                "label-collision", "error", _where(obj),
                f"groups or joins by `{lab}`, but {sorted(set(hit) & P.metric_names(obj.node))} carry "
                f"`exported_{lab}`: the scraper replaced the object's `{lab}` with its own target label, so "
                f"every series collapses into the exporter's `{lab}` and distinct objects are summed together.",
                "A grouping label describes the measured object, not the scrape target.",
                "Set honorLabels: true on the exporter's scrape (kube-state-metrics, other 'about others' exporters).",
                {"label": lab}))
    # rate windows vs empirical intervals
    from .lint import check_window_vs_scrape
    out.extend(check_window_vs_scrape(m, intervals))
    # histogram thresholds vs bucket layout
    for r in m.rules:
        if r.kind != "alert" or r.node is None:
            continue
        for n in r.node.walk():
            if isinstance(n, P.Binary) and n.op in (">", ">=") and isinstance(P.strip(n.rhs), P.Number):
                lhs = P.strip(n.lhs)
                if isinstance(lhs, P.Call) and lhs.func == "histogram_quantile":
                    thr = P.strip(n.rhs).value
                    for b in P.metric_names(lhs):
                        bl = les.get(b)
                        if not bl:
                            continue
                        top = max(bl)
                        if thr >= top:
                            out.append(Finding(
                                "quantile-threshold-above-top-bucket", "error", _where(r),
                                f"threshold {thr:g} >= highest finite bucket {top:g} of {b}; "
                                f"histogram_quantile saturates at {top:g}, so the alert cannot fire.",
                                "A quantile threshold lies inside the bucket range.", "Add buckets above the threshold."))
                        else:
                            lo = max([x for x in bl if x <= thr], default=0.0)
                            hi = min([x for x in bl if x > thr])
                            out.append(Finding(
                                "quantile-resolution", "info", _where(r),
                                f"threshold {thr:g} sits in bucket ({lo:g}, {hi:g}]; the estimate there is a "
                                f"linear interpolation with worst-case error {hi - lo:g}.",
                                "Alert resolution is bounded by bucket width at the threshold.", "",
                                {"bucket": [lo, hi]}))
    # join coverage
    cov: dict[str, dict] = {}
    for key, res in answers.items():
        if key.startswith("coverage|"):
            _, name, idx, side = key.split("|")
            vals = _vals(res)
            cov.setdefault(f"{name}#{idx}", {})[side] = vals[0][1] if vals else 0.0
    for k, v in cov.items():
        facts["coverage"][k] = v
        name = k.split("#")[0]
        for side, total_k, joined_k in (("left", "lhs", "joined"), ("right", "rhs", "rjoined")):
            total, joined = v.get(total_k, 0.0), v.get(joined_k, 0.0)
            if total > 0 and joined < total:
                out.append(Finding(
                    "join-coverage", "warn", f"rule:{name}",
                    f"only {joined:g} of {total:g} {side}-side series find a partner; the other "
                    f"{total - joined:g} silently vanish from the result instead of showing as unknown.",
                    "A join keeps or explicitly reports every series on both sides.",
                    f"Alert on coverage: count({side}) - count({side} and on(...) other) > 0.",
                    {"side": side, "total": total, "joined": joined}))
    order = {"error": 0, "warn": 1, "info": 2}
    return sorted(out, key=lambda f: (order[f.severity], f.check, f.where)), facts


# ------------------------------------------------------------------ batching
def batch(queries: list[PlannedQuery], prefixes=("coverage|", "collision|")) -> dict[str, str]:
    """Fold probes into one query per datasource.

    Useful when queries are relayed through a rate-limited tool: each probe is
    tagged with a ``probe`` label via label_replace and the results are split
    again by :func:`unbatch`.
    """
    by_ds: dict[str, list[str]] = {}
    for q in queries:
        if not q.id.startswith(prefixes):
            continue
        inner = f"{q.expr} or vector(0)" if q.expr.startswith("count(") else q.expr
        by_ds.setdefault(q.datasource, []).append(
            f'label_replace({inner}, "probe", {json.dumps(q.id)}, "", "")')
    return {ds: " or ".join(parts) for ds, parts in by_ds.items()}


def unbatch(result: list) -> dict[str, list]:
    out: dict[str, list] = {}
    for r in result:
        metric = dict(r.get("metric", {}))
        pid = metric.pop("probe", None)
        if pid:
            out.setdefault(pid, []).append({"metric": metric, "value": r["value"]})
    return out
