"""Closed-form properties of alerting policies.

Everything here is checked against simulation in ``tests/`` and
``experiments/``: a formula that the simulator disagrees with is a bug in one
of them, and that disagreement is the point of having both.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


# --------------------------------------------------------------------------
# SLO burn rate
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class BurnProps:
    detect_s: float  # time from onset to firing (inf = never)
    budget_spent_at_detect: float  # fraction of the period budget
    reset_s: float  # time from fault end to resolve (fault longer than windows)
    min_detectable_error_ratio: float


def burn_window_props(error_ratio: float, slo: float, long_s: float, short_s: float,
                      burn: float, period_s: float = 30 * 86400,
                      baseline_error_ratio: float = 0.0) -> BurnProps:
    """Step error ratio ``e`` starting at t=0 on top of ``baseline`` errors.

    A trailing window of length W averages to ``e0 + (e - e0) * min(t, W) / W``.
    It crosses ``b * eps`` at ``t = W * (b*eps - e0) / (e - e0)``.  Both
    windows must cross, so detection is the max of the two crossing times.

    Budget spent at detection is ``e * t / (eps * T)``; when the long window
    binds and e0 = 0 this equals ``W * b / T``: independent of severity. That
    is the defining property of burn-rate alerting: every page costs the same
    fraction of budget, a slow leak and a hard outage alike.

    After a long fault ends, a W-window falls back below threshold after
    ``W * (1 - (b*eps - e0)/(e - e0))``; AND-ing with a short window means the
    alert resolves when the *short* window drops, which is why the short
    window exists.
    """
    eps = 1.0 - slo
    thr = burn * eps
    e, e0 = error_ratio, baseline_error_ratio
    if e <= thr or e <= e0:
        return BurnProps(math.inf, math.inf, 0.0, thr)
    frac = max(thr - e0, 0.0) / (e - e0)
    t_long = long_s * frac
    t_short = short_s * frac
    t = max(t_long, t_short)
    spent = e * t / (eps * period_s)
    reset = short_s * (1.0 - frac)
    return BurnProps(t, spent, reset, thr)


def undetected_leak_days(slo: float, burns: list[float], period_days: float = 30.0) -> float:
    """Days to exhaust the whole budget with a leak just under the lowest burn.

    With page-only windows (14.4x, 6x) a steady 5.9x burn never alerts and
    empties a 30-day budget in ~5 days.  This is the coverage hole the ticket
    tier (3x, 1x) exists to close.
    """
    return period_days / min(burns)


# --------------------------------------------------------------------------
# Static threshold + ``for``
# --------------------------------------------------------------------------

def expected_evals_to_run(p: float, k: int) -> float:
    """Expected i.i.d. Bernoulli(p) trials until ``k`` consecutive successes."""
    if p <= 0:
        return math.inf
    if p >= 1:
        return float(k)
    return (1.0 - p ** k) / ((1.0 - p) * p ** k)


def false_alerts_per_day_iid(p: float, interval_s: float, for_s: float) -> float:
    """Rate of false episodes if per-evaluation exceedances were independent.

    A new episode starts when a run reaches length k after a non-exceedance,
    so the rate is ``(1 - p) * p**k`` per evaluation (stationary chain).
    Real metrics are autocorrelated, which makes ``for`` far less effective
    than this formula promises; experiments/forclause.py measures the gap.
    """
    k = int(math.ceil(for_s / interval_s)) + 1
    return (86400.0 / interval_s) * (1.0 - p) * p ** k


def ar1_run_prob_ratio(rho: float) -> float:
    """Heuristic: lag-1 autocorrelation inflates P(next exceedance | exceed)."""
    return 1.0 / max(1.0 - rho, 1e-9)


# --------------------------------------------------------------------------
# CUSUM average run length (Siegmund's approximation)
# --------------------------------------------------------------------------

def cusum_arl(h: float, k: float, shift: float = 0.0) -> float:
    """One-sided ARL of tabular CUSUM on N(shift, 1) data.

    ARL ~= (exp(-2 d b) + 2 d b - 1) / (2 d^2), d = shift - k, b = h + 1.166.
    """
    d = shift - k
    b = h + 1.166
    if abs(d) < 1e-9:
        return b * b
    return (math.exp(-2 * d * b) + 2 * d * b - 1) / (2 * d * d)


def cusum_arl_two_sided(h: float, k: float, shift: float = 0.0) -> float:
    up = cusum_arl(h, k, shift)
    dn = cusum_arl(h, k, -shift)
    return 1.0 / (1.0 / up + 1.0 / dn)


# --------------------------------------------------------------------------
# Detection chain and meta-monitoring
# --------------------------------------------------------------------------

def chain_probability(stages: dict[str, float]) -> float:
    """P(a human learns about the fault) = product of stage reliabilities.

    Typical stages: collected, stored, rule_evaluated, condition_true,
    routed, delivered, attended.  A detector with recall 0.99 behind a
    delivery path that succeeds 31% of the time (alertmanager-1 webhook
    927/1341 failures in Dec 2026) pages for ~31% of incidents.
    """
    p = 1.0
    for v in stages.values():
        p *= v
    return p


def deadman_max_blind_s(heartbeat_s: float, timeout_s: float) -> float:
    """Worst-case time the alerting path can be dead before someone knows.

    Without an *external* dead man's switch this is unbounded: a watchdog
    alert that nobody checks for absence proves nothing.
    """
    return heartbeat_s + timeout_s
