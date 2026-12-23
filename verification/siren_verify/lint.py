"""Static checks: properties that must hold for an observation formula to mean
what its name and its consumers assume.

Every check states the property it enforces (``prop``), so a finding is a
falsified claim rather than a style opinion.  Severity:

* ``error``  -- the formula provably cannot do its job (never fires, never
  resolves, reads the wrong store, wrong unit).
* ``warn``   -- the formula is biased or fragile in a quantifiable way.
* ``info``   -- worth knowing; a tradeoff, not a defect.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import promql as P
from .model import Model, Query, Rule, _endpoint

COUNTER_SUFFIXES = ("_total", "_count", "_sum", "_bucket")
COUNTER_FUNCS = {"rate", "increase", "irate", "resets", "increase_pure", "rate_prometheus",
                 "increase_prometheus"}
GAUGE_FUNCS = {"delta", "deriv", "predict_linear", "idelta", "max_over_time", "min_over_time",
               "avg_over_time"}
UNIT_SUFFIXES = {
    "seconds": "s", "milliseconds": "ms", "microseconds": "us", "bytes": "B",
    "ratio": "ratio", "percent": "%", "celsius": "C", "ms": "ms",
}


@dataclass
class Finding:
    check: str
    severity: str
    where: str
    message: str
    prop: str
    fix: str = ""
    evidence: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def metric_unit(name: str) -> Optional[str]:
    base = re.sub(r"_(total|count|sum|bucket)$", "", name)
    for suf, unit in UNIT_SUFFIXES.items():
        if base.endswith("_" + suf):
            return unit
    return None


def _is_counter_name(name: str) -> bool:
    return name.endswith(COUNTER_SUFFIXES)


def _funcs(node: P.Node) -> Iterable[P.Call]:
    return (n for n in node.walk() if isinstance(n, P.Call))


def _where(obj) -> str:
    if isinstance(obj, Rule):
        return f"{obj.kind}:{obj.name}"
    return f"{obj.consumer}:{obj.where}"


# --------------------------------------------------------------- checks
def check_parse(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.parse_error:
            out.append(Finding("parse", "warn", _where(obj), obj.parse_error,
                               "Every formula is inside the verifiable subset.",
                               "Extend the parser or simplify the expression."))
    return out


def check_absence_traps(m: Model) -> list[Finding]:
    """count/sum(...) < k cannot fire when the input set is empty."""
    out = []
    for r in m.rules:
        if r.kind != "alert" or r.node is None:
            continue
        for n in r.node.walk():
            if not isinstance(n, P.Binary) or n.op not in ("<", "<=", "=="):
                continue
            lhs, rhs = P.strip(n.lhs), P.strip(n.rhs)
            if isinstance(lhs, P.Aggregate) and lhs.op in ("count", "sum", "group") and isinstance(rhs, P.Number) \
                    and rhs.value <= 1:
                out.append(Finding(
                    "absence-trap", "error", _where(r),
                    f"`{lhs.op}(...) {n.op} {rhs.value:g}` is evaluated over existing series only; when every "
                    f"input series disappears the aggregation returns an empty vector, not 0, so the alert "
                    f"can never fire for the exact case it is named after.",
                    "An absence alert must produce a series when its input set is empty.",
                    "Compare against an explicit inventory, e.g. `inventory unless on(node) (up{...} == 1)`, "
                    "or add `absent(up{...} == 1)` for the all-gone case.",
                ))
    return out


def check_rate_types(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for c in _funcs(obj.node):
            sels = [s for a in c.args for s in P.selectors(a)]
            for s in sels:
                if not s.name or s.name in m.recorded:
                    continue
                if c.func in COUNTER_FUNCS and not _is_counter_name(s.name):
                    out.append(Finding(
                        "counter-func-on-gauge", "warn", _where(obj),
                        f"`{c.func}({s.name}[..])`: name does not follow counter conventions; "
                        f"reset handling will misread any decrease as a restart.",
                        "rate/increase are only defined on monotone counters.",
                        "Use deriv()/delta() for gauges, or confirm the metric TYPE is counter.",
                    ))
                if c.func in GAUGE_FUNCS and _is_counter_name(s.name) and not s.name.endswith("_bucket"):
                    out.append(Finding(
                        "gauge-func-on-counter", "warn", _where(obj),
                        f"`{c.func}({s.name}[..])` operates on raw counter values; restarts produce "
                        f"negative steps and the result depends on process uptime.",
                        "Gauge functions are applied to gauges; counters go through rate/increase first.",
                        f"Use rate({s.name}[..]) or increase().",
                    ))
    return out


def check_histograms(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for c in _funcs(obj.node):
            if c.func != "histogram_quantile" or len(c.args) < 2:
                continue
            arg = c.args[1]
            labels = P.output_labels(arg)
            if labels is not None and "le" not in labels:
                out.append(Finding(
                    "quantile-without-le", "error", _where(obj),
                    "the aggregation inside histogram_quantile drops `le`, so there are no buckets "
                    "left to interpolate.", "histogram_quantile needs every bucket boundary.",
                    "Keep `le` in the `by (...)` clause."))
            names = P.metric_names(arg)
            if names and not any(n.endswith("_bucket") for n in names):
                out.append(Finding(
                    "quantile-of-non-bucket", "error", _where(obj),
                    f"histogram_quantile over {sorted(names)} which are not `_bucket` series.",
                    "Quantiles are interpolated from cumulative bucket counters.", ""))
            if not any(isinstance(n, P.Call) and n.func in ("rate", "increase") for n in arg.walk()):
                out.append(Finding(
                    "quantile-of-lifetime", "warn", _where(obj),
                    "histogram_quantile over raw cumulative buckets answers 'since process start', "
                    "not 'recently'.", "A windowed quantile needs rate()/increase() of buckets.",
                    "Wrap the buckets in rate(...[5m])."))
            for n in names:
                unit = metric_unit(n)
                if unit and unit != "s" and isinstance(obj, Rule) and obj.kind == "record" \
                        and not re.search(r"(ms|milliseconds|seconds|_s\b|bytes)", obj.name):
                    out.append(Finding(
                        "unit-hidden-in-name", "warn", _where(obj),
                        f"records a quantile of `{n}` (unit {unit}) under a name that carries no unit; "
                        f"sibling latency records are in seconds, so consumers will compare ms with s.",
                        "A derived series keeps the unit of its source visible in its name, or converts.",
                        f"Divide by 1000 and name it `...:seconds:p95_5m`, or put `_ms` in the name."))
    return out


def _threshold_comparisons(node: P.Node):
    for n in node.walk():
        if isinstance(n, P.Binary) and n.op in P.COMPARISONS:
            lhs, rhs = P.strip(n.lhs), P.strip(n.rhs)
            if isinstance(rhs, P.Number) and not isinstance(lhs, P.Number):
                yield n, lhs, rhs.value


def check_units(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for n, lhs, thr in _threshold_comparisons(obj.node):
            names = P.metric_names(lhs)
            units = {metric_unit(x) for x in names} - {None}
            is_ratio_expr = isinstance(lhs, P.Binary) and lhs.op == "/" or any(
                x.endswith(("ratio", ":ratio")) or ":ratio" in x for x in names)
            if (units == {"ratio"} or (is_ratio_expr and not units - {"B", "s"})) and thr > 1 \
                    and not (isinstance(lhs, P.Binary) and lhs.op == "-"):
                out.append(Finding(
                    "ratio-threshold-out-of-range", "error", _where(obj),
                    f"compares a ratio against {thr:g}; a ratio lives in [0, 1].",
                    "Thresholds are in the unit of the compared expression.", "Use a fraction."))
            if units == {"%"} and 0 < thr <= 1:
                out.append(Finding(
                    "percent-threshold-looks-like-ratio", "warn", _where(obj),
                    f"compares a percent metric against {thr:g}.",
                    "Thresholds are in the unit of the compared expression.", "Use 0..100."))
            if units == {"ms"} and 0 < thr < 5:
                out.append(Finding(
                    "ms-threshold-looks-like-seconds", "warn", _where(obj),
                    f"compares a millisecond metric against {thr:g}.",
                    "Thresholds are in the unit of the compared expression.", ""))
    return out


_OP_WINDOW = re.compile(r"(?:rate|ratio|max|min|avg|p\d+_?|increase|sum)_?(\d+[smhd])\b")


def check_record_names(m: Model) -> list[Finding]:
    out = []
    exprs: dict[str, list[Rule]] = {}
    for r in m.rules:
        if r.kind != "record" or r.node is None:
            continue
        exprs.setdefault(" ".join(r.expr.split()), []).append(r)
        if r.name.count(":") < 2 and not r.name.startswith("instance:"):
            out.append(Finding("record-name-grammar", "info", _where(r),
                               "recording name does not follow level:metric:operations.",
                               "A record name describes its aggregation level and operations.", ""))
        ops = r.name.split(":")[-1]
        declared = {P.parse_duration(w) for w in _OP_WINDOW.findall(ops)}
        actual = {s.range for s in P.selectors(r.node) if s.range}
        actual |= {s.range for s in r.node.walk() if isinstance(s, P.Subquery)}
        if declared and actual and not declared & actual:
            out.append(Finding(
                "record-window-mismatch", "error", _where(r),
                f"name declares window {sorted(declared)}s but the expression uses {sorted(actual)}s.",
                "The window in a record name equals the window it computes.", ""))
        if ":ratio" in r.name or r.name.endswith("ratio"):
            top = P.strip(r.node)
            while isinstance(top, P.Call) and top.func in ("label_replace", "clamp", "clamp_max", "clamp_min"):
                top = P.strip(top.args[0])
            bounded = (isinstance(top, P.Binary) and top.op == "/") or (
                isinstance(top, P.Aggregate) and top.op in ("avg", "max", "min")) or isinstance(top, P.Selector)
            if not bounded:
                out.append(Finding("ratio-not-bounded", "warn", _where(r),
                                   "named a ratio but the expression is not a quotient or bounded aggregate.",
                                   "Ratios live in [0,1].", ""))
        alias = P.strip(r.node)
        if isinstance(alias, P.Selector) and alias.name in m.recorded and not alias.matchers:
            out.append(Finding(
                "record-alias", "info", _where(r),
                f"is a pure alias of `{alias.name}`: two names, one meaning, double storage.",
                "One concept has one name.", "Keep one name; migrate consumers."))
    for expr, rs in exprs.items():
        if len(rs) > 1:
            out.append(Finding("record-duplicate", "info", ", ".join(_where(r) for r in rs),
                               "identical expressions recorded under several names.",
                               "One concept has one name.", ""))
    return out


def check_clamp_bias(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for n in obj.node.walk():
            if isinstance(n, P.Binary) and n.op == "/":
                rhs = P.strip(n.rhs)
                if isinstance(rhs, P.Call) and rhs.func == "clamp_min" and len(rhs.args) == 2:
                    eps = P.strip(rhs.args[1])
                    # Only denominators that can legitimately approach 0 (traffic rates) matter;
                    # clamp_min(capacity_bytes, 1) is a divide-by-zero guard with negligible bias.
                    traffic = any(isinstance(x, P.Call) and x.func in COUNTER_FUNCS for x in rhs.args[0].walk())
                    if isinstance(eps, P.Number) and eps.value > 0 and traffic:
                        out.append(Finding(
                            "clamp-denominator-bias", "info", _where(obj),
                            f"x / clamp_min(y, {eps.value:g}) under-reports the ratio by y/{eps.value:g} "
                            f"whenever 0 < y < {eps.value:g}; with y = 0 it reports 0 (\"healthy\") "
                            f"instead of 'undefined'.",
                            "A ratio is either exact or explicitly undefined.",
                            "Prefer `x / (y > 0)` (no data when idle) plus a separate traffic floor; "
                            "keep clamp_min only where 'idle = 0' is the intended reading.",
                            {"epsilon": eps.value}))
    return out


def _avg_targets(node: P.Node):
    for n in node.walk():
        if isinstance(n, P.Aggregate) and n.op in ("avg", "sum"):
            yield n


def check_non_additive(m: Model) -> list[Finding]:
    """avg/sum over ratios or quantiles is not a ratio/quantile of the union."""
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for agg in _avg_targets(obj.node):
            inner = P.strip(agg.expr)
            names = P.metric_names(inner)
            bad = [x for x in names if x in m.recorded and re.search(r"(ratio|p\d\d|quantile)", x)]
            if any(isinstance(n, P.Call) and n.func == "histogram_quantile" for n in inner.walk()):
                bad.append("histogram_quantile(...)")
            if bad:
                out.append(Finding(
                    "non-additive-aggregation", "warn", _where(obj),
                    f"`{agg.op}` over {bad}: the {agg.op} of per-series ratios/quantiles is not the "
                    f"ratio/quantile of the combined population (Simpson's paradox; quantiles do not average).",
                    "Aggregate numerators and denominators (or buckets) first, divide/interpolate last.",
                    "Record the components (`:requests:rate5m`, `:errors:rate5m`, buckets) and derive at read time."))
    return out


def check_label_schema_union(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for n in obj.node.walk():
            if isinstance(n, P.Binary) and n.op == "or":
                lhs, rhs = P.output_labels(n.lhs), P.output_labels(n.rhs)
                if lhs is not None and rhs is not None and lhs != rhs:
                    out.append(Finding(
                        "heterogeneous-or", "info", _where(obj),
                        f"`or` merges label schemas {sorted(lhs)} and {sorted(rhs)}; downstream joins on "
                        f"{sorted(lhs ^ rhs)} silently drop half the result.",
                        "A series family has one label schema.",
                        "label_replace both sides into a common `workload`/`kind` pair."))
    return out


def check_zero_fill(m: Model) -> list[Finding]:
    out = []
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for n in obj.node.walk():
            if isinstance(n, P.Binary) and n.op == "or":
                rhs = P.strip(n.rhs)
                if isinstance(rhs, P.Call) and rhs.func == "vector":
                    out.append(Finding(
                        "zero-fill-masks-absence", "info", _where(obj),
                        "`or vector(0)` shows 0 both when nothing is wrong and when the input series are "
                        "gone; the two states become indistinguishable.",
                        "'Zero' and 'unknown' are different readings.",
                        "Keep the zero fill for display, and pair the panel with a coverage/heartbeat signal."))
    return out


def check_for_durations(m: Model) -> list[Finding]:
    out = []
    for r in m.rules:
        if r.kind != "alert" or not r.for_s or not r.interval:
            continue
        if r.for_s < 2 * r.interval:
            out.append(Finding(
                "for-shorter-than-two-evals", "warn", _where(r),
                f"for={r.for_s:g}s with evaluation every {r.interval:g}s: the alert fires on the "
                f"second evaluation, so one missed scrape or one jittered evaluation decides.",
                "`for` covers at least two evaluations.", ""))
    return out


def check_window_vs_scrape(m: Model, metric_interval: Optional[dict[str, float]] = None) -> list[Finding]:
    """rate windows need >= 4 scrape intervals to survive one missed scrape."""
    out = []
    metric_interval = metric_interval or {}
    for obj in [*m.rules, *m.queries]:
        if obj.node is None:
            continue
        for c in _funcs(obj.node):
            if c.func not in COUNTER_FUNCS:
                continue
            for s in (s for a in c.args for s in P.selectors(a)):
                iv = metric_interval.get(s.name or "")
                if s.range and iv and s.range < 4 * iv:
                    sev = "error" if s.range < 2 * iv else "warn"
                    out.append(Finding(
                        "window-too-short", sev, _where(obj),
                        f"{c.func}({s.name}[{s.range:g}s]) but {s.name} is scraped every {iv:g}s; "
                        f"{s.range / iv:.1f} samples per window ({'empty result' if sev == 'error' else 'one missed scrape drops the series'}).",
                        "A rate window holds at least 4 scrape intervals.",
                        f"Use [{int(4 * iv)}s] or a larger window.",
                        {"interval": iv, "window": s.range}))
    return out


def check_topology(m: Model) -> list[Finding]:
    """Where do recorded series live, and does every consumer read from there?"""
    out = []
    recorded = m.recorded
    for va in m.vmalert:
        rw, ds = va.get("remote_write"), va.get("datasource")
        if rw and re.search(r"/api/v1/write/?$", rw):
            out.append(Finding(
                "remote-write-path", "error", f"VMAlert:{va['name']}",
                f"remoteWrite.url `{rw}` already ends in /api/v1/write; the operator appends the path "
                f"again and every recording is rejected with HTTP 400.",
                "vmalert remoteWrite.url is a base URL.", "Drop the /api/v1/write suffix."))
        if not rw or not ds:
            continue
        rw_ds, read_ds = m.datasource_for_url(rw), m.datasource_for_url(ds)
        if _endpoint(rw) != _endpoint(ds):
            chained = [r for r in m.rules if r.node is not None and P.metric_names(r.node) & recorded]
            for r in chained:
                out.append(Finding(
                    "chained-record-unreadable", "error", _where(r),
                    f"reads recorded series {sorted(P.metric_names(r.node) & recorded)} through the vmalert "
                    f"datasource ({read_ds or ds}), but recordings are written to {rw_ds or rw}; the "
                    f"expression always evaluates to an empty vector.",
                    "A rule only reads series that exist in the store it queries.",
                    "Inline the upstream expression, or point vmalert's datasource at a store that "
                    "contains both raw and recorded series."))
            for q in m.queries:
                if q.node is None:
                    continue
                names = P.metric_names(q.node)
                rec = names & recorded
                # vmalert writes its own alert state next to the recordings.
                raw = names - recorded - {"ALERTS", "ALERTS_FOR_STATE"}
                if rec and q.datasource != rw_ds:
                    out.append(Finding(
                        "consumer-reads-wrong-store", "error", _where(q),
                        f"queries recorded series {sorted(rec)} on datasource `{q.datasource}`, but they are "
                        f"written to `{rw_ds}`.", "Consumers read derived series where they are written.",
                        f"Set the panel/query datasource to `{rw_ds}`."))
                if raw and rw_ds and q.datasource == rw_ds:
                    out.append(Finding(
                        "consumer-reads-raw-from-derived-store", "error", _where(q),
                        f"queries raw series {sorted(raw)} on `{rw_ds}`, which only holds recordings.",
                        "Consumers read raw series from the raw store.", ""))
    for q in m.queries:
        if q.consumer == "grafana-alert" and (q.no_data_state or "").lower() == "ok":
            out.append(Finding(
                "no-data-means-healthy", "warn", _where(q),
                "noDataState: OK turns 'the pipeline is broken' into 'the service is fine'. If the "
                "queried series stop existing, this alert is silently disarmed.",
                "Absence of evidence is surfaced, not treated as health.",
                "Use NoData (or Alerting) and route it to the observability owner; pair with a "
                "pipeline heartbeat alert."))
    return out


# Exporters that describe *other* objects: their `namespace`/`pod`/`service`
# labels are about the measured object and must survive the scrape.
ABOUT_OTHERS_EXPORTERS = ("kube-state-metrics", "opencost", "event-exporter", "x509-certificate-exporter")


def check_honor_labels(m: Model) -> list[Finding]:
    out = []
    for name, d in m.scrape_specs.items():
        spec = d["spec"]
        if d["kind"] not in ("VMServiceScrape", "VMPodScrape", "ServiceMonitor", "PodMonitor"):
            continue  # node/static targets carry no namespace/pod target labels to collide with
        values = " ".join(str(v) for v in ((spec.get("selector") or {}).get("matchLabels") or {}).values())
        if not any(x in values for x in ABOUT_OTHERS_EXPORTERS):
            continue
        eps = spec.get("endpoints") or spec.get("podMetricsEndpoints") or [spec]
        if not all(e.get("honorLabels") for e in eps):
            out.append(Finding(
                "scrape-overwrites-object-labels", "error", f"{d['kind']}:{name}",
                "scrapes an exporter that reports about other objects without honorLabels: the target's own "
                "`namespace`/`service`/`pod` replace the object's, which move to `exported_*`. Every "
                "`by (namespace)` over these series collapses into the exporter's namespace.",
                "A grouping label describes the measured object, not the scrape target.",
                "Set `honorLabels: true` on the endpoint (and keep the target labels under other names "
                "via relabelling if they are needed)."))
    return out


ALL_STATIC = [
    check_honor_labels,
    check_parse, check_absence_traps, check_rate_types, check_histograms, check_units,
    check_record_names, check_clamp_bias, check_zero_fill, check_non_additive, check_label_schema_union,
    check_for_durations, check_topology,
]


def run(m: Model, metric_interval: Optional[dict[str, float]] = None) -> list[Finding]:
    out: list[Finding] = []
    for check in ALL_STATIC:
        out.extend(check(m))
    out.extend(check_window_vs_scrape(m, metric_interval))
    order = {"error": 0, "warn": 1, "info": 2}
    return sorted(out, key=lambda f: (order[f.severity], f.check, f.where))
