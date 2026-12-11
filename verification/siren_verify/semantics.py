"""Reference semantics and synthetic ground truth.

Three layers are kept deliberately separate, because verification is about
comparing them:

* ``truth_*``   -- what actually happened (the latent event process).
* ``prom_*``    -- a model of Prometheus' documented algorithm.
* ``vm_*``      -- a model of VictoriaMetrics/MetricsQL's algorithm.

The models are themselves verified against the real engines by
``conformance.py``; nothing here is trusted on its own.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Optional, Sequence

Samples = list[tuple[float, float]]  # (unix seconds, value)


# ------------------------------------------------------------ ground truth
@dataclass
class CounterTruth:
    """A counter driven by a known event stream, observed by a scraper."""

    events: list[float]                    # event timestamps (each +1)
    resets: list[float] = field(default_factory=list)  # process restarts
    start_value: float = 0.0               # value at series birth (e.g. node counters)

    def value_at(self, t: float) -> float:
        last_reset = max([r for r in self.resets if r <= t], default=None)
        base = self.start_value if last_reset is None else 0.0
        lo = last_reset if last_reset is not None else -math.inf
        return base + sum(1 for e in self.events if lo < e <= t)

    def increase(self, t0: float, t1: float) -> float:
        """True number of events in (t0, t1]."""
        return float(sum(1 for e in self.events if t0 < e <= t1))


def poisson_events(rate: float, t0: float, t1: float, rng: random.Random) -> list[float]:
    out, t = [], t0
    if rate <= 0:
        return out
    while True:
        t += rng.expovariate(rate)
        if t > t1:
            return out
        out.append(t)


def scrape(truth: CounterTruth, t0: float, t1: float, interval: float, rng: random.Random,
           jitter: float = 0.0, miss_prob: float = 0.0, born: Optional[float] = None,
           died: Optional[float] = None) -> Samples:
    """Sample a counter the way a scraper does (jitter, missed scrapes, birth/death)."""
    out: Samples = []
    t = t0 + rng.uniform(0, interval)  # random phase
    while t <= t1:
        ts = t + (rng.uniform(-jitter, jitter) if jitter else 0.0)
        alive = (born is None or ts >= born) and (died is None or ts <= died)
        if alive and rng.random() >= miss_prob:
            out.append((round(ts, 3), truth.value_at(ts)))
        t += interval
    return out


# ------------------------------------------------------------ Prometheus model
def _window(samples: Samples, t_end: float, rng_s: float, left_open: bool = True) -> Samples:
    t_start = t_end - rng_s
    if left_open:
        return [(t, v) for t, v in samples if t_start < t <= t_end]
    return [(t, v) for t, v in samples if t_start <= t <= t_end]


def prom_increase(samples: Samples, t_end: float, rng_s: float, is_rate: bool = False,
                  is_counter: bool = True) -> Optional[float]:
    """Prometheus ``extrapolatedRate`` (promql/functions.go), v2.x/v3.x shape."""
    w = _window(samples, t_end, rng_s)
    if len(w) < 2:
        return None
    t_start = t_end - rng_s
    first_t, first_v = w[0]
    last_t, last_v = w[-1]
    result = last_v - first_v
    if is_counter:
        prev = first_v
        for _, v in w[1:]:
            if v < prev:
                result += prev
            prev = v
    dur_start = first_t - t_start
    dur_end = t_end - last_t
    sampled = last_t - first_t
    avg = sampled / (len(w) - 1)
    threshold = avg * 1.1
    # Order matters (verified against promtool): first decide whether the
    # series starts inside the window, then clamp at the counter's zero point.
    if dur_start >= threshold:
        dur_start = avg / 2
    if is_counter and result > 0 and first_v >= 0:
        dur_zero = sampled * (first_v / result)
        if dur_zero < dur_start:
            dur_start = dur_zero
    if dur_end >= threshold:
        dur_end = avg / 2
    extrap = sampled + dur_start + dur_end
    factor = extrap / sampled
    if is_rate:
        factor /= rng_s
    return result * factor


# ------------------------------------------------------------ VictoriaMetrics model
def vm_remove_resets(values: list[float]) -> list[float]:
    out, corr, prev = [], 0.0, values[0] if values else 0.0
    for v in values:
        d = v - prev
        if d < 0:
            corr += (prev - v) if (-d * 8) < prev else prev  # "partial reset" heuristic
        prev = v
        out.append(v + corr)
    return out


def vm_increase(samples: Samples, t_end: float, rng_s: float, max_prev: float) -> Optional[float]:
    """MetricsQL ``increase`` (rollupDelta over reset-corrected values).

    ``max_prev`` is how far before the window a previous sample may be taken
    (vmalert: ``-datasource.queryStep``, default 5m, for instant queries).
    """
    if not samples:
        return None
    ts = [t for t, _ in samples]
    vals = vm_remove_resets([v for _, v in samples])
    t_start = t_end - rng_s
    idx = [i for i, t in enumerate(ts) if t_start < t <= t_end]
    prev_i = max([i for i, t in enumerate(ts) if t <= t_start], default=None)
    prev = vals[prev_i] if prev_i is not None and ts[prev_i] > t_start - max_prev else math.nan
    if not idx:
        return None if math.isnan(prev) else None
    window = [vals[i] for i in idx]
    if math.isnan(prev):
        if prev_i is not None:  # realPrevValue: a sample exists, but outside max_prev
            return window[-1] - vals[prev_i]
        d = window[1] - window[0] if len(window) > 1 else 0.0
        if abs(window[0]) < 10 * (abs(d) + 1):
            prev = 0.0
        else:
            prev = window[0]
            window = window[1:]
    if not window:
        return 0.0
    return window[-1] - prev


def naive_increase(samples: Samples, t_end: float, rng_s: float) -> Optional[float]:
    """last - first inside the window, reset-corrected, no extrapolation."""
    w = _window(samples, t_end, rng_s)
    if len(w) < 2:
        return None
    total, prev = 0.0, w[0][1]
    for _, v in w[1:]:
        total += v - prev if v >= prev else v
        prev = v
    return total


# ------------------------------------------------------------ histograms
def bucketize(observations: Sequence[float], bounds: Sequence[float]) -> list[tuple[float, float]]:
    """Cumulative buckets [(le, count)], with +Inf last."""
    les = sorted(bounds) + [math.inf]
    obs = sorted(observations)
    out, j = [], 0
    for le in les:
        while j < len(obs) and obs[j] <= le:
            j += 1
        out.append((le, float(j)))
    return out


def histogram_quantile(q: float, buckets: Sequence[tuple[float, float]]) -> float:
    """Prometheus classic ``histogram_quantile`` (linear interpolation)."""
    if math.isnan(q):
        return math.nan
    if q < 0:
        return -math.inf
    if q > 1:
        return math.inf
    b = sorted(buckets)
    if len(b) < 2 or not math.isinf(b[-1][0]):
        return math.nan
    # enforce monotonicity like Prometheus' ensureMonotonic
    fixed, mx = [], 0.0
    for le, c in b:
        mx = max(mx, c)
        fixed.append((le, mx))
    b = fixed
    total = b[-1][1]
    if total == 0:
        return math.nan
    rank = q * total
    i = next(k for k, (_, c) in enumerate(b) if c >= rank)
    if i == len(b) - 1:
        return b[-2][0]  # saturates at the highest finite bound
    if i == 0 and b[0][0] <= 0:
        return b[0][0]
    lo_bound = 0.0 if i == 0 else b[i - 1][0]
    lo_count = 0.0 if i == 0 else b[i - 1][1]
    hi_bound, hi_count = b[i]
    if hi_count == lo_count:
        return hi_bound
    return lo_bound + (hi_bound - lo_bound) * (rank - lo_count) / (hi_count - lo_count)


def true_quantile(observations: Sequence[float], q: float) -> float:
    s = sorted(observations)
    if not s:
        return math.nan
    k = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return s[k]


def bucket_bracket(q: float, observations: Sequence[float], bounds: Sequence[float]) -> tuple[float, float]:
    """The bucket [lower, upper] that provably contains the true q-quantile."""
    tq = true_quantile(observations, q)
    les = sorted(bounds) + [math.inf]
    lower = 0.0
    for le in les:
        if tq <= le:
            return lower, le
        lower = le
    return lower, math.inf


# ------------------------------------------------------------ downsampling
def ohlc(samples: Samples, bucket_s: float) -> list[dict]:
    """Open/High/Low/Close + count per bucket, as a downsampler would keep."""
    out: dict[int, dict] = {}
    for t, v in samples:
        k = int(t // bucket_s)
        b = out.setdefault(k, {"t": k * bucket_s, "open": v, "high": v, "low": v, "close": v, "n": 0, "sum": 0.0})
        b["high"] = max(b["high"], v)
        b["low"] = min(b["low"], v)
        b["close"] = v
        b["n"] += 1
        b["sum"] += v
    return [out[k] for k in sorted(out)]
