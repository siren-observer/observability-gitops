"""Alert-rule semantics as a pure function of a sampled series.

The model follows vmalert/Prometheus evaluation semantics closely enough to
reason about detection quality:

* the rule is evaluated every ``interval`` seconds;
* at each evaluation the expression is either *true*, *false* or *absent*
  (no sample: NaN).  Absent behaves like false for the state machine, which
  is exactly why a rule such as ``x != 1`` never fires when ``x`` vanishes;
* an alert is *pending* while the condition holds and *firing* once it has
  held continuously for at least ``for_`` seconds; any false/absent
  evaluation resets the pending timer;
* ``keep_firing_for`` keeps a firing alert active after the condition clears.

Every detector here returns a boolean "firing" array aligned with the
evaluation timestamps, so the same scoring code applies to static rules,
burn-rate rules and statistical detectors alike.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class RuleSpec:
    """A rule reduced to its decision-relevant parameters."""

    interval: float  # seconds between evaluations
    for_: float = 0.0  # seconds the condition must hold
    keep_firing_for: float = 0.0


def fire_state(condition: np.ndarray, spec: RuleSpec) -> np.ndarray:
    """Apply the pending/firing state machine to a per-evaluation condition.

    ``condition`` may contain NaN for absent data; NaN is treated as false.
    """
    cond = np.nan_to_num(np.asarray(condition, dtype=float), nan=0.0) > 0
    need = int(np.ceil(spec.for_ / spec.interval)) if spec.for_ > 0 else 0
    keep = int(np.ceil(spec.keep_firing_for / spec.interval))
    out = np.zeros(cond.shape, dtype=bool)
    run = 0
    hold = 0
    for i, c in enumerate(cond):
        run = run + 1 if c else 0
        # Prometheus fires on the evaluation where activeAt + for <= now,
        # i.e. after ``need`` further true evaluations following the first.
        if c and run - 1 >= need:
            out[i] = True
            hold = keep
        elif hold > 0:
            out[i] = True
            hold -= 1
    return out


def threshold(values: np.ndarray, op: str, level: float) -> np.ndarray:
    """Comparison that propagates absence (NaN) the way PromQL does."""
    v = np.asarray(values, dtype=float)
    with np.errstate(invalid="ignore"):
        res = {
            ">": v > level,
            ">=": v >= level,
            "<": v < level,
            "<=": v <= level,
            "!=": v != level,
            "==": v == level,
        }[op].astype(float)
    res[np.isnan(v)] = np.nan
    return res


def rolling_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Trailing mean over ``n`` samples ignoring NaN (like avg_over_time)."""
    x = np.asarray(x, dtype=float)
    ok = ~np.isnan(x)
    cs = np.concatenate([[0.0], np.cumsum(np.where(ok, x, 0.0))])
    cn = np.concatenate([[0], np.cumsum(ok)])
    idx = np.arange(1, len(x) + 1)
    lo = np.maximum(idx - n, 0)
    s = cs[idx] - cs[lo]
    c = cn[idx] - cn[lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        out = s / c
    out[c == 0] = np.nan
    return out


def rolling_sum(x: np.ndarray, n: int) -> np.ndarray:
    x = np.nan_to_num(np.asarray(x, dtype=float))
    cs = np.concatenate([[0.0], np.cumsum(x)])
    idx = np.arange(1, len(x) + 1)
    return cs[idx] - cs[np.maximum(idx - n, 0)]


# --------------------------------------------------------------------------
# SLO burn-rate rules
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class BurnWindow:
    long_s: float
    short_s: float
    burn: float


# Google SRE workbook, chapter 5 ("Alerting on SLOs"), 30-day budget.
GOOGLE_MWMBR = (
    BurnWindow(3600, 300, 14.4),
    BurnWindow(6 * 3600, 1800, 6.0),
)
GOOGLE_MWMBR_TICKET = (
    BurnWindow(24 * 3600, 2 * 3600, 3.0),
    BurnWindow(72 * 3600, 6 * 3600, 1.0),
)


def burn_rate_fire(errors: np.ndarray, total: np.ndarray, step_s: float,
                   slo: float, windows: tuple[BurnWindow, ...],
                   min_requests: float = 0.0) -> np.ndarray:
    """Multi-window, multi-burn-rate alert on per-step error/total counts.

    Fires when, for any window pair, both the long and the short window error
    ratio exceed ``burn * (1 - slo)``.  ``min_requests`` is the traffic guard
    many teams add (``and sum(rate(total)) > x``) to suppress low-volume noise.
    """
    budget = 1.0 - slo
    fire = np.zeros(len(errors), dtype=bool)
    for w in windows:
        nl, ns = int(w.long_s / step_s), max(int(w.short_s / step_s), 1)
        el, tl = rolling_sum(errors, nl), rolling_sum(total, nl)
        es, ts = rolling_sum(errors, ns), rolling_sum(total, ns)
        with np.errstate(invalid="ignore", divide="ignore"):
            rl = np.where(tl > 0, el / tl, 0.0)
            rs = np.where(ts > 0, es / ts, 0.0)
        f = (rl > w.burn * budget) & (rs > w.burn * budget) & (ts >= min_requests)
        fire |= f
    return fire


# --------------------------------------------------------------------------
# Statistical detectors (for comparison against static rules)
# --------------------------------------------------------------------------

def ewma_zscore(x: np.ndarray, alpha: float = 0.02, warmup: int = 100) -> np.ndarray:
    """|x - EWMA mean| / EWMA std, computed causally (no look-ahead)."""
    x = np.asarray(x, dtype=float)
    z = np.full(len(x), np.nan)
    m, v, n = 0.0, 0.0, 0
    for i, xi in enumerate(x):
        if np.isnan(xi):
            continue
        if n == 0:
            m, v = xi, 0.0
        else:
            d = xi - m
            if n >= warmup:
                z[i] = abs(d) / np.sqrt(v + 1e-12)
            m += alpha * d
            v = (1 - alpha) * (v + alpha * d * d)
        n += 1
    return z


def cusum(x: np.ndarray, k: float = 0.5, warmup: int = 200,
          alpha: float = 0.01) -> np.ndarray:
    """Two-sided tabular CUSUM statistic on causally standardised data.

    The returned statistic is compared against a decision interval ``h``.
    Mean/std are tracked with a slow EWMA so that the detector adapts to drift
    but not to the change it is trying to catch.
    """
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    m, v, n = 0.0, 0.0, 0
    sp = sn = 0.0
    for i, xi in enumerate(x):
        if np.isnan(xi):
            continue
        if n == 0:
            m = xi
        d = xi - m
        if n >= warmup:
            z = d / np.sqrt(v + 1e-12)
            sp = max(0.0, sp + z - k)
            sn = max(0.0, sn - z - k)
            out[i] = max(sp, sn)
        if n < warmup or max(sp, sn) < 2:  # freeze the baseline during a shift
            m += alpha * d
            v = (1 - alpha) * (v + alpha * d * d)
        n += 1
    return out
