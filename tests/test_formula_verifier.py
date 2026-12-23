"""Tests for verification/siren_verify: the verifier must itself be verified.

Fast and offline. Engine-backed checks run only when the binaries exist
(``promtool`` / ``vmalert-tool`` on PATH, ``SIREN_VERIFY_VM_URL`` set).
"""
import json
import math
import os
import random
import shutil
from pathlib import Path

import pytest
import yaml

from verification.siren_verify import evaluator as E
from verification.siren_verify import lint, live, model, properties
from verification.siren_verify import promql as P
from verification.siren_verify import semantics as S

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = ROOT / "clusters/re8ch"


def _model_from(docs, tmp_path):
    f = tmp_path / "r.yaml"
    f.write_text(yaml.safe_dump_all(docs))
    return model.load([f])


def _vmrule(*rules, interval="30s"):
    return {"apiVersion": "operator.victoriametrics.com/v1beta1", "kind": "VMRule",
            "metadata": {"name": "t"}, "spec": {"groups": [{"name": "g", "interval": interval, "rules": list(rules)}]}}


def _vmalert(write_url, read_url="http://vmselect.ns.svc:8481/select/0/prometheus"):
    return {"apiVersion": "operator.victoriametrics.com/v1beta1", "kind": "VMAlert", "metadata": {"name": "a"},
            "spec": {"datasource": {"url": read_url}, "remoteWrite": {"url": write_url}}}


# ------------------------------------------------------------------ parser
def test_every_production_formula_parses():
    m = model.load([CLUSTER])
    assert m.rules, "no rules found"
    failures = [(o.name if hasattr(o, "name") else o.where, o.parse_error)
                for o in [*m.rules, *m.queries] if o.parse_error]
    assert failures == []


def test_parser_precedence_and_modifiers():
    n = P.parse('a / on (x) group_left (y) b > 1 and c unless d')
    assert isinstance(n, P.Binary) and n.op == "unless"
    inner = n.lhs
    assert inner.op == "and"
    cmp_ = inner.lhs
    assert cmp_.op == ">" and cmp_.lhs.op == "/" and cmp_.lhs.on == ["x"] and cmp_.lhs.group == "left"
    assert P.output_labels(P.parse("histogram_quantile(0.9, sum by (le, svc) (rate(x_bucket[5m])))")) == {"svc"}


# ------------------------------------------------------------------ static checks
def test_absence_trap_is_flagged_and_fix_is_not(tmp_path):
    bad = {"alert": "AgentMissing", "expr": 'count by (node) (up{service="agent"} == 1) < 1', "for": "5m"}
    good = {"alert": "AgentMissing2", "expr": 'max by (node) (kube_node_status_condition == 1) '
                                              'unless on (node) (up{service="agent"} == 1)', "for": "5m"}
    found = {(f.check, f.where) for f in lint.run(_model_from([_vmrule(bad, good)], tmp_path))}
    assert ("absence-trap", "alert:AgentMissing") in found
    assert ("absence-trap", "alert:AgentMissing2") not in found


def test_remote_write_path_counterexample(tmp_path):
    """Historical incident: vmalert remoteWrite URL carried /api/v1/write twice."""
    m = _model_from([_vmalert("http://vmsingle-a.ns.svc:8429/api/v1/write")], tmp_path)
    assert any(f.check == "remote-write-path" and f.severity == "error" for f in lint.run(m))


def test_recordings_read_from_the_wrong_store(tmp_path):
    """Historical incident: recordings land in analytics, consumers query the raw store."""
    ds = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "ds"},
          "data": {"datasources.yaml": yaml.safe_dump({"datasources": [
              {"uid": "raw", "url": "http://vmselect.ns.svc:8481/select/0/prometheus", "isDefault": True,
               "type": "prometheus"},
              {"uid": "analytics", "url": "http://vmsingle-a.ns.svc:8429", "type": "prometheus"}]})}}
    dash = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "d"},
            "data": {"x.json": json.dumps({"panels": [{"title": "p", "targets": [{"expr": "job:req:rate5m"}]}]})}}
    rules = _vmrule({"record": "job:req:rate5m", "expr": "sum by (job) (rate(req_total[5m]))"},
                    {"record": "job:req:ratio", "expr": "job:req:rate5m / 2"})
    m = _model_from([ds, dash, rules, _vmalert("http://vmsingle-a.ns.svc:8429")], tmp_path)
    checks = {(f.check, f.where) for f in lint.run(m)}
    assert ("consumer-reads-wrong-store", "dashboard:x.json › p") in checks
    assert ("chained-record-unreadable", "record:job:req:ratio") in checks


def test_alert_state_is_readable_from_the_derived_store(tmp_path):
    """vmalert writes ALERTS next to the recordings; other raw series are not there."""
    def configmap(name, value):
        return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name}, "data": {name: value}}
    ds = configmap("datasources.yaml", yaml.safe_dump({"datasources": [
        {"uid": "raw", "url": "http://vmselect.ns.svc:8481/select/0/prometheus", "isDefault": True, "type": "prometheus"},
        {"uid": "analytics", "url": "http://vmsingle-a.ns.svc:8429", "type": "prometheus"}]}))
    dash = configmap("x.json", json.dumps({"panels": [
        {"title": metric, "datasource": {"uid": "analytics"}, "targets": [{"expr": metric}]}
        for metric in ("ALERTS", "req_total")]}))
    rules = _vmrule({"record": "job:req:rate5m", "expr": "sum by (job) (rate(req_total[5m]))"})
    m = _model_from([ds, dash, rules, _vmalert("http://vmsingle-a.ns.svc:8429")], tmp_path)
    assert {f.where for f in lint.run(m) if f.check == "consumer-reads-raw-from-derived-store"} == {
        "dashboard:x.json › req_total"}


def test_window_and_unit_checks(tmp_path):
    rules = _vmrule({"record": "svc:req:rate5m", "expr": "sum(rate(req_total[1m]))"},
                    {"alert": "R", "expr": "sum(rate(err_total[5m])) / sum(rate(req_total[5m])) > 5"},
                    {"record": "svc:lat:p95_5m",
                     "expr": "histogram_quantile(0.95, sum by (svc) (rate(lat_milliseconds_bucket[5m])))"})
    m = _model_from([rules], tmp_path)
    checks = {f.check for f in lint.run(m, metric_interval={"req_total": 60.0})}
    assert {"record-window-mismatch", "ratio-threshold-out-of-range", "quantile-without-le",
            "unit-hidden-in-name", "window-too-short"} <= checks


def test_production_has_no_new_error_findings():
    """The CI ratchet: every error-level finding is either fixed or explicitly accepted."""
    accepted = set(json.loads((ROOT / "verification/baseline.json").read_text())["accepted"])
    errors = {f"{f.check}|{f.where}" for f in lint.run(model.load([CLUSTER])) if f.severity == "error"}
    assert errors - accepted == set(), "new error-level findings; fix them or justify them in baseline.json"


# ------------------------------------------------------------------ live judge
def test_live_judge_detects_vacuity_and_label_collision(tmp_path):
    rules = _vmrule({"record": "ns:replicas:sum", "expr": "sum by (namespace) (kube_deployment_spec_replicas)"},
                    {"alert": "Drops", "expr": "sum(rate(hubble_drop_total[5m])) > 5"})
    m = _model_from([rules], tmp_path)
    ans = {
        "exists:default": [{"metric": {"__name__": "kube_deployment_spec_replicas"}, "value": [0, "3"]}],
        "collision|namespace": [{"metric": {"__name__": "kube_deployment_spec_replicas"}, "value": [0, "3"]}],
    }
    findings, _ = live.judge(m, ans)
    checks = {(f.check, f.where) for f in findings}
    assert ("label-collision", "record:ns:replicas:sum") in checks
    assert ("vacuous-input", "alert:Drops") in checks


# ------------------------------------------------------------------ evaluator
def test_absence_semantics_on_empty_input():
    db = E.TSDB()
    db.add_const("kube_node_status_condition", {"node": "n1", "condition": "Ready", "status": "true"}, 1, 0, 900)
    ev = E.Evaluator(db)
    assert ev('count by (node) (up{service="agent"} == 1) < 1', 900) == []
    fixed = ev('max by (node) (kube_node_status_condition{condition="Ready"} == 1) unless on (node) '
               '(up{service="agent"} == 1)', 900)
    assert [dict(l)["node"] for l, _ in fixed] == ["n1"]


# ------------------------------------------------------------------ reference semantics
def test_prometheus_model_matches_promtool_reference_value():
    # promtool: series 0+1x20 every 30s, increase(x[5m]) @ 7m == 10 (observed, see conformance)
    samples = [(30.0 * i, float(i)) for i in range(21)]
    assert S.prom_increase(samples, 420.0, 300.0) == pytest.approx(10.0)


def test_histogram_quantile_bracket_and_saturation():
    rng = random.Random(3)
    obs = [rng.lognormvariate(-2, 0.8) for _ in range(5000)]
    layout = [0.01, 0.05, 0.1, 0.25, 0.5, 1]
    est = S.histogram_quantile(0.95, S.bucketize(obs, layout))
    lo, hi = S.bucket_bracket(0.95, obs, layout)
    assert lo <= est <= hi
    slow = [3.0] * 100
    assert S.histogram_quantile(0.95, S.bucketize(slow, layout)) == 1  # saturates at the top bound


def test_known_property_violations_stay_detected():
    res = {(r.name, r.engine): r for r in properties.window_additivity(200)}
    assert res[("window-additivity", "vm")].holds_in == 1.0
    assert res[("window-additivity", "prom")].holds_in < 0.5
    simp = properties.simpson(200)[0]
    assert simp.holds_in < 0.2


# ------------------------------------------------------------------ engines (optional)
@pytest.mark.skipif(not shutil.which("promtool"), reason="promtool not installed")
def test_prometheus_model_conforms_to_promtool():
    from verification.siren_verify import conformance as C
    rep = C.run(None, shutil.which("promtool"), n_per_class=3)
    for cls, row in rep["classes"].items():
        assert row["prom_model_vs_engine"]["max_abs"] < 1e-6, cls


@pytest.mark.skipif(not os.environ.get("SIREN_VERIFY_VM_URL"), reason="no VictoriaMetrics test instance")
def test_vm_model_conforms_to_victoriametrics():
    from verification.siren_verify import conformance as C
    rep = C.run(os.environ["SIREN_VERIFY_VM_URL"], None, n_per_class=3)
    for cls, row in rep["classes"].items():
        assert row["vm_model_vs_engine"]["max_abs"] < 1e-6, cls


def test_trimaran_ratio_uses_the_same_raw_inputs_as_penrose():
    rules = {rule["record"]: rule["expr"]
             for doc in yaml.safe_load_all((CLUSTER / "resources.yaml").read_text())
             if doc and doc["kind"] == "VMRule"
             for group in doc["spec"]["groups"] for rule in group["rules"] if "record" in rule}
    ratio = rules["instance:node_cpu:ratio"]
    assert ratio == rules["instance:node_cpu_utilisation:rate:sum"]
    assert "container_cpu_usage_seconds_total" in ratio
    assert "kube_node_status_allocatable" in ratio
