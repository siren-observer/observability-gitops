"""Differential testing against real engines, with known ground truth.

Three-way comparison for each scenario:

    truth  (latent events)   vs   engine (VictoriaMetrics / promtool)   vs   model (semantics.py)

* engine vs truth  -> the *measurement error* of the formula, per scenario class
* model  vs engine -> whether our reference model is faithful (verifies the verifier)

Engines are optional binaries. VictoriaMetrics is driven over HTTP (import,
then instant query with the vmalert default ``step=5m``); Prometheus is driven
through ``promtool test rules``: we pass a deliberately wrong expectation and
parse the ``got:`` line, which gives exact Prometheus evaluation without a
server.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import statistics
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import semantics as S

HORIZON = 1200  # seconds of synthetic history per scenario
WINDOW = 300
EVAL_T = 1080  # evaluation time within the horizon


# ------------------------------------------------------------------ scenarios
@dataclass
class Scenario:
    name: str
    cls: str
    series: dict[str, S.Samples]               # metric selector text -> samples (relative seconds)
    truth: float                               # true answer of the probe
    expr: str                                  # probe expression (single-series result)
    notes: dict = field(default_factory=dict)


def _counter_scenario(i: int, cls: str, rng: random.Random) -> Scenario:
    interval = 30
    rate = {"steady": 1.0, "low-rate": 0.01, "reset": 1.0, "missed-scrapes": 1.0,
            "born-in-window": 1.0, "big-start-born-in-window": 1.0, "jitter": 1.0}[cls]
    events = S.poisson_events(rate, 0, HORIZON, rng)
    resets = []
    if cls == "reset":
        resets = [rng.uniform(EVAL_T - WINDOW + 30, EVAL_T - 30)]
    start_value = 0.0
    born = None
    if cls in ("born-in-window", "big-start-born-in-window"):
        born = rng.uniform(EVAL_T - WINDOW + 20, EVAL_T - 120)
        events = [e for e in events if e >= born]
        if cls == "big-start-born-in-window":
            start_value = float(rng.randint(10_000, 1_000_000))
    truth = S.CounterTruth(events, resets, start_value)
    jitter = 4.0 if cls == "jitter" else 0.0
    miss = 0.25 if cls == "missed-scrapes" else 0.0
    samples = S.scrape(truth, 0, HORIZON, interval, rng, jitter=jitter, miss_prob=miss, born=born)
    samples = [(float(round(t)), v) for t, v in samples]  # integer seconds (promtool grid)
    dedup: dict[float, float] = {}
    for t, v in samples:
        dedup[t] = v
    samples = sorted(dedup.items())
    true_inc = truth.increase(EVAL_T - WINDOW, EVAL_T)
    if resets:
        # events lost between the last pre-reset scrape and the reset are real
        # events, but no sampler can see them; keep them in truth on purpose.
        pass
    return Scenario(f"{cls}-{i}", cls, {f'c{{s="{i}"}}': samples}, true_inc,
                    f'sum(increase(c{{s="{i}"}}[{WINDOW}s]))',
                    {"rate": rate, "start_value": start_value})


def counter_scenarios(n_per_class: int = 25, seed: int = 7) -> list[Scenario]:
    rng = random.Random(seed)
    out = []
    i = 0
    for cls in ("steady", "low-rate", "jitter", "missed-scrapes", "reset", "born-in-window",
                "big-start-born-in-window"):
        for _ in range(n_per_class):
            out.append(_counter_scenario(i, cls, rng))
            i += 1
    return out


DEFAULT_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10]
COARSE_BUCKETS = [0.1, 0.5, 1, 5]


def histogram_scenarios(n: int = 20, seed: int = 11) -> list[Scenario]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        layout = DEFAULT_BUCKETS if i % 2 == 0 else COARSE_BUCKETS
        mu, sigma = rng.uniform(-3.5, -0.5), rng.uniform(0.3, 1.2)
        obs_t = sorted(rng.uniform(0, HORIZON) for _ in range(rng.randint(2000, 6000)))
        obs = {t: rng.lognormvariate(mu, sigma) for t in obs_t}
        les = sorted(layout) + [math.inf]
        series = {}
        for le in les:
            label = "+Inf" if math.isinf(le) else repr(float(le)).rstrip("0").rstrip(".")
            samples = []
            for t in range(15, HORIZON + 1, 30):
                samples.append((float(t), float(sum(1 for ot, v in obs.items() if ot <= t and v <= le))))
            series[f'h_bucket{{s="{i}",le="{label}"}}'] = samples
        window_obs = [v for t, v in obs.items() if EVAL_T - WINDOW < t <= EVAL_T]
        tq = S.true_quantile(window_obs, 0.95)
        lo, hi = S.bucket_bracket(0.95, window_obs, layout)
        out.append(Scenario(f"hist-{i}", "coarse" if layout is COARSE_BUCKETS else "default", series, tq,
                            f'histogram_quantile(0.95, sum by (le) (rate(h_bucket{{s="{i}"}}[{WINDOW}s])))',
                            {"bracket": [lo, hi], "layout": layout}))
    return out


def le_split_scenario() -> Scenario:
    """Two producers spell the same bound differently: '1' vs '1.0'."""
    series = {}
    for prod, spelling in (("a", "1"), ("b", "1.0")):
        series[f'hs_bucket{{p="{prod}",le="0.5"}}'] = [(float(t), t / 30 * 1.0) for t in range(0, HORIZON + 1, 30)]
        series[f'hs_bucket{{p="{prod}",le="{spelling}"}}'] = [(float(t), t / 30 * 2.0) for t in range(0, HORIZON + 1, 30)]
        series[f'hs_bucket{{p="{prod}",le="+Inf"}}'] = [(float(t), t / 30 * 4.0) for t in range(0, HORIZON + 1, 30)]
    # truth: per producer 25% <=0.5, 50% <=1, 100% <=Inf; p75 lies at the Inf bucket -> top finite bound 1
    return Scenario("le-split", "le-split", series, 1.0,
                    f"histogram_quantile(0.5, sum by (le) (rate(hs_bucket{{}}[{WINDOW}s])))",
                    {"explanation": "median of merged producers is exactly 1.0 (rank 0.5 hits the le=1 bucket edge)"})


def absence_scenario() -> Scenario:
    series = {'up{service="other",node="n1"}': [(float(t), 1.0) for t in range(0, HORIZON + 1, 30)]}
    return Scenario("absence", "absence", series, 1.0,
                    'count by (node) (up{service="cilium-agent"} == 1) < 1',
                    {"explanation": "cilium-agent is gone everywhere; an absence alert should produce a series"})


# ------------------------------------------------------------------ engines
class VictoriaMetrics:
    def __init__(self, url: str, step: str = "5m"):
        self.url = url.rstrip("/")
        self.step = step
        self.base = (int(time.time()) // 3600 - 3) * 3600  # 3h ago, hour-aligned
        # A unique label per run: re-importing identical samples would create
        # duplicate points (no dedup on a test instance) and change results.
        self.run_id = f"{time.time_ns():x}"

    def scoped(self, expr: str) -> str:
        return re.sub(r'\b(c|h_bucket|hs_bucket|up)\{', lambda m: f'{m.group(1)}{{run="{self.run_id}",', expr)

    def load(self, scenarios: list[Scenario]) -> None:
        lines = []
        for sc in scenarios:
            for sel, samples in sc.series.items():
                name, labels = _split_selector(sel)
                lines.append(json.dumps({
                    "metric": {"__name__": name, **labels, "run": self.run_id},
                    "values": [v for _, v in samples],
                    "timestamps": [int((self.base + t) * 1000) for t, _ in samples],
                }))
        req = urllib.request.Request(f"{self.url}/api/v1/import", data="\n".join(lines).encode(), method="POST")
        urllib.request.urlopen(req, timeout=60).read()
        urllib.request.urlopen(urllib.request.Request(f"{self.url}/internal/force_flush", data=b"", method="POST"), timeout=60).read()

    def query(self, expr: str, t_rel: float) -> list[tuple[dict, float]]:
        q = urllib.parse.urlencode({"query": self.scoped(expr), "time": self.base + t_rel, "step": self.step})
        with urllib.request.urlopen(f"{self.url}/api/v1/query?{q}", timeout=60) as resp:
            body = json.load(resp)
        return [(r["metric"], float(r["value"][1])) for r in body["data"]["result"]]


class Promtool:
    """Exact Prometheus evaluation through ``promtool test rules``."""

    GOT = re.compile(r"got:\s*(.*)")

    def __init__(self, binary: str):
        self.binary = binary

    def query_many(self, scenarios: list[Scenario], t_rel: float) -> dict[str, Optional[float]]:
        out = {}
        for sc in scenarios:
            out[sc.name] = self._one(sc, t_rel)
        return out

    def _one(self, sc: Scenario, t_rel: float) -> Optional[float]:
        series = []
        for sel, samples in sc.series.items():
            grid = {int(t): v for t, v in samples}
            last = max(grid)
            toks = [(_fmt(grid[s]) if s in grid else "_") for s in range(0, last + 1)]
            series.append({"series": sel, "values": " ".join(toks)})
        test = {
            "rule_files": ["rules.yaml"], "evaluation_interval": "1s",
            "tests": [{"interval": "1s", "input_series": series,
                       "promql_expr_test": [{"expr": sc.expr, "eval_time": f"{int(t_rel)}s",
                                             "exp_samples": [{"labels": "{}", "value": -12345}]}]}],
        }
        with tempfile.TemporaryDirectory() as d:
            Path(d, "rules.yaml").write_text("groups: []\n")
            Path(d, "t.yaml").write_text(json.dumps(test))
            res = subprocess.run([self.binary, "test", "rules", "t.yaml"], cwd=d, capture_output=True,
                                 text=True, timeout=120)
        text = res.stdout + res.stderr
        m = self.GOT.search(text)
        if not m:
            return None
        got = m.group(1).strip()
        if got in ("[]", "{}", ""):
            return None
        nums = re.findall(r"\}\s*([-+0-9.eE]+|NaN|[+-]?Inf)", got)
        if not nums:
            return None
        return float(nums[0])


def _fmt(v: float) -> str:
    return repr(float(v)) if not float(v).is_integer() else str(int(v))


def _split_selector(sel: str) -> tuple[str, dict[str, str]]:
    m = re.fullmatch(r"([a-zA-Z_:][a-zA-Z0-9_:]*)\{(.*)\}", sel)
    if not m:
        return sel, {}
    labels = dict(re.findall(r'([a-zA-Z_][a-zA-Z0-9_]*)="([^"]*)"', m.group(2)))
    return m.group(1), labels


# ------------------------------------------------------------------ models
def model_counter(sc: Scenario, flavor: str, max_prev: float = 300.0) -> Optional[float]:
    samples = next(iter(sc.series.values()))
    if flavor == "vm":
        return S.vm_increase(samples, EVAL_T, WINDOW, max_prev)
    return S.prom_increase(samples, EVAL_T, WINDOW)


# ------------------------------------------------------------------ report
def _stats(errors: list[float]) -> dict:
    if not errors:
        return {"n": 0}
    abs_e = sorted(abs(e) for e in errors)
    return {
        "n": len(errors),
        "bias": round(statistics.fmean(errors), 4),
        "mean_abs": round(statistics.fmean(abs_e), 4),
        "p95_abs": round(abs_e[min(len(abs_e) - 1, int(0.95 * len(abs_e)))], 4),
        "max_abs": round(abs_e[-1], 4),
    }


def run(vm_url: Optional[str], promtool: Optional[str], n_per_class: int = 25) -> dict:
    report: dict = {"window_s": WINDOW, "eval_t": EVAL_T, "classes": {}, "histograms": {}, "edge_cases": {}}
    counters = counter_scenarios(n_per_class)
    hists = histogram_scenarios()
    edges = [le_split_scenario(), absence_scenario()]
    vm = VictoriaMetrics(vm_url) if vm_url else None
    pt = Promtool(promtool) if promtool else None
    if vm:
        vm.load(counters + hists + edges)
    pt_counter = pt.query_many(counters, EVAL_T) if pt else {}
    by_cls: dict[str, dict[str, list]] = {}
    for sc in counters:
        d = by_cls.setdefault(sc.cls, {k: [] for k in (
            "vm_rel", "prom_rel", "vm_model_gap", "prom_model_gap", "vm_missing", "prom_missing",
            "vm_model_rel", "prom_model_rel")})
        denom = max(sc.truth, 1.0)
        mv, mp = model_counter(sc, "vm"), model_counter(sc, "prom")
        if mv is not None:
            d["vm_model_rel"].append((mv - sc.truth) / denom)
        if mp is not None:
            d["prom_model_rel"].append((mp - sc.truth) / denom)
        if vm:
            r = vm.query(sc.expr, EVAL_T)
            if r:
                v = r[0][1]
                d["vm_rel"].append((v - sc.truth) / denom)
                if mv is not None:
                    d["vm_model_gap"].append(v - mv)
            else:
                d["vm_missing"].append(sc.name)
        if pt:
            v = pt_counter.get(sc.name)
            if v is not None:
                d["prom_rel"].append((v - sc.truth) / denom)
                if mp is not None:
                    d["prom_model_gap"].append(v - mp)
            else:
                d["prom_missing"].append(sc.name)
    for cls, d in by_cls.items():
        report["classes"][cls] = {
            "victoriametrics_vs_truth": _stats(d["vm_rel"]),
            "prometheus_vs_truth": _stats(d["prom_rel"]),
            "vm_model_vs_truth": _stats(d["vm_model_rel"]),
            "prom_model_vs_truth": _stats(d["prom_model_rel"]),
            "vm_model_vs_engine": _stats(d["vm_model_gap"]),
            "prom_model_vs_engine": _stats(d["prom_model_gap"]),
            "vm_empty": len(d["vm_missing"]), "prom_empty": len(d["prom_missing"]),
        }
    # histograms
    pt_hist = pt.query_many(hists, EVAL_T) if pt else {}
    for layout in ("default", "coarse"):
        rows = [sc for sc in hists if sc.cls == layout]
        rel_vm, rel_pt, inside_vm, inside_pt, width = [], [], 0, 0, []
        for sc in rows:
            lo, hi = sc.notes["bracket"]
            width.append((hi - lo) / sc.truth if sc.truth and not math.isinf(hi) else math.inf)
            if vm:
                r = vm.query(sc.expr, EVAL_T)
                if r:
                    v = r[0][1]
                    rel_vm.append((v - sc.truth) / sc.truth)
                    inside_vm += int(lo <= v <= hi or (math.isinf(hi) and v >= lo))
            if pt:
                v = pt_hist.get(sc.name)
                if v is not None:
                    rel_pt.append((v - sc.truth) / sc.truth)
                    inside_pt += int(lo <= v <= hi or (math.isinf(hi) and v >= lo))
        report["histograms"][layout] = {
            "n": len(rows),
            "victoriametrics_rel_error": _stats(rel_vm),
            "prometheus_rel_error": _stats(rel_pt),
            "vm_inside_true_bucket": inside_vm,
            "prom_inside_true_bucket": inside_pt,
            "median_bucket_width_rel": round(statistics.median(width), 3) if width else None,
        }
    for sc in edges:
        entry = {"truth": sc.truth, "expr": sc.expr, **sc.notes}
        if vm:
            entry["victoriametrics"] = [v for _, v in vm.query(sc.expr, EVAL_T)]
        if pt:
            entry["prometheus"] = pt.query_many([sc], EVAL_T)[sc.name]
        report["edge_cases"][sc.name] = entry
    return report
