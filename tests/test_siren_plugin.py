"""Siren AI plugin: question-level tools, evidence limits, and the authenticated MCP endpoint."""
import http.client
import json
import math
import pathlib
import random
import re
import time
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from test_ops_lens_siren import load

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOUR = 3600


@pytest.fixture
def lens():
    return load()


@pytest.fixture
def S(lens):
    return lens.siren_plugin


# ------------------------------------------------------------------ evidence
def white(rnd, n=336):
    return [rnd.gauss(0, 1) for _ in range(n)]


def by_signal(rows, name):
    return next(r for r in rows if r["signal"] == name)


def test_unrelated_autocorrelated_changes_rarely_pass(S):
    rnd, calls, wrong = random.Random(3), 40, 0
    for _ in range(calls):
        diffs = {}
        for k in range(10):
            v = [0.0]
            for _ in range(336):
                v.append(0.9 * v[-1] + rnd.gauss(0, 1))
            diffs[k] = v[1:]
        wrong += any(r["level"] for r in S.evidence(diffs, 0, None, 48))
    assert wrong <= 6                   # 5% is 2 of 40; 7 or more has probability below 1%


def test_real_lagged_link_is_found_and_never_exceeds_l2(S):
    rnd = random.Random(5)
    diffs = {k: white(rnd) for k in range(10)}
    diffs[0] = [diffs[1][i - 2] + rnd.gauss(0, 1) for i in range(336)]
    row = by_signal(S.evidence(diffs, 0, None, 48), 1)
    assert (row["level"], row["lag_steps"], row["blocked_by"]) == (2, 2, ["no_intervention_evidence"])
    assert max(S.LEVELS) == 2


def test_one_day_of_data_stops_at_l1(S):
    rnd = random.Random(5)
    diffs = {k: white(rnd, 288) for k in range(10)}
    diffs[0] = [a + rnd.gauss(0, 1) for a in diffs[1]]
    row = by_signal(S.evidence(diffs, 0), 1)
    assert row["level"] == 1 and "daily_cycle_untested" in row["blocked_by"]


def test_each_false_lead_is_named(S):
    rnd = random.Random(7)
    cyc = [3 * math.sin(2 * math.pi * i / 48) for i in range(336)]
    diffs = {k: white(rnd) for k in range(10)}
    for k in (0, 1):
        diffs[k] = [a + b for a, b in zip(diffs[k], cyc)]
    row = by_signal(S.evidence(diffs, 0, None, 48), 1)
    assert row["level"] == 0 and row["blocked_by"][0] in ("shared_daily_cycle", "not_significant")

    coverage = [rnd.choice([0, 0, 0, 5, -5]) for _ in range(336)]
    diffs = {k: white(rnd) for k in range(10)}
    for k in (0, 1):
        diffs[k] = [a + b for a, b in zip(diffs[k], coverage)]
    assert "collection_artifact" in by_signal(S.evidence(diffs, 0, coverage, 48), 1)["blocked_by"]

    shared = white(rnd)
    diffs = {k: [a + 2 * b for a, b in zip(white(rnd), shared)] for k in range(10)}
    row = by_signal(S.evidence(diffs, 0, None, 48), 1)
    assert row["level"] == 1 and "common_mode" in row["blocked_by"]


# -------------------------------------------------------------------- alerts
def test_alert_classes_and_timer_reset(S):
    now = 200 * HOUR + 600.0
    grid = {h * HOUR for h in range(32, 201)}
    chronic = S.classify_alert(grid, grid, now, 11 * HOUR)
    assert chronic["class"] == "chronic" and chronic["timer_reset"] and chronic["running_since_is_lower_bound"]
    fresh = S.classify_alert({199 * HOUR, 200 * HOUR}, grid, now, 1.3 * HOUR)
    assert fresh["class"] == "new" and not fresh["timer_reset"]
    again = S.classify_alert({50 * HOUR, 51 * HOUR, 200 * HOUR}, grid, now, 900)
    assert again["class"] == "recurring" and again["running_since"] == S.iso(200 * HOUR)
    days = S.classify_alert({h * HOUR for h in range(150, 201)}, grid, now, 11 * HOUR)
    assert days["class"] == "chronic" and days["firing_share_7d"] < 0.8
    just_now = S.classify_alert(set(), grid, now, 120)
    assert just_now["class"] == "new" and just_now["running_since"] == S.iso(now - 120)


def test_rule_store_outage_is_neither_recovery_nor_onset(S):
    observed = {t for t in range(0, 6000, 60) if not 1200 <= t <= 2400}
    assert S.transitions(observed, observed) == []
    assert S.transitions({t for t in observed if t >= 3000}, observed) == [(3000, True)]


def test_coincidence_rate(S):
    assert S.coincidence([], 0, 6 * HOUR) == 0
    assert S.coincidence(list(range(0, 6 * HOUR, 1200)), 0, 6 * HOUR) == 1
    assert 0.07 < S.coincidence([3 * HOUR], 0, 6 * HOUR) < 0.1


# --------------------------------------------------------------------- tools
def cluster(lens, fail=()):
    """A small fake cluster: one chronic, one new alert, one release 10 minutes before the new one."""
    now = time.time()
    seen = []

    def rng(expr, start, end, step, ds="raw"):
        seen.append(expr)
        if any(f in expr for f in fail):
            raise lens.ToolError("query failed: " + expr)
        grid = [start + i * step for i in range(int((end - start) // step) + 1)]
        one = lambda labels, v=1.0: {"labels": labels, "points": [(t, v) for t in grid]}
        onset = now - 1200
        if "ALERTS_FOR_STATE" in expr:
            return [one({"alertname": "OldFault", "severity": "critical"}, 11 * HOUR),
                    one({"alertname": "FreshFault", "severity": "warning"}, 1200.0)]
        if expr.startswith("ALERTS{"):
            return [one({"alertname": "FreshFault", "namespace": "shop", "pod": "p%d" % i}) for i in range(2)]
        if "ALERTS" in expr:
            return [one({"alertname": "OldFault", "severity": "critical"}, 10.0),
                    one({"alertname": "TheWatchdog", "severity": "warning"})] + [
                    s for s in [{"labels": {"alertname": "FreshFault", "severity": "warning"},
                                 "points": [(t, 2.0) for t in grid if t >= onset]}] if s["points"]]
        if "kube_replicaset_created" in expr:
            created, floor = onset - 600, float(expr.rsplit("> ", 1)[1])
            return [one({"exported_namespace": "shop", "owner_name": "cart", "replicaset": "cart-1"}, created)] if created > floor else []
        if "kube_node_status_condition" in expr:
            return [one({"node": "a"}), one({"node": "b"}, 0.0)]
        return []
    lens.prom_range = rng
    return seen


def test_triage_puts_the_new_alert_first_and_explains_the_reset(lens):
    seen = cluster(lens)
    out = lens.call_plugin("siren_triage", {})
    assert [a["alertname"] for a in out["alerts"]["new"]] == ["FreshFault"]
    assert [a["alertname"] for a in out["alerts"]["chronic"]] == ["OldFault"] == out["chronic_critical"]
    assert "OldFault" in out["timer_reset_note"]
    assert out["nodes_not_ready"] == ["b"] and out["alert_pipeline"].startswith("watchdog firing")
    assert [r["deployment"] for r in out["releases_last_2h"]] == ["shop/cart"]
    assert len(seen) <= 11
    lens.call_plugin("siren_triage", {})
    assert len(seen) <= 11              # served from cache


def test_failed_reads_are_reported_without_the_query(lens):
    cluster(lens, fail=("ALERTS",))
    out = lens.call_plugin("siren_triage", {})
    assert out["alerts"] == {} and "firing alerts" in out["could_not_observe"]
    assert out["alert_pipeline"].startswith("WATCHDOG NOT SEEN")
    assert "count by" not in json.dumps(out)


def test_alert_and_timeline_carry_the_base_rate(lens):
    cluster(lens)
    out = lens.call_plugin("siren_alert", {"alertname": "FreshFault"})
    assert out["class"] == "new" and out["common_labels"] == {"namespace": "shop"} and len(out["affected"]) == 2
    assert [r["deployment"] for r in out["onset"]["releases_30m_before"]] == ["shop/cart"]
    assert 0 < out["onset"]["chance_of_a_release_anyway"] < 0.2
    line = lens.call_plugin("siren_timeline", {"window": "6h"})
    kinds = [(e["kind"], e["what"]) for e in line["events"]]
    assert kinds == [("release", "shop/cart"), ("alert_started", "FreshFault")]
    assert line["events"][1]["releases_30m_before"] == ["shop/cart"]
    assert "cause" in " ".join(line["reading"])


def test_late_alert_samples_do_not_look_like_recovery(lens):
    """Rule results reach the store up to 90 s late, so a read at the current moment misses alerts."""
    cluster(lens)
    complete, written = lens.prom_range, time.time() - 90

    def late(expr, start, end, step, ds="raw"):
        rows = complete(expr, start, end, step, ds)
        if ds == "analytics":
            rows = [{**r, "points": [p for p in r["points"] if p[0] <= written]} for r in rows]
        return rows
    lens.prom_range = late
    out = lens.call_plugin("siren_triage", {})
    assert out["alert_pipeline"].startswith("watchdog firing") and out["alerts"]["chronic"] and out["alerts"]["new"]
    assert out["resolved_last_24h"] == []
    assert not [e for e in lens.call_plugin("siren_timeline", {"window": "1h"})["events"] if e["kind"] == "alert_stopped"]


def test_incomplete_triage_is_not_kept(lens, monkeypatch):
    cluster(lens, fail=("ALERTS",))
    assert lens.call_plugin("siren_triage", {})["alert_pipeline"].startswith("WATCHDOG NOT SEEN")
    cluster(lens)
    clock = time.time() + 11
    monkeypatch.setattr(lens.siren_plugin.time, "time", lambda: clock)
    out = lens.call_plugin("siren_triage", {})
    assert out["alert_pipeline"].startswith("watchdog firing") and "_partial" not in out


def test_pileups_flapping_nodes_and_resolved_alerts_are_visible(lens):
    cluster(lens)
    usual, gone = lens.prom_range, time.time() - 2 * HOUR

    def rng(expr, start, end, step, ds="raw"):
        grid = [start + i * step for i in range(int((end - start) // step) + 1)]
        if "kube_pod_info" in expr:
            n = 100.0 if "offset 1h" in expr else 112.0
            return [{"labels": {"exported_namespace": "net", "created_by_name": "relay-1"}, "points": [(t, n) for t in grid]}]
        if expr.startswith("count(sum by"):
            return [{"labels": {}, "points": [(t, 18.0) for t in grid]}]
        rows = usual(expr, start, end, step, ds)
        if "kube_node_status_condition" in expr:
            rows.append({"labels": {"node": "shaky"}, "points": [(t, float(i % 2)) for i, t in enumerate(grid)]})
        if expr.startswith("count by (alertname"):
            rows.append({"labels": {"alertname": "DiskFull", "severity": "warning"}, "points": [(t, 1.0) for t in grid if t <= gone]})
        return [r for r in rows if r["points"]]
    lens.prom_range = rng
    out = lens.call_plugin("siren_triage", {})
    assert out["pod_pileups"] == [{"replicaset": "net/relay-1", "pods_beyond_desired": 112, "one_hour_ago": 100}]
    assert out["pods_restarting_3_or_more_last_hour"] == 18
    assert [a["alertname"] for a in out["resolved_last_24h"]] == ["DiskFull"]
    assert [n["node"] for n in out["nodes_flapping_6h"]] == ["shaky"] and out["nodes_flapping_6h"][0]["ready_share"] == 0.49
    line = lens.call_plugin("siren_timeline", {"window": "6h"})
    assert {a["alertname"]: a["still_firing_at_end"] for a in line["firing_at_start"]} == {"OldFault": True, "DiskFull": False}
    assert [n["node"] for n in line["flapping_nodes"]] == ["shaky"]
    assert not [e for e in line["events"] if e["what"] == "shaky"]


def test_flapping_critical_alert_is_not_called_resolved(lens):
    cluster(lens)
    usual = lens.prom_range

    def rng(expr, start, end, step, ds="raw"):
        rows = usual(expr, start, end, step, ds)
        if expr.startswith("count by (alertname"):
            grid = [start + i * step for i in range(int((end - start) // step) + 1)]
            # Off at every hourly sample and now; on for five minutes in every ten during the last 6 hours.
            pts = [(t, 1.0) for i, t in enumerate(grid) if i % 10 in (3, 4, 5, 6, 7)] if step == 60 else [(grid[-10], 1.0)]
            rows.append({"labels": {"alertname": "DnsDown", "severity": "critical"}, "points": pts})
        return rows
    lens.prom_range = rng
    out = lens.call_plugin("siren_triage", {})
    row = out["flapping_alerts_6h"][0]
    assert (row["alertname"], row["firing_now"]) == ("DnsDown", False) and row["changes"] > 60
    assert "DnsDown" not in json.dumps(out["resolved_last_24h"])


def test_alert_between_two_bursts_does_not_read_as_recovered(lens):
    cluster(lens)
    usual = lens.prom_range

    def rng(expr, start, end, step, ds="raw"):
        grid = [start + i * step for i in range(int((end - start) // step) + 1)]
        if 'alertname="DnsDown"' in expr:
            if expr.startswith("topk("):
                return [{"labels": {"alertname": "DnsDown", "severity": "critical", "node": n}, "points": [(end, v)]} for n, v in (("a", 37.0), ("b", 31.0))]
            pts = [(t, 1.0) for i, t in enumerate(grid) if i % 10 in (3, 4, 5, 6, 7)] if step == 60 and len(grid) > 1 else []
            return [{"labels": {"alertname": "DnsDown", "severity": "critical"}, "points": pts}]
        return usual(expr, start, end, step, ds)
    lens.prom_range = rng
    out = lens.call_plugin("siren_alert", {"alertname": "DnsDown"})
    assert out["state"].startswith("flapping, between") and out["instances"] == 0 and out["severity"] == ["critical"]
    assert out["last_6h"]["changes"] > 60 and out["affected_seen"] == "last 6 hours"
    assert out["affected"] == [{"node": "a", "minutes_firing": 37}, {"node": "b", "minutes_firing": 31}]
    assert lens.call_plugin("siren_alert", {"alertname": "FreshFault"})["state"] == "firing"


def test_silent_rule_store_is_unknown_not_resolved(lens):
    cluster(lens)
    usual, stopped = lens.prom_range, time.time() - 1800

    def rng(expr, start, end, step, ds="raw"):
        rows = usual(expr, start, end, step, ds)
        return [{**r, "points": [p for p in r["points"] if p[0] <= stopped]} for r in rows] if ds == "analytics" else rows
    lens.prom_range = rng
    out = lens.call_plugin("siren_triage", {})
    assert out["alert_pipeline"].startswith("WATCHDOG NOT SEEN") and out["resolved_last_24h"] == []


def test_every_triage_read_fits_the_row_limit(lens):
    """The store read keeps 200 rows and drops the rest without a word, so wide queries must be bounded."""
    seen = cluster(lens)
    lens.call_plugin("siren_triage", {})
    wide = [q for q in seen if "kube_pod_info" in q]
    assert len(wide) == 2 and all(q.startswith("topk(") for q in wide)


def test_evidence_tool_end_to_end(lens):
    rnd, store = random.Random(11), {}

    def rng(expr, start, end, step, ds="raw"):
        assert "[20m]" not in expr
        n = int((end - start) // step) + 1
        walk = store.setdefault(expr, [])
        while len(walk) < n:
            walk.append((walk[-1] if walk else 100.0) + rnd.gauss(0, 1))
        return [{"labels": {}, "points": [(start + i * step, walk[i]) for i in range(n)]}]
    lens.prom_range = rng
    out = lens.call_plugin("siren_evidence", {"target": "cpu", "range": "7d"})
    assert out["tested"] == len(lens.VIEW_SIGNALS) - 1 and out["samples"] == 336
    assert all(r["level"] <= 2 and r["why_not_higher"] for r in out["associations"])
    assert set(lens.siren_plugin.SIGNAL_NAMES) == set(lens.VIEW_SIGNALS)


@pytest.mark.parametrize("name,args", [
    ("siren_evidence", {"target": "up", "range": "7d"}), ("siren_evidence", {"target": "cpu"}),
    ("siren_triage", {"expr": "up"}), ("siren_alert", {"alertname": 'x"} or up{a="'}),
    ("siren_timeline", {"window": "6h", "end": "nonsense"}), ("siren_timeline", {"window": ["6h"]}), ("get_series_summary", {"expr": "up"})])
def test_inputs_are_closed(lens, name, args):
    lens.prom_range = lambda *a: pytest.fail("a rejected call must not query")
    with pytest.raises(lens.ToolError):
        lens.call_plugin(name, args)


def test_cache_is_separated_by_visibility(lens):
    cluster(lens)
    lens._REQ.filters = None
    a = lens.call_plugin("siren_triage", {})
    lens._REQ.filters = ['{tenant="x"}']
    try:
        assert lens.call_plugin("siren_triage", {}) is not a
    finally:
        lens._REQ.filters = None


# ------------------------------------------------------------------ endpoint
def test_endpoint_requires_login_and_lists_only_plugin_tools(lens):
    cluster(lens)
    lens.AUTH_MODE, lens.PUBLIC_URL = "required", "https://siren.example"

    def identity(token):
        if token != "ok":
            raise lens.AuthError("login required")
        return {"filters": None, "sub": "u", "orgs": ["re8ch"]}
    lens.resolve_identity = identity
    server = ThreadingHTTPServer(("127.0.0.1", 0), lens.Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        def ask(method, path, body=None, token=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=10)
            conn.request(method, path, json.dumps(body) if body else None, {"Authorization": "Bearer " + token} if token else {})
            r = conn.getresponse()
            return r.status, r.headers, json.loads(r.read() or b"null")
        rpc = lambda m, p=None: {"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}
        code, headers, _ = ask("POST", "/plugin/mcp", rpc("tools/list"))
        meta = re.search(r'resource_metadata="https://siren.example([^"]+)"', headers["WWW-Authenticate"]).group(1)
        assert code == 401 and ask("GET", meta)[2]["resource"] == "https://siren.example/plugin/mcp"
        assert ask("GET", "/.well-known/oauth-protected-resource")[2]["resource"] == "https://siren.example/mcp"
        assert ask("GET", "/plugin/mcp")[0] == 405
        assert ask("POST", "/plugin/mcp", rpc("initialize"), "ok")[2]["result"]["serverInfo"]["name"] == "siren-observer"
        tools = ask("POST", "/plugin/mcp", rpc("tools/list"), "ok")[2]["result"]["tools"]
        assert {t["name"] for t in tools} == {"siren_triage", "siren_alert", "siren_timeline", "siren_evidence"}
        assert "siren_triage" not in {t["name"] for t in ask("POST", "/mcp", rpc("tools/list"), "ok")[2]["result"]["tools"]}
        got = ask("POST", "/plugin/mcp", rpc("tools/call", {"name": "siren_triage"}), "ok")[2]["result"]
        assert got["structuredContent"]["alerts"]["new"]
        assert ask("POST", "/plugin/mcp", rpc("tools/call", {"name": "get_candles", "arguments": {"expr": "up"}}), "ok")[2]["result"]["isError"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
