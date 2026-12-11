"""Scoring a firing timeline against labelled incidents.

Two complementary views:

* **Operational (event-level)** metrics that an on-call engineer feels:
  incident recall, alert precision, false alerts per day, detection latency
  and how much of the incident was already over when the page arrived.
* **NAB score** (Lavin & Ahmad 2015, Numenta Anomaly Benchmark) which rewards
  early detection inside a labelled window with a scaled sigmoid and charges
  every false positive, normalised so that 0 = "never alert" and 100 = "a
  perfect detector".  Using NAB lets us compare our rules against published
  detectors on the same data.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, field

import numpy as np

NAB_PROFILES = {
    "standard": {"tp": 1.0, "fp": 0.11, "fn": 1.0},
    "reward_low_FP_rate": {"tp": 1.0, "fp": 0.22, "fn": 1.0},
    "reward_low_FN_rate": {"tp": 1.0, "fp": 0.11, "fn": 2.0},
}


@dataclass
class Incident:
    start: float  # window start (seconds)
    end: float  # window end
    onset: float | None = None  # true fault onset, defaults to start

    @property
    def t0(self) -> float:
        return self.start if self.onset is None else self.onset


def episodes(t: np.ndarray, firing: np.ndarray) -> list[tuple[float, float]]:
    """Collapse a boolean firing timeline into [rise, fall) episodes."""
    f = np.asarray(firing, dtype=bool)
    if not f.any():
        return []
    d = np.diff(np.concatenate([[0], f.astype(int), [0]]))
    rises = np.where(d == 1)[0]
    falls = np.where(d == -1)[0]
    out = []
    for r, fl in zip(rises, falls):
        end = t[fl] if fl < len(t) else t[-1]
        out.append((float(t[r]), float(end)))
    return out


@dataclass
class EventScore:
    incidents: int
    detected: int
    alerts: int
    true_alerts: int
    false_alerts: int
    days: float
    latencies_s: list = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.detected / self.incidents if self.incidents else float("nan")

    @property
    def precision(self) -> float:
        return self.true_alerts / self.alerts if self.alerts else float("nan")

    @property
    def false_per_day(self) -> float:
        return self.false_alerts / self.days if self.days else float("nan")

    @property
    def median_latency_s(self) -> float:
        return float(np.median(self.latencies_s)) if self.latencies_s else float("nan")

    def summary(self) -> dict:
        d = asdict(self)
        d.update(recall=self.recall, precision=self.precision,
                 false_per_day=self.false_per_day,
                 median_latency_s=self.median_latency_s)
        return d


def event_score(t: np.ndarray, firing: np.ndarray, incidents: list[Incident],
                grace_s: float = 0.0, ignore_before: float | None = None) -> EventScore:
    """Match alert episodes to incident windows.

    An episode is *true* if its rise falls in ``[start, end + grace]`` of some
    incident.  An incident is *detected* if at least one episode rises inside
    it; latency is measured from the incident onset to the first such rise
    (negative = alert fired before the labelled onset but inside the window).
    """
    eps = episodes(t, firing)
    if ignore_before is not None:
        eps = [e for e in eps if e[0] >= ignore_before]
        incidents = [i for i in incidents if i.end >= ignore_before]
    true_eps = set()
    lat = []
    detected = 0
    for inc in incidents:
        hits = [k for k, (r, _) in enumerate(eps) if inc.start <= r <= inc.end + grace_s]
        if hits:
            detected += 1
            lat.append(eps[hits[0]][0] - inc.t0)
            true_eps.update(hits)
    span = (t[-1] - (ignore_before if ignore_before is not None else t[0])) / 86400.0
    return EventScore(len(incidents), detected, len(eps), len(true_eps),
                      len(eps) - len(true_eps), span, lat)


def _scaled_sigmoid(y: float) -> float:
    if y > 3.0:
        return -1.0
    return 2.0 / (1.0 + np.exp(5.0 * y)) - 1.0


def nab_raw(t: np.ndarray, detections: np.ndarray, windows: list[Incident],
            profile: dict, probation_end: float | None = None) -> float:
    """Raw NAB score for one data file.

    ``detections`` is a per-timestamp boolean (an alert *rising* counts; we
    pass rising edges so a long firing episode is one detection, matching how
    an on-call engineer experiences it).
    """
    idx = np.where(np.asarray(detections, dtype=bool))[0]
    windows = sorted(windows, key=lambda w: w.start)
    score = 0.0
    hit = [False] * len(windows)
    for i in idx:
        ti = t[i]
        if probation_end is not None and ti < probation_end:
            continue
        inside = None
        prev = None
        for k, w in enumerate(windows):
            if w.start <= ti <= w.end:
                inside = k
                break
            if w.end < ti:
                prev = k
        if inside is not None:
            if not hit[inside]:
                w = windows[inside]
                y = (ti - w.end) / max(w.end - w.start, 1e-9)
                score += profile["tp"] * _scaled_sigmoid(y)
                hit[inside] = True
        else:
            if prev is not None:
                w = windows[prev]
                y = (ti - w.end) / max(w.end - w.start, 1e-9)
                score += profile["fp"] * _scaled_sigmoid(y)
            else:
                score -= profile["fp"]
    score -= profile["fn"] * hit.count(False)
    return score


def rising(firing: np.ndarray) -> np.ndarray:
    f = np.asarray(firing, dtype=bool)
    r = f.copy()
    r[1:] = f[1:] & ~f[:-1]
    return r


def nab_normalised(raws: list[float], windows_per_file: list[int], profile: dict) -> float:
    """100 * (S - S_null) / (S_perfect - S_null) summed over files."""
    s = sum(raws)
    null = -profile["fn"] * sum(windows_per_file)
    perfect = profile["tp"] * _scaled_sigmoid(-1.0) * sum(windows_per_file)
    return 100.0 * (s - null) / (perfect - null)
