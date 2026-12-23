"""Question-level tools for the Siren AI plugin (POST /plugin/mcp).

An assistant on call asks three things: what is new, what changed around it,
and which associations survive testing. Each tool answers one of them in one
call, from fixed queries. No tool accepts PromQL, so the caller can neither
flood the metric store nor search until something looks significant.

Every answer separates what was observed from what could not be observed, and
evidence never exceeds L2 (reproducible association): nothing here tests an
intervention, so nothing here may be reported as a cause.
"""
import json
import math
import re
import threading
import time
from operator import mul

HOUR = 3600
MAX_EVENTS = 80
MAX_INSTANCES = 30
CHANGE_LOOKBACK = 1800              # a release counts as "before" an alert within 30 minutes
CHRONIC_SHARE = 0.8                 # firing in 80% of observed hours over 7 days,
CHRONIC_RUN = 24 * HOUR             # or in the current run for more than a day
WINDOWS = {"1h": (HOUR, 60), "6h": (6 * HOUR, 60), "24h": (24 * HOUR, 300)}
EVIDENCE_RANGES = {"24h": (24 * HOUR, 300), "7d": (7 * 24 * HOUR, 1800)}
ALPHA = 0.05
MAX_LAG = 3
SETTLE = 120                        # rule results were seen up to 90 s late; read only what has been written
FLAPS = 6                           # more state changes than this are summarised, not listed
PILEUP = 10                         # pods beyond the desired count of one ReplicaSet

FIRING = 'count by (alertname, severity) (ALERTS{alertstate="firing"%s})'
RELEASES = ('max by (exported_namespace, owner_name, replicaset) (kube_replicaset_created '
            '* on (exported_namespace, replicaset) group_left(owner_name) '
            'kube_replicaset_owner{owner_kind="Deployment"}) > %d')
NODE_READY = 'max by (node) (kube_node_status_condition{condition="Ready",status="true"})'
RESTARTS = 'topk(5, sum by (exported_namespace, exported_pod) (increase(kube_pod_container_status_restarts_total[1h])) > 0)'
RESTARTING = 'count(sum by (exported_namespace, exported_pod) (increase(kube_pod_container_status_restarts_total[1h])) >= 3)'
# Includes pods that are stuck terminating or already failed: they still load the API server.
EXTRA_PODS = ('count by (exported_namespace, created_by_name) (kube_pod_info{created_by_kind="ReplicaSet"}%s) '
              '- on (exported_namespace, created_by_name) label_replace(max by (exported_namespace, replicaset) '
              '(kube_replicaset_spec_replicas%s), "created_by_name", "$1", "replicaset", "(.+)")')
TARGETS = 'count by (job) (up == 0)'
PRESSURE = 'max by (entity) (siren_entity_pressure) > 1'
COVERAGE = 'count(up == 1)'

SIGNAL_NAMES = {
    "api_rps": "Kubernetes API requests per second", "api_p99": "Kubernetes API p99 latency (ms)",
    "cpu": "container CPU (cores)", "disk_w": "container disk writes (MB/s)",
    "logs": "log rows ingested per second", "restarts": "container restarts per step",
    "mem": "container working set (GiB)", "net_rx": "pod network receive (MB/s)",
    "net_tx": "pod network transmit (MB/s)", "netpol": "Cilium work queue additions per second",
}
LEVELS = {0: "L0 unconfirmed", 1: "L1 robust association", 2: "L2 reproducible association"}
REASONS = {
    "low_n_eff": "too few independent samples once autocorrelation is counted",
    "not_significant": "no stronger than the same two series shifted out of alignment",
    "spike_driven": "disappears when the most extreme 1% of changes are clipped",
    "shared_daily_cycle": "disappears once each series' own daily cycle is removed",
    "daily_cycle_untested": "24 hours holds one daily cycle, so a shared cycle cannot be ruled out; use range 7d",
    "collection_artifact": "disappears once changes in scrape coverage are accounted for",
    "common_mode": "disappears once the cluster-wide common movement is removed",
    "not_replicated": "does not hold with the same sign and lag in both halves of the window",
    "no_intervention_evidence": "observation only; no change was made and measured, so this is not a cause",
}
NOT_CAUSE = "Association and order in time only. Do not report any item here as a cause or a root cause."


class PluginError(Exception):
    """A message that is safe to show to the caller."""


# ------------------------------------------------------------------ statistics
def _z(xs):
    m = sum(xs) / len(xs)
    s = math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))
    return [(x - m) / s for x in xs] if s > 1e-12 else None


def circular_corr(x, y):
    """r[s] pairs x[i] with y[i+s], for every circular shift s."""
    a, b = _z(x), _z(y)
    if a is None or b is None:
        return None
    n, b2 = len(a), b + b
    return [sum(map(mul, a, b2[s:s + n])) / n for s in range(n)]


def lag_test(x, y, max_lag=MAX_LAG):
    """Largest |r| within +-max_lag, against the same scan centred on every other shift.

    Shifting keeps each series' own autocorrelation and breaks only the
    alignment, and scanning lags in the null too pays for picking the best lag.
    Neighbouring shifts overlap, so counting them alone understates p (about 40
    independent draws, not 230). The reported p is therefore the larger of that
    count and a normal tail whose spread is measured from the shifted r values.
    Returns (r, lag, p); lag > 0 means x moves first.
    """
    r = circular_corr(x, y)
    if r is None:
        return 0.0, 0, 1.0
    n = len(r)
    lag = max(range(-max_lag, max_lag + 1), key=lambda s: abs(r[s % n]))
    obs = abs(r[lag % n])
    margin = max(2 * max_lag + 1, n // 10)
    mag = [abs(v) for v in r]
    null = [max(mag[c - max_lag:c + max_lag + 1]) for c in range(margin, n - margin)]
    counted = (1 + sum(v >= obs for v in null)) / (1 + len(null))
    away = r[margin:n - margin]
    spread = math.sqrt(sum(v * v for v in away) / len(away)) or 1e-12
    inside = math.erf(obs / spread / math.sqrt(2))
    p = max(counted, 1 - inside ** (2 * max_lag + 1))
    return r[lag % n], lag, p


def n_effective(x, y):
    a, b = _z(x), _z(y)
    if a is None or b is None:
        return 0.0
    n, s = len(a), 1.0
    for k in range(1, n // 4 + 1):
        ra = sum(map(mul, a[k:], a)) / n
        rb = sum(map(mul, b[k:], b)) / n
        s += 2 * (1 - k / n) * ra * rb
    return min(float(n), max(3.0, n / max(s, 1e-9)))


def bh(ps):
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    q, run = [1.0] * len(ps), 1.0
    for rank in range(len(ps) - 1, -1, -1):
        run = min(run, ps[order[rank]] * len(ps) / (rank + 1))
        q[order[rank]] = run
    return q


def deseason(xs, period):
    out = list(xs)
    for k in range(period):
        phase = sorted(xs[k::period])
        med = phase[len(phase) // 2]
        for i in range(k, len(xs), period):
            out[i] -= med
    return out


def winsor(xs, q=0.01):
    s = sorted(xs)
    lo, hi = s[math.floor(q * (len(s) - 1))], s[math.ceil((1 - q) * (len(s) - 1))]
    return [min(hi, max(lo, x)) for x in xs]


def residual(xs, control):
    c = _z(control)
    if c is None:
        return xs
    m = sum(xs) / len(xs)
    beta = sum(map(mul, xs, c)) / len(xs)
    return [x - m - beta * k for x, k in zip(xs, c)]


def first_component(columns):
    zs = [z for z in map(_z, columns) if z is not None]
    if len(zs) < 5:
        return None
    cov = [[sum(map(mul, a, b)) for b in zs] for a in zs]
    w = [1.0] * len(zs)
    for _ in range(60):
        u = [sum(map(mul, row, w)) for row in cov]
        norm = math.sqrt(sum(v * v for v in u)) or 1.0
        w = [v / norm for v in u]
    return [sum(wi * z[i] for wi, z in zip(w, zs)) for i in range(len(zs[0]))]


def evidence(diffs, target, coverage=None, period=None):
    """Grade the target against every other differenced signal. Stops at L2."""
    flat = lambda v: deseason(v, period) if period else v
    clean = {k: flat(v) for k, v in diffs.items()}
    names = [k for k in clean if k != target]
    main = [lag_test(clean[k], clean[target]) for k in names]
    qs = bh([m[2] for m in main])
    rows = []
    for name, (r, lag, p), q in zip(names, main, qs):
        x, y = clean[name], clean[target]
        ne, sig, why = n_effective(x, y), q < ALPHA, []

        def holds(a, b):
            r2, _, p2 = lag_test(a, b)
            return p2 < ALPHA and r2 * r > 0
        if ne < 30:
            why.append("low_n_eff")
        if not sig:
            raw = period and lag_test(diffs[name], diffs[target])[2] < ALPHA
            why.append("shared_daily_cycle" if raw else "not_significant")
        elif not holds(winsor(x), winsor(y)):
            why.append("spike_driven")
        level = 0 if why else 1
        if level:
            if not period:
                why.append("daily_cycle_untested")
            if coverage and not holds(flat(residual(diffs[name], coverage)), flat(residual(diffs[target], coverage))):
                why.append("collection_artifact")
            # The common movement comes from the other signals. With this pair
            # included, a strong link between the two would remove itself.
            pc = first_component([v for k, v in clean.items() if k not in (name, target)])
            if pc and not holds(residual(x, pc), residual(y, pc)):
                why.append("common_mode")
            h = len(x) // 2
            (r1, l1, p1), (r2, l2, p2) = lag_test(x[:h], y[:h]), lag_test(x[h:], y[h:])
            if not (p1 < ALPHA and p2 < ALPHA and r1 * r2 > 0 and abs(l1 - l2) <= 1):
                why.append("not_replicated")
            if not why:
                level, why = 2, ["no_intervention_evidence"]
        rows.append({"signal": name, "level": level, "r": round(r, 3), "lag_steps": lag,
                     "p": round(p, 4), "q": round(q, 4), "n_eff": round(ne), "blocked_by": why})
    rows.sort(key=lambda row: (-row["level"], row["q"], -abs(row["r"])))
    return rows


# ---------------------------------------------------------------------- alerts
def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def classify_alert(times, observed, now, timer_age=None):
    """times: hours in which the alert fired; observed: hours in which any rule result exists.

    The current run is measured on `observed`, so an outage of the rule store
    is neither a recovery nor a new onset. A vmalert restart resets
    ALERTS_FOR_STATE; `timer_reset` marks a timer much younger than the run.
    """
    fired, grid = set(times), sorted(observed)
    share = len(fired) / max(1, len(grid))
    start, quiet = None, 0
    for t in reversed(grid):
        if t in fired:
            start, quiet = t, 0
        else:
            quiet += 1
            if quiet > 2:               # up to two quiet hours belong to the same run
                break
    earlier = start is not None and any(t < start for t in fired)
    if start is None:                   # began after the last hourly sample
        start = now - (timer_age or 0)
        earlier = bool(fired)
    at_edge = bool(grid) and start <= grid[0]
    age = now - start
    kind = "chronic" if share >= CHRONIC_SHARE or age >= CHRONIC_RUN else "recurring" if earlier else "new"
    return {"class": kind, "firing_share_7d": round(share, 2), "running_since": iso(start),
            "running_since_is_lower_bound": at_edge,
            "timer_reset": timer_age is not None and age - timer_age > 2 * HOUR, "_start": start}


def coincidence(events, start, end, lookback=CHANGE_LOOKBACK):
    """Share of moments in the window that had a release in the preceding lookback."""
    grid = [start + 60 * i for i in range(int((end - start) // 60) + 1)]
    return sum(any(t - lookback <= e <= t for e in events) for t in grid) / max(1, len(grid))


def transitions(times, observed):
    """(time, started) for each state change, over the moments when any rule result exists."""
    fired, grid = set(times), sorted(observed)
    out, prev = [], bool(grid) and grid[0] in fired
    for t in grid[1:]:
        cur = t in fired
        if cur != prev:
            out.append((t, cur))
        prev = cur
    return out


def node_changes(points):
    """(time, ready) for each change; a missing sample is a collection gap here, not NotReady."""
    return [(b[0], b[1] >= 1) for a, b in zip(points, points[1:]) if (a[1] >= 1) != (b[1] >= 1)]


def flapping_node(name, points, changes):
    return {"node": name, "changes": len(changes), "ready_share": round(sum(v >= 1 for _, v in points) / len(points), 2),
            "first": iso(changes[0][0]), "last": iso(changes[-1][0])}


class Plugin:
    """Tools over injected read functions, so identity filters stay with the caller."""

    def __init__(self, prom_range, parse_time, signals, scope):
        self._range, self._parse_time, self._signals, self._scope = prom_range, parse_time, signals, scope
        self._cache, self._slots = {}, threading.BoundedSemaphore(2)
        obj = lambda props, required=(): {"type": "object", "properties": props, "required": list(required),
                                          "additionalProperties": False}
        self.tools = {
            "siren_triage": (self.triage, 60, "Start here. Current state in one call: alerts split into new, recurring and chronic over 7 days, nodes not ready, abnormal pressure, scrape gaps, recent releases, and what could not be observed.", obj({})),
            "siren_alert": (self.alert, 60, "One alert in detail: affected instances, 7-day firing pattern, and releases shortly before it began, with the chance that a release would be there anyway.",
                            obj({"alertname": {"type": "string", "description": "exact name from siren_triage"}}, ["alertname"])),
            "siren_timeline": (self.timeline, 60, "Alerts, Deployment releases and node readiness on one time axis, for a window ending at a given time.",
                               obj({"window": {"type": "string", "enum": list(WINDOWS)},
                                    "end": {"type": "string", "description": "ISO 8601 UTC; default now"}}, ["window"])),
            "siren_evidence": (self.evidence, 300, "Test one cluster signal against all the others and grade each association L0 to L2, with the reason it stops there. Use 7d unless the question is only about today.",
                               obj({"target": {"type": "string", "enum": sorted(signals)},
                                    "range": {"type": "string", "enum": list(EVIDENCE_RANGES)}}, ["target", "range"])),
        }

    def listing(self):
        return [{"name": n, "description": d, "inputSchema": s,
                 "annotations": {"readOnlyHint": True, "openWorldHint": False}}
                for n, (_, _, d, s) in self.tools.items()]

    def call(self, name, args):
        if name not in self.tools:
            raise PluginError("unknown tool; use one of " + ", ".join(self.tools))
        fn, ttl, _, schema = self.tools[name]
        args = args or {}
        if not isinstance(args, dict) or set(args) - set(schema["properties"]):
            raise PluginError("allowed arguments: " + (", ".join(schema["properties"]) or "none"))
        for key, spec in schema["properties"].items():
            if key not in args and key in schema["required"]:
                raise PluginError(key + " is required")
            if key in args and (not isinstance(args[key], str) or args[key] not in spec.get("enum", [args[key]])):
                raise PluginError("%s must be one of %s" % (key, ", ".join(spec["enum"])) if "enum" in spec
                                  else key + " must be a string")
        key = json.dumps([self._scope(), name, args], sort_keys=True)
        if not self._slots.acquire(timeout=20):
            raise PluginError("busy: other Siren reads are running; retry once in 20 seconds")
        try:                            # queries run in this thread, which carries the identity filters
            hit = self._cache.get(key)
            if hit and hit[0] > time.time():
                return hit[1]
            out = fn(**args)
            if len(self._cache) > 200:
                self._cache.clear()
            if out.pop("_partial", False):
                ttl = 10                # an incomplete snapshot must not outlive the fault behind it
            self._cache[key] = (time.time() + ttl, out)
            return out
        finally:
            self._slots.release()

    # -- reads
    def _at(self, expr, t, ds, missing, what):
        """Instant read at t: [(labels, value)]. A failed read is reported, never treated as zero."""
        try:
            return [(r["labels"], r["points"][-1][1]) for r in self._range(expr, t, t, 60, ds) if r["points"]]
        except Exception:               # noqa: BLE001 - the store's error text may carry the query
            missing.append(what)
            return []

    def _series(self, expr, start, end, step, ds, missing, what):
        try:
            return self._range(expr, start, end, step, ds)
        except Exception:               # noqa: BLE001
            missing.append(what)
            return []

    def _releases(self, start, end, missing):
        rows = self._at(RELEASES % start, end, "raw", missing, "releases")
        if len(rows) >= 200:
            missing.append("some releases (list truncated)")
        return sorted(({"at": iso(v), "deployment": "%s/%s" % (l.get("exported_namespace"), l.get("owner_name")), "_t": v}
                       for l, v in rows if v <= end), key=lambda r: r["_t"])

    def _alert_history(self, now, missing):
        end = now - now % HOUR
        return self._series(FIRING % "", end - 7 * 24 * HOUR, end, HOUR, "analytics", missing, "7-day alert history")

    def _timers(self, now, missing, extra=""):
        rows = self._at("max by (alertname, severity) (time() - ALERTS_FOR_STATE%s)" % extra, now, "analytics", missing, "alert timers")
        return {(l.get("alertname"), l.get("severity")): v for l, v in rows}

    # -- tools
    def triage(self):
        now, missing = time.time() - SETTLE, []
        recent = {(s["labels"].get("alertname"), s["labels"].get("severity")): s["points"] for s in
                  self._series(FIRING % "", now - 6 * HOUR, now, 60, "analytics", missing, "firing alerts") if s["points"]}
        minutes = {t for pts in recent.values() for t, _ in pts}
        end = max(minutes, default=0)
        # Without a rule result in the last two minutes, the current state is unknown, not quiet.
        firing = [(k, pts[-1][1]) for k, pts in recent.items() if pts[-1][0] == end >= now - 120]
        flapping = []
        for k, pts in recent.items():
            changes = transitions({t for t, _ in pts}, minutes)
            if len(changes) > FLAPS:
                flapping.append({"alertname": k[0], "severity": k[1], "changes": len(changes), "firing_now": pts[-1][0] == end,
                                 "firing_share_6h": round(len(pts) / len(minutes), 2), "last_change": iso(changes[-1][0])})
        rank = {"critical": 0, "warning": 1}
        flapping.sort(key=lambda a: (rank.get(a["severity"], 2), -a["changes"]))
        history = {(s["labels"].get("alertname"), s["labels"].get("severity")): [t for t, _ in s["points"]]
                   for s in self._alert_history(now, missing)}
        observed = {t for ts in history.values() for t in ts}
        active = {k for k, _ in firing} | {(a["alertname"], a["severity"]) for a in flapping}
        last = {k: max([t for t, _ in recent.get(k, [])] + history.get(k, [])) for k in set(recent) | {k for k, ts in history.items() if ts}}
        resolved = [] if not firing else sorted(
            ({"alertname": k[0], "severity": k[1], "last_seen_firing": iso(t), "hours_firing_7d": len(history.get(k, []))}
             for k, t in last.items() if k not in active and t >= now - 24 * HOUR),
            key=lambda a: a["last_seen_firing"], reverse=True)
        timers = self._timers(now, missing)
        alerts, watchdog = [], False
        for key, count in firing:
            if "Watchdog" in (key[0] or ""):
                watchdog = True
                continue
            row = {"alertname": key[0], "severity": key[1], "instances": int(count)}
            if observed:
                row.update(classify_alert(history.get(key, []), observed, now, timers.get(key)))
                del row["_start"]
            else:
                row["class"] = "unknown"
            alerts.append(row)
        alerts.sort(key=lambda a: (rank.get(a["severity"], 2), a["alertname"] or ""))
        groups = {c: [a for a in alerts if a["class"] == c] for c in ("new", "recurring", "chronic", "unknown")}
        resets = [a["alertname"] for a in alerts if a.get("timer_reset")]
        node_end = now - now % 300
        nodes = [(s["labels"].get("node", "?"), s["points"]) for s in
                 self._series(NODE_READY, node_end - 6 * HOUR, node_end, 300, "raw", missing, "node readiness") if s["points"]]
        latest = [(n, pts[-1][1]) for n, pts in nodes if pts[-1][0] >= node_end]
        flips = [(n, pts, node_changes(pts)) for n, pts in nodes]
        # Bounded: a read keeps a limited number of rows, and most ReplicaSets have no extra pods.
        before = {(l.get("exported_namespace"), l.get("created_by_name")): v for l, v in
                  self._at("topk(50, %s >= %d)" % (EXTRA_PODS % (" offset 1h", " offset 1h"), PILEUP), now, "raw", missing, "pod counts one hour ago")}
        piles = [((l.get("exported_namespace"), l.get("created_by_name")), v) for l, v in
                 self._at("topk(10, %s >= %d)" % (EXTRA_PODS % ("", ""), PILEUP), now, "raw", missing, "pod counts")]
        restarting = self._at(RESTARTING, now, "raw", missing, "restart count")
        releases = self._releases(now - 2 * HOUR, now, missing)
        out = {
            "as_of": iso(now),
            "alerts": {k: v for k, v in groups.items() if v},
            "chronic_critical": [a["alertname"] for a in groups["chronic"] if a["severity"] == "critical"],
            "flapping_alerts_6h": flapping,
            "resolved_last_24h": resolved[:10], "resolved_last_24h_total": len(resolved),
            "nodes_not_ready": sorted(n for n, v in latest if v < 1),
            "nodes_flapping_6h": [flapping_node(n, pts, c) for n, pts, c in flips if len(c) > FLAPS],
            "nodes_total": len(latest),
            "pod_pileups": [{"replicaset": "%s/%s" % k, "pods_beyond_desired": int(v),
                             "one_hour_ago": int(before[k]) if k in before else
                             "unknown" if "pod counts one hour ago" in missing else "below %d" % PILEUP}
                            for k, v in sorted(piles, key=lambda p: -p[1])],
            "abnormal_pressure": sorted(({"exporter": l.get("entity"), "pressure": round(v, 2)} for l, v in
                                         self._at(PRESSURE, now, "raw", missing, "node pressure")), key=lambda r: -r["pressure"]),
            "restarts_last_hour": [{"pod": "%s/%s" % (l.get("exported_namespace"), l.get("exported_pod")), "count": round(v)}
                                   for l, v in self._at(RESTARTS, now, "raw", missing, "restarts")],
            "pods_restarting_3_or_more_last_hour": int(restarting[0][1]) if restarting else 0,
            "scrape_targets_down": {l.get("job", "?"): int(v) for l, v in self._at(TARGETS, now, "raw", missing, "scrape targets")},
            "releases_last_2h": [{k: r[k] for k in ("at", "deployment")} for r in releases],
            "alert_pipeline": "watchdog firing, rules are evaluated" if watchdog else
                              "WATCHDOG NOT SEEN: an absence of alerts proves nothing right now",
            "could_not_observe": missing + ["StatefulSet and DaemonSet rollouts", "configuration changes that start no new Deployment revision",
                                            "events outside the cluster"],
            "reading": ["as_of is two minutes behind the clock: newer rule results may not be written yet.",
                        "Work on new first, then recurring. Chronic alerts are background: they did not start with this incident.",
                        "pod_pileups that grew since one_hour_ago need a person even when no alert fires: no rule covers them.",
                        "restarts_last_hour lists the top 5 only; the total is in pods_restarting_3_or_more_last_hour.",
                        "flapping_alerts_6h keep starting and stopping. firing_now false is a pause, not a recovery; look at critical ones first.",
                        "resolved_last_24h is sampled every minute for 6 hours and hourly before that, so short alerts can be missing.",
                        "A chronic critical alert is either an unhandled fault or a wrong rule. Say so; do not page on it as news.",
                        NOT_CAUSE],
        }
        out["_partial"] = bool(missing) or not watchdog
        if resets:
            out["timer_reset_note"] = ("Timers of %s restarted while the alerts kept firing, usually a rule engine restart. "
                                       "Their matching start times are not a shared incident." % ", ".join(sorted(set(resets))))
        return out

    def alert(self, alertname):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", alertname):
            raise PluginError("alertname must be the exact rule name from siren_triage")
        now, missing = time.time() - SETTLE, []
        pick = ',alertname="%s"' % alertname
        inst = self._at('ALERTS{alertstate="firing"%s}' % pick, now, "analytics", missing, "firing instances")
        hist = self._alert_history(now, missing)
        observed = {t for s in hist for t, _ in s["points"]}
        fired = sorted({t for s in hist if s["labels"].get("alertname") == alertname for t, _ in s["points"]})
        recent = [r for r in self._series(FIRING % pick, now - 6 * HOUR, now, 60, "analytics", missing, "last 6 hours") if r["points"]]
        minutes = sorted({t for r in recent for t, _ in r["points"]})
        ruled = {t for r in self._series("count(ALERTS)", now - 6 * HOUR, now, 60, "analytics", missing, "rule results") for t, _ in r["points"]}
        flips = transitions(minutes, ruled)
        flapping = len(flips) > FLAPS
        if not inst and not fired and not minutes:
            if missing:
                raise PluginError("could not read: " + ", ".join(missing))
            return {"alertname": alertname, "state": "not firing now or in the last 7 days", "as_of": iso(now)}
        rows, seen = inst, "now"
        if minutes and (flapping or not inst):  # between two bursts nothing fires, but the targets are known
            rows, seen = self._at("topk(%d, count_over_time(ALERTS{alertstate=\"firing\"%s}[6h:1m]))" % (MAX_INSTANCES + 1, pick),
                                  now, "analytics", missing, "instances in the last 6 hours"), "last 6 hours"
        labels = [{**{k: v for k, v in l.items() if k not in ("__name__", "alertname", "alertstate")},
                   **({"minutes_firing": int(v)} if seen != "now" else {})} for l, v in rows]
        common = {k: v for k, v in (labels[0] if labels else {}).items() if all(l.get(k) == v for l in labels)}
        out = {"alertname": alertname, "as_of": iso(now),
               "state": ("flapping, firing at as_of" if inst else "flapping, between two bursts at as_of: not recovered") if flapping
               else "firing" if inst else "not firing now",
               "severity": sorted({r["labels"].get("severity") or "none" for r in recent + hist
                                   if r["labels"].get("alertname") == alertname}),
               "instances": len(inst), "affected_seen": seen, "common_labels": common,
               "affected": [{k: v for k, v in l.items() if k not in common} for l in labels[:MAX_INSTANCES]],
               "affected_truncated": len(labels) > MAX_INSTANCES,
               "hours_firing_7d": len(fired), "hours_observed_7d": len(observed)}
        if minutes:
            out["last_6h"] = {"changes": len(flips), "firing_share": round(len(minutes) / max(1, len(ruled)), 2),
                              "last_seen_firing": iso(minutes[-1])}
        if inst:
            timers = [v for (n, _), v in self._timers(now, missing, '{alertname="%s"}' % alertname).items() if n == alertname]
            timer = max(timers) if timers else None
            info = classify_alert(fired, observed, now, timer)
            start = info.pop("_start")
            out.update(info)
            if info["class"] != "chronic":
                exact = timer is not None and not info["timer_reset"]
                onset = now - timer if exact else start
                rel = self._releases(onset - 6 * HOUR, onset, missing)
                near = [r for r in rel if r["_t"] >= onset - CHANGE_LOOKBACK]
                out["onset"] = {"at": iso(onset), "precision": "rule timer" if exact else "hourly sample",
                                "releases_30m_before": [{k: r[k] for k in ("at", "deployment")} for r in near],
                                "chance_of_a_release_anyway": round(coincidence([r["_t"] for r in rel], onset - 5.5 * HOUR, onset), 2)}
        out["_partial"] = bool(missing)
        out["could_not_observe"] = missing + ["StatefulSet and DaemonSet rollouts"]
        out["reading"] = [NOT_CAUSE, "instances counts what fires at as_of. affected covers the period in affected_seen, at most %d rows." % MAX_INSTANCES,
                          "If chance_of_a_release_anyway is above 0.2, a release before the onset is weak evidence on its own."]
        return out

    def timeline(self, window, end=None):
        now, missing = time.time() - SETTLE, []
        try:
            stop = now if end is None else min(now, self._parse_time(end, now))
        except Exception:               # noqa: BLE001
            raise PluginError("end must be an ISO 8601 time") from None
        span, step = WINDOWS[window]
        stop -= stop % step
        start = stop - span
        events, compressed, already, shaky = [], [], [], []
        history = self._series(FIRING % "", start, stop, step, "analytics", missing, "alert history")
        observed = {t for s in history for t, _ in s["points"]}
        if history and len(observed) < 0.95 * (span / step + 1):
            missing.append("alert state for %d%% of the window" % round(100 - 100 * len(observed) / (span / step + 1)))
        for s in history:
            name = s["labels"].get("alertname", "?")
            fired = {t for t, _ in s["points"]}
            flips = transitions(fired, observed)
            if observed and min(observed) in fired and "Watchdog" not in name:
                already.append({"alertname": name, "severity": s["labels"].get("severity"),
                                "still_firing_at_end": max(observed) in fired})
            if len(flips) > FLAPS:
                compressed.append({"alertname": name, "changes": len(flips), "first": iso(flips[0][0]), "last": iso(flips[-1][0])})
                continue
            events += [{"_t": t, "kind": "alert_started" if up else "alert_stopped", "what": name,
                        "severity": s["labels"].get("severity")} for t, up in flips]
        releases = self._releases(start, stop, missing)
        events += [{"_t": r["_t"], "kind": "release", "what": r["deployment"]} for r in releases]
        for s in self._series(NODE_READY, start, stop, step, "raw", missing, "node readiness"):
            node, changes = s["labels"].get("node", "?"), node_changes(s["points"])
            if len(changes) > FLAPS:
                shaky.append(flapping_node(node, s["points"], changes))
                continue
            events += [{"_t": t, "kind": "node_ready" if up else "node_not_ready", "what": node} for t, up in changes]
        rate = coincidence([r["_t"] for r in releases], start + CHANGE_LOOKBACK, stop)
        for e in events:
            if e["kind"] == "alert_started":
                e["releases_30m_before"] = sorted({r["deployment"] for r in releases if e["_t"] - CHANGE_LOOKBACK <= r["_t"] <= e["_t"]})
        events.sort(key=lambda e: e["_t"])
        cut = max(0, len(events) - MAX_EVENTS)
        return {"start": iso(start), "end": iso(stop), "resolution_seconds": step,
                "firing_at_start": sorted(already, key=lambda a: (a["still_firing_at_end"], a["alertname"])),
                "events": [{"at": iso(e.pop("_t")), **e} for e in events[cut:]], "earlier_events_omitted": cut,
                "flapping_alerts": compressed, "flapping_nodes": shaky, "_partial": bool(missing), "releases": len(releases), "chance_of_a_release_anyway": round(rate, 2),
                "could_not_observe": missing + ["StatefulSet and DaemonSet rollouts", "merges that were not deployed", "events outside the cluster"],
                "reading": [NOT_CAUSE, "events holds changes only. Alerts that were already firing are in firing_at_start.",
                            "chance_of_a_release_anyway is how often any moment here has a release in its previous 30 minutes. "
                            "Above 0.2, 'a release came first' is weak evidence on its own."]}

    def evidence(self, target, range):
        span, step = EVIDENCE_RANGES[range]
        now, missing = time.time() - SETTLE, []
        stop = now - now % step
        start = stop - span
        width = "[%dm]" % (step // 60)   # rate window equals the step, so neighbouring samples share no data
        got = {}
        for name, expr in list(self._signals.items()) + [("_coverage", COVERAGE)]:
            rows = self._series(expr.replace("[20m]", width), start, stop, step, "raw", missing, name)
            pts = dict(rows[0]["points"]) if len(rows) == 1 else {}
            if len(pts) >= 0.9 * span / step:
                got[name] = pts
            elif name not in missing:
                missing.append(name)
        if target not in got:
            raise PluginError("not enough data for %s over %s" % (target, range))
        times = sorted(set.intersection(*(set(v) for v in got.values())))
        pairs = [(a, b) for a, b in zip(times, times[1:]) if b - a == step]
        if len(pairs) < 0.8 * span / step or len(got) < 3:
            raise PluginError("too many gaps to test associations over " + range)
        diffs = {k: [v[b] - v[a] for a, b in pairs] for k, v in got.items()}
        coverage = diffs.pop("_coverage", None)
        gapless = len(pairs) == len(times) - 1
        period = 24 * HOUR // step if range == "7d" and gapless else None
        rows = evidence(diffs, target, coverage, period)
        for row in rows:
            lag = row.pop("lag_steps")
            row["name"], row["label"] = SIGNAL_NAMES.get(row["signal"], row["signal"]), LEVELS[row["level"]]
            row["order"] = ("same step" if lag == 0 else "%s moves first by about %d min" %
                            (row["signal"] if lag > 0 else target, abs(lag) * step // 60))
            row["why_not_higher"] = [REASONS[w] for w in row["blocked_by"]]
        return {"target": target, "target_name": SIGNAL_NAMES.get(target, target), "start": iso(start), "end": iso(stop),
                "step_seconds": step, "samples": len(pairs), "tested": len(rows), "associations": rows,
                "method": "changes between steps; circular-shift null with the lag scan included; "
                          "Benjamini-Hochberg over the signals in this call; L2 also survives removal of the strongest "
                          "common movement (first principal component) of the other signals",
                "could_not_observe": missing,
                "reading": [NOT_CAUSE, "Only one common movement is removed. Several L2 signals in one answer can still share a second "
                            "driver, such as one batch workload: report them as one group, not as separate findings.",
                            "Report only L1 and above as associations; L0 means not confirmed, not 'unrelated'.",
                            "The correction covers one call. Asking for every target in turn raises the chance of a false finding."]}
