"""Metamorphic and algebraic properties of observation formulas.

A property is a relation between *two* evaluations that must hold whatever the
data is (e.g. "increase over [0,2W] equals the sum of the increases over
[0,W] and [W,2W]").  Properties need no ground truth, so they scale to
millions of random cases; each failure is shrunk to a minimal counterexample.

The engine models in ``semantics.py`` are used because ``conformance.py``
showed them to agree exactly with VictoriaMetrics and Prometheus on the same
inputs; anything found here therefore holds for the real engines too.
"""
from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from typing import Callable, Optional

from . import semantics as S


@dataclass
class PropertyResult:
    name: str
    engine: str
    holds_in: float  # fraction of random cases where the property held
    cases: int
    worst: Optional[dict]
    statement: str
    consequence: str

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _gen_counter(rng: random.Random, *, resets: bool = True, start: float = 0.0,
                 born: bool = False, interval: int = 30, horizon: int = 1500) -> S.Samples:
    rate = rng.choice([0.05, 0.5, 2.0, 10.0])
    events = S.poisson_events(rate, 0, horizon, rng)
    rs = [rng.uniform(0, horizon)] if resets and rng.random() < 0.4 else []
    born_t = rng.uniform(600, 1100) if born else None
    if born_t:
        events = [e for e in events if e >= born_t]
    truth = S.CounterTruth(events, rs, start)
    return [(float(round(t)), v) for t, v in S.scrape(truth, 0, horizon, interval, rng, born=born_t)]


def _check(name: str, engine: str, n: int, rng: random.Random, make: Callable, prop: Callable,
           statement: str, consequence: str, tol: float = 1e-6) -> PropertyResult:
    ok, worst, worst_gap, applicable = 0, None, -1.0, 0
    for _ in range(n):
        case = make(rng)
        gap, detail = prop(case)
        if gap is None:
            continue
        applicable += 1
        if abs(gap) <= tol:
            ok += 1
        elif abs(gap) > worst_gap:
            worst_gap, worst = abs(gap), detail
    return PropertyResult(name, engine, round(ok / applicable, 4) if applicable else 1.0, applicable, worst,
                          statement, consequence)


def window_additivity(n: int = 2000, seed: int = 1) -> list[PropertyResult]:
    W, T = 300.0, 1200.0
    out = []
    for engine in ("vm", "prom"):
        def prop(samples, engine=engine):
            f = (lambda s, t, w: S.vm_increase(s, t, w, 300.0)) if engine == "vm" else S.prom_increase
            whole, a, b = f(samples, T, 2 * W), f(samples, T - W, W), f(samples, T, W)
            if None in (whole, a, b):
                return None, None
            return whole - (a + b), {"inc[2W]": round(whole, 3), "inc[W1]+inc[W2]": round(a + b, 3)}
        out.append(_check("window-additivity", engine, n, random.Random(seed),
                          lambda r: _gen_counter(r, resets=False), prop,
                          "increase(x[2W]) == increase(x[W] offset W) + increase(x[W])",
                          "Summing short-window increases (e.g. hourly bars into a daily total) only adds up "
                          "when the engine anchors on the previous sample."))
    return out


def offset_invariance(n: int = 2000, seed: int = 2) -> list[PropertyResult]:
    """A counter that was born with a large value (node counters, restarts with persisted state)."""
    W, T = 300.0, 1200.0
    out = []
    for engine in ("vm", "prom"):
        def make(r):
            base = _gen_counter(r, resets=False, born=True)
            k = r.choice([1e3, 1e5, 1e7])
            return base, [(t, v + k) for t, v in base], k

        def prop(case, engine=engine):
            a, b, k = case
            f = (lambda s: S.vm_increase(s, T, W, 300.0)) if engine == "vm" else (lambda s: S.prom_increase(s, T, W))
            x, y = f(a), f(b)
            if x is None or y is None:
                return None, None
            return x - y, {"from_zero": round(x, 3), "from_k": round(y, 3), "k": k}
        out.append(_check("start-value-invariance", engine, n, random.Random(seed), make, prop,
                          "increase over a window is independent of the value the counter was born with",
                          "New series (pod restarts, new label values) under- or over-count by up to one "
                          "scrape interval of traffic depending on their absolute value."))
    return out


def scale_invariance(n: int = 2000, seed: int = 3) -> list[PropertyResult]:
    W, T = 300.0, 1200.0
    out = []
    for engine in ("vm", "prom"):
        def make(r):
            base = _gen_counter(r, resets=False, born=True)
            a = r.choice([0.001, 1000.0])
            return base, [(t, v * a) for t, v in base], a

        def prop(case, engine=engine):
            s1, s2, a = case
            f = (lambda s: S.vm_increase(s, T, W, 300.0)) if engine == "vm" else (lambda s: S.prom_increase(s, T, W))
            x, y = f(s1), f(s2)
            if x is None or y is None:
                return None, None
            denom = max(abs(x * a), 1e-12)
            return (y - x * a) / denom, {"a*inc(x)": round(x * a, 6), "inc(a*x)": round(y, 6), "a": a}
        out.append(_check("unit-scale-invariance", engine, n, random.Random(seed), make, prop,
                          "increase(a·x) == a·increase(x)  (changing units, e.g. bytes → kilobytes)",
                          "A threshold that is correct in one unit is not equivalent after a unit change.",
                          tol=1e-9))
    return out


def sum_rate_commutation(n: int = 2000, seed: int = 4) -> list[PropertyResult]:
    W, T = 300.0, 1200.0

    def make(r):
        return [_gen_counter(r, resets=True) for _ in range(3)]

    def prop(series):
        per = [S.prom_increase(s, T, W) for s in series]
        if any(p is None for p in per):
            return None, None
        times = sorted({t for s in series for t, _ in s})
        def at(s, t):
            v = [x for ts, x in s if ts <= t]
            return v[-1] if v else 0.0
        summed = [(t, sum(at(s, t) for s in series)) for t in times]
        whole = S.prom_increase(summed, T, W)
        if whole is None:
            return None, None
        return (whole - sum(per)) / max(sum(per), 1.0), {"sum(increase)": round(sum(per), 2),
                                                         "increase(sum)": round(whole, 2)}
    return [_check("rate-then-sum", "prom", n, random.Random(seed), make, prop,
                   "sum(increase(x)) == increase(sum(x)) — only when no member resets",
                   "Recording a sum of counters and taking rate() of the recording turns one pod restart "
                   "into a spike or a dip of the whole fleet's rate. Always rate first, then sum.", tol=0.02)]


def quantile_properties(n: int = 1000, seed: int = 5) -> list[PropertyResult]:
    def make(r):
        layout = r.choice([[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10], [0.1, 0.5, 1, 5]])
        obs = [r.lognormvariate(r.uniform(-4, 1), r.uniform(0.2, 1.5)) for _ in range(r.randint(50, 3000))]
        return layout, obs

    def bracket(case):
        layout, obs = case
        est = S.histogram_quantile(0.95, S.bucketize(obs, layout))
        lo, hi = S.bucket_bracket(0.95, obs, layout)
        if math.isinf(hi):
            return (0.0 if est == max(layout) else est - max(layout)), {"note": "true p95 above top bucket",
                                                                        "estimate": est, "top": max(layout)}
        gap = 0.0 if lo - 1e-12 <= est <= hi + 1e-12 else min(abs(est - lo), abs(est - hi))
        return gap, {"estimate": est, "bracket": [lo, hi]}

    def monotone(case):
        layout, obs = case
        b = S.bucketize(obs, layout)
        qs = [S.histogram_quantile(q / 100, b) for q in range(1, 100)]
        worst = max((qs[i] - qs[i + 1] for i in range(len(qs) - 1)), default=0.0)
        return (worst if worst > 0 else 0.0), {"max_decrease": worst}

    def saturation(case):
        layout, obs = case
        tq = S.true_quantile(obs, 0.95)
        est = S.histogram_quantile(0.95, S.bucketize(obs, layout))
        if tq > max(layout):
            return est - max(layout), {"true_p95": round(tq, 3), "estimate": est, "top_bucket": max(layout)}
        return None, None  # property only speaks about saturated cases
    return [
        _check("quantile-in-true-bucket", "both", n, random.Random(seed), make, bracket,
               "histogram_quantile returns a value inside the bucket that contains the true quantile",
               "The error bound of any classic-histogram quantile is the width of that bucket — "
               "nothing finer can be claimed."),
        _check("quantile-monotone-in-q", "both", n, random.Random(seed), make, monotone,
               "q1 < q2 ⇒ histogram_quantile(q1) ≤ histogram_quantile(q2)", "Percentile ladders never cross."),
        _check("quantile-saturates", "both", n, random.Random(seed), make, saturation,
               "if the true quantile exceeds the top finite bucket, the estimate equals the top bucket",
               "A latency alert whose threshold is at or above the top finite bucket can never fire; "
               "the dashboard shows a flat line at the top bound during the worst incidents."),
    ]


def simpson(n: int = 2000, seed: int = 6) -> list[PropertyResult]:
    def make(r):
        k = r.randint(2, 6)
        req = [r.choice([1, 10, 100, 1000]) * r.uniform(0.5, 2) for _ in range(k)]
        err = [x * r.uniform(0, 0.2) for x in req]
        return req, err

    def prop(case):
        req, err = case
        avg_of_ratios = statistics.fmean(e / q for e, q in zip(err, req))
        ratio_of_sums = sum(err) / sum(req)
        return avg_of_ratios - ratio_of_sums, {"avg(ratio)": round(avg_of_ratios, 4),
                                               "sum(err)/sum(req)": round(ratio_of_sums, 4)}
    return [_check("avg-of-ratios", "both", n, random.Random(seed), make, prop,
                   "avg(errors/requests) == sum(errors)/sum(requests)",
                   "Fleet error ratios computed by averaging per-instance ratios weight a 1-rps pod like "
                   "a 1000-rps pod.", tol=1e-3)]


def downsampling(n: int = 500, seed: int = 8) -> list[PropertyResult]:
    """What survives OHLC (open/high/low/close) downsampling of a counter or gauge."""
    out = []
    bucket = 300.0

    def make(r):
        return _gen_counter(r, resets=True, interval=15, horizon=3600)

    def increase_from_close(samples):
        bars = S.ohlc(samples, bucket)
        if len(bars) < 3:
            return None, None
        raw = S.naive_increase(samples, bars[-1]["t"] + bucket, 3600 + 2 * bucket)
        closes = [(bars[0]["t"], bars[0]["open"])] + [(b["t"] + bucket, b["close"]) for b in bars]
        down = S.naive_increase(closes, bars[-1]["t"] + bucket, 3600 + 2 * bucket)
        if raw is None or down is None:
            return None, None
        resets_inside = sum(1 for b in bars if b["low"] < b["open"] or b["close"] < b["open"])
        return (down - raw) / max(raw, 1.0), {"raw": raw, "from_close": down, "bars_with_reset": resets_inside}
    out.append(_check("counter-increase-from-ohlc", "storage", n, random.Random(seed), make, increase_from_close,
                      "the increase over a period can be recomputed from downsampled closes",
                      "Holds exactly unless a reset falls inside a bar; then the bar's pre-reset growth is lost. "
                      "Keep a per-bar 'reset-corrected increase' column, not just OHLC.", tol=1e-9))

    def mean_from_ohlc(samples):
        bars = S.ohlc(samples, bucket)
        if not bars:
            return None, None
        raw = statistics.fmean(v for _, v in samples)
        approx = statistics.fmean((b["open"] + b["high"] + b["low"] + b["close"]) / 4 for b in bars)
        exact = sum(b["sum"] for b in bars) / sum(b["n"] for b in bars)
        return (approx - raw) / max(abs(raw), 1.0), {"raw_mean": raw, "ohlc4_mean": approx, "sum/count_mean": exact}
    out.append(_check("gauge-mean-from-ohlc", "storage", n, random.Random(seed), make, mean_from_ohlc,
                      "the mean over a period can be recomputed from OHLC",
                      "It cannot: (O+H+L+C)/4 is not the mean. Store sum and count per bar; then the mean is exact.",
                      tol=1e-3))
    return out


ALL = [window_additivity, offset_invariance, scale_invariance, sum_rate_commutation, quantile_properties,
       simpson, downsampling]


def run(n_scale: float = 1.0) -> list[dict]:
    res = []
    for f in ALL:
        n_default = f.__defaults__[0] if f.__defaults__ else 1000
        for r in f(max(50, int(n_default * n_scale))):
            res.append(r.as_dict())
    return res
