"""The "strands" view: the parts the four moment signals are made of, one point a minute.

The moments screen on srn.observer draws each strand as one line. A strand says
only how far a series is from its own usual level: asinh(z) * 20, where z counts
robust deviations (median / MAD over the window). No measured value and no name
leaves this module, whoever asks. Handles use a scope of their own, so a strand
cannot be matched to the same namespace in the other views, and strands are
sorted by handle, so their order does not say which is the largest.

History is read once, three hours at a time, one piece with each refresh; after
that a refresh reads only the newest minutes.
"""
import math
import statistics
import threading
import time

STEP = 60
SPAN = 24 * 60                       # minutes kept
CHUNK = 180                          # minutes of history read at once
FRESH = 8                            # newest minutes read again: some targets report late
SETTLE = 30                          # seconds; a younger sample is still the last one repeated
TTL = 30
RANGES = {"1h": 60, "24h": SPAN}
STEADY = 60                          # minutes a machine must be up before going away counts
FLAPPING = 5                         # a machine that goes away more often than this is not news

_OWN = 'tenant=~"%s|"'
_CPU = 'rate(container_cpu_usage_seconds_total{container!="",%s}[2m])'
_NET = 'rate(cilium_k8s_workqueue_adds_total{%s}[2m])'
_RST = 'increase(kube_pod_container_status_restarts_total{%s}[2m])'
_LOG = 'rate(vl_rows_ingested_total{%s}[2m])'
# signal -> rate, grouping labels, smallest deviation that counts for a part and for the total,
# most parts kept, samples a part needs, whether a missing part means zero
SIGNALS = {
    "cpu": (_CPU, ("namespace",), .01, .05, 22, 60, False),
    "netpol": (_NET, ("name",), .02, .02, 10, 1, True),
    "restarts": (_RST, ("exported_namespace",), 1, 1, 12, 1, True),
    "logs": (_LOG, ("pod", "type"), .5, 5, 12, 30, False),
}


def expression(tenant):
    own, parts = _OWN % tenant, []
    for sid, (rate, by, _, _, _, _, zero) in SIGNALS.items():
        q = rate % own
        parts.append('label_set(sum(%s), "strand", "=%s")' % (q, sid))
        parts.append('label_set(sum by (%s) (%s)%s, "strand", "%s")' % (", ".join(by), q, " > 0" if zero else "", sid))
    parts.append('label_set(max by (node) (kube_node_status_condition{condition="Ready",status="true",%s}) == 0, '
                 '"strand", "away")' % own)
    return " or ".join(parts)


def gauge(values, floor):
    """How far each value is from the usual level, compressed; None where there is no reading."""
    have = [v for v in values if v is not None]
    if not have:
        return [None] * len(values)
    mid = statistics.median(have)
    spread = max(floor, abs(mid) * .02, 1.4826 * statistics.median(abs(v - mid) for v in have))
    return [None if v is None else max(-127, min(127, round(math.asinh((v - mid) / spread) * 20))) for v in values]


def absences(seen, away):
    """Runs of minutes in which a machine that had been steady was gone. `away`: machine -> set of minutes."""
    found = []
    for gone in away.values():
        runs, up = [], 0
        for i, m in enumerate(seen):
            if m not in gone:
                up += 1
                continue
            if up or not i:
                runs.append([m, m, up])
            runs[-1][1], up = m, 0
        if len(runs) <= FLAPPING:
            found += [r for r in runs if r[2] >= STEADY]
    merged = []
    for start, end, _ in sorted(found):
        if merged and start - merged[-1]["at"] <= 3 * STEP:
            merged[-1]["end"] = max(merged[-1]["end"], end)
            merged[-1]["machines"] += 1
        else:
            merged.append({"at": start, "end": end, "machines": 1})
    return merged


class Strands:
    def __init__(self, query, handle, tenant, clock=time.time):
        self._query, self._handle, self._clock = query, handle, clock
        self._expr = expression(tenant)
        self._lock = threading.Lock()
        self._parts, self._away, self._seen = {}, {}, set()
        self._read, self._oldest, self._docs = 0, None, {}

    def _load(self, first, last):
        for r in self._query(self._expr, first, last, STEP):
            labels = dict(r["labels"])
            sid = labels.pop("strand", None)
            points = {int(t) - int(t) % STEP: v for t, v in r["points"] if math.isfinite(v)}
            if sid == "away":
                self._away.setdefault(labels.get("node", ""), set()).update(points)
                continue
            if sid is None or sid.lstrip("=") not in SIGNALS:
                continue
            key = sid if sid[0] == "=" else "\0".join([sid] + [labels.get(k, "") for k in SIGNALS[sid][1]])
            self._parts.setdefault(key, {}).update(points)
            if sid == "=cpu":
                self._seen.update(points)

    def _refresh(self, now):
        last = int(now - SETTLE)
        last -= last % STEP
        first = last - (SPAN - 1) * STEP
        start = last - (CHUNK - 1) * STEP if self._oldest is None else min(last - FRESH * STEP, max(self._seen or {first}))
        self._load(max(first, start), last)
        if self._oldest is None:
            self._oldest = max(first, start)
        elif self._oldest > first:
            older = max(first, self._oldest - CHUNK * STEP)
            self._load(older, self._oldest - STEP)
            self._oldest = older
        for store in (self._parts, self._away):
            for key, points in list(store.items()):
                kept = {t: v for t, v in points.items() if t >= first} if store is self._parts else {t for t in points if t >= first}
                if kept:
                    store[key] = kept
                else:
                    del store[key]
        self._seen = {t for t in self._seen if t >= first}
        self._read = now

    def _shape(self, points, minutes, zero, floor):
        return gauge([points.get(m, 0 if zero else None) if m in self._seen else None for m in minutes], floor)

    def _build(self, minutes):
        series = []
        for sid, (_, _, floor, total, most, need, zero) in SIGNALS.items():
            series.append({"metric": sid, "labels": {"kind": "cluster"},
                           "shape": self._shape(self._parts.get("=" + sid, {}), minutes, zero, total)})
            pool = [(max(p.values()) if zero else sum(p.values()) / len(p), key, p)
                    for key, p in self._parts.items() if key.startswith(sid + "\0") and len(p) >= need and max(p.values()) > 0]
            kept = sorted(pool, key=lambda x: (-x[0], x[1]))[:most]
            strands = [{"metric": sid, "labels": {"kind": "strand", "subject": self._handle("strand", key)},
                        "shape": self._shape(p, minutes, zero, floor)} for _, key, p in kept]
            series += sorted(strands, key=lambda s: s["labels"]["subject"])
        return series, absences(sorted(self._seen), self._away)

    def view(self, rng):
        """(window, series, drops) for one of RANGES. Raises what the query raises when there is nothing to show."""
        if rng not in RANGES:
            raise ValueError("unknown range")
        with self._lock:
            now = self._clock()
            if now - self._read >= TTL:
                try:
                    self._refresh(now)
                except Exception:
                    if not self._docs:
                        raise
                    self._read = now     # keep the last answer; its window shows its age
                else:
                    minutes = sorted(self._seen)
                    minutes = list(range(minutes[0], minutes[-1] + STEP, STEP)) if minutes else []
                    self._docs = {"full": (minutes, *self._build(minutes))}
            minutes, series, drops = self._docs["full"]
        keep = RANGES[rng]
        window = {"start": minutes[-keep:][0], "end": minutes[-1], "stepSeconds": STEP} if minutes else None
        return window, [{**s, "shape": s["shape"][-keep:]} for s in series], drops
