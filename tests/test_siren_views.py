"""Siren live views: one endpoint, real names when signed in, HMAC handles when anonymous."""
import http.client
import json
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from test_ops_lens_siren import load

NOW = 1797859200.0


def fake_data(lens):
    def instant(expr, ds="raw"):
        if "siren_entity_pressure" in expr:
            return [{"metric": {"entity": "10.68.8.53:9100"}, "value": [NOW, "0.64"]}]
        if "kube_node_status_condition" in expr:
            return [{"metric": {"node": "r640"}, "value": [NOW, "1"]},
                    {"metric": {"node": "muaya-ecs"}, "value": [NOW, "0"]}]
        if "exported_pod" in expr:
            return [{"metric": {"exported_namespace": "kube-system", "exported_pod": "cilium-abcde"}, "value": [NOW, "40"]},
                    {"metric": {"exported_namespace": "x", "exported_pod": "y", "tenant": "customer-a"}, "value": [NOW, "9"]}]
        if "ALERTS" in expr:
            return [{"metric": {"alertname": "Re8chScrapeTargetDown", "severity": "warning", "owner": "ops@example.com"},
                     "value": [NOW, "22"]}]
        if "by (job)" in expr:
            return [{"metric": {"job": "observability-system/kubelet-cadvisor"}, "value": [NOW, "10"]}]
        return [{"metric": {}, "value": [NOW, "6510"]}]

    def rng(expr, start, end, step, ds="raw"):
        labels = {"node": "r640"} if "by (node)" in expr else {}
        return [{"labels": labels, "points": [(start + i * step, float(i)) for i in range(5)]}]

    lens.prom_instant = instant
    lens.prom_range = rng


@pytest.fixture
def lens():
    mod = load()
    mod.HANDLE_KEY = "test-key"
    fake_data(mod)
    return mod


def test_public_triage_hides_every_name_and_address(lens):
    doc = lens.build_view("triage", "24h", public=True, now=NOW)
    text = json.dumps(doc)
    for real in ("r640", "muaya-ecs", "10.68.8.53", "kube-system", "cilium", "kubelet-cadvisor", "example.com", "customer-a"):
        assert real not in text
    assert doc["evidenceClass"] == "live-anonymized" and doc["handleEpoch"] == "2026-12"
    kinds = {s["labels"]["kind"] for s in doc["series"]}
    assert {"node", "exporter", "pod", "job", "alert", "cluster"} <= kinds
    assert all(set(s["labels"]) <= lens._ALLOWED_LABELS for s in doc["series"])


def test_handles_are_stable_across_views_and_rotate_by_month(lens):
    a = lens.build_view("triage", "24h", public=True, now=NOW)
    b = lens.build_view("nodes", "6h", public=True, now=NOW)
    h = lambda doc: {s["labels"].get("subject") for s in doc["series"] if s["labels"]["kind"] == "node"}
    assert lens.subject_handle("node", "r640", "2026-12") in h(a) & h(b)
    assert lens.subject_handle("node", "r640", "2026-12") != lens.subject_handle("node", "r640", "2027-01")
    assert len(lens.subject_handle("node", "r640", "2026-12")) == 2 + 16


def test_private_view_keeps_real_names(lens):
    doc = lens.build_view("triage", "24h", public=False, now=NOW)
    subjects = {s["labels"].get("subject") for s in doc["series"]}
    assert {"r640", "kube-system/cilium-abcde", "10.68.8.53:9100"} <= subjects
    assert doc["evidenceClass"] == "authenticated"


def test_public_fails_closed(lens):
    lens.HANDLE_KEY = ""
    with pytest.raises(lens.ToolError):
        lens.build_view("triage", "24h", public=True, now=NOW)
    lens.HANDLE_KEY = "k"
    with pytest.raises(lens.ToolError):
        lens.assert_public_safe({"series": [{"labels": {"kind": "node", "subject": "r640"}}]})
    with pytest.raises(lens.ToolError):
        lens.assert_public_safe({"series": [{"labels": {"kind": "alert", "alertname": "10.0.0.1"}}]})
    with pytest.raises(ValueError):
        lens.build_view("up", "24h", public=True, now=NOW)
    with pytest.raises(ValueError):
        lens.build_view("triage", "30d", public=True, now=NOW)


def test_http_mode_follows_the_session(lens):
    lens.AUTH_MODE = "required"
    lens.resolve_identity = lambda token: {"filters": None, "sub": "u", "orgs": ["re8ch"]} if token == "ok" else (_ for _ in ()).throw(lens.AuthError("x"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), lens.Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        def get(path, token=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            conn.request("GET", path, headers={"Authorization": "Bearer " + token} if token else {})
            r = conn.getresponse()
            return r.status, r.getheader("X-Siren-Mode"), json.loads(r.read())
        code, mode, doc = get("/v1/views/nodes?range=6h")
        assert (code, mode) == (200, "public") and "r640" not in json.dumps(doc)
        code, mode, doc = get("/v1/views/nodes?range=6h", "ok")
        assert (code, mode) == (200, "private") and "r640" in json.dumps(doc)
        assert get("/v1/views/nodes?range=6h", "expired")[1] == "public"
        assert get("/v1/views/nope")[0] == 400
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_siren_host_root_sends_browsers_to_the_website(lens):
    server = ThreadingHTTPServer(("127.0.0.1", 0), lens.Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        def get(path, host):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            conn.request("GET", path, headers={"Host": host})
            r = conn.getresponse()
            r.read()
            return r.status, r.getheader("Location")
        assert get("/", "siren.service.re8ch.com") == (302, lens.SIREN_WEBSITE)
        assert get("/healthz", "siren.service.re8ch.com")[0] == 200
        assert get("/", "ops-lens.tools.re8ch.com")[0] == 200
    finally:
        server.shutdown()
        thread.join()


def test_public_scheduling_names_no_machine_and_keeps_why(lens):
    def rng(expr, start, end, step, ds="raw"):
        points = [(start, 1.0), (end, 2.0)]
        if "label_replace" in expr:
            source = "plugin" if "by (plugin)" in expr else "queue" if "by (queue)" in expr else "result"
            state = {"plugin": "NodeAffinity", "queue": "unschedulable", "result": "scheduled"}[source]
            return [{"labels": {source: state, "state": state}, "points": points}]
        return [{"labels": {"node": "r640"}, "points": points}]

    lens.prom_range = rng
    doc = lens.build_view("scheduling", "1h", public=True, now=NOW)
    assert not doc["failed"] and "r640" not in json.dumps(doc)
    assert all(set(s["labels"]) <= lens._ALLOWED_LABELS for s in doc["series"])
    by = {s["metric"]: s["labels"] for s in doc["series"]}
    assert by["refused_by"] == {"kind": "cluster", "state": "NodeAffinity"}
    assert by["pods_waiting"] == {"kind": "cluster", "state": "unschedulable"}
    machines = {m: v for m, v in by.items() if v["kind"] == "node"}
    assert set(machines) == {"machine_pods", "machine_placed", "machine_shut", "machine_cordoned", "node_ready"}
    # one handle for a machine in every metric, or the page could not put them together
    assert {v["subject"] for v in machines.values()} == {lens.subject_handle("node", "r640", "2026-12")}
