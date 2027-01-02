"""Intent tests for the production rules, executed by the real rule engines.

Each scenario states what an operator *means* by a rule ("when the cilium
agent is gone from a Ready node, Re8chCiliumAgentMissing fires for that node"),
feeds synthetic series that realise exactly that situation, and asks
``vmalert-tool unittest`` (VictoriaMetrics) and ``promtool test rules``
(Prometheus) whether the rule, as committed, honours the intent.

A failing scenario is a *falsified claim about the rule*, reproducible with
the generated test file.  Each scenario may carry a candidate fix, which is
run the same way so the fix is verified, not just proposed.

Blind spot, by construction: these tests evaluate rules against a single
in-memory store, so they cannot see topology faults (recordings written to
one store and read from another).  Those are covered by ``lint`` and
``live``.
"""
from __future__ import annotations

import copy
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml

from .model import Model


@dataclass
class Scenario:
    name: str
    intent: str
    series: list[dict]
    eval_time: str
    alert: Optional[dict] = None   # {"group":..., "alertname":..., "exp": [labels...]}
    expr: Optional[dict] = None    # {"expr":..., "exp": [{"labels":..,"value":..}]}
    fix: Optional[dict] = None     # {"group":..., "rule": {...replacement rule...}}
    note: str = ""


def rule_groups(m: Model, sources: list[Path]) -> list[dict]:
    groups = []
    for path in sources:
        files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
        for f in files:
            for d in yaml.safe_load_all(f.read_text()):
                if isinstance(d, dict) and d.get("kind") in ("VMRule", "PrometheusRule"):
                    groups.extend(copy.deepcopy((d.get("spec") or {}).get("groups") or []))
    return groups


def scenarios() -> list[Scenario]:
    ready = lambda node: {"series": f'kube_node_status_condition{{condition="Ready",status="true",node="{node}"}}',
                          "values": "1x80"}
    cilium = lambda node, values: [
        {"series": 'kube_pod_info{exported_namespace="kube-system",created_by_kind="DaemonSet",'
                   f'created_by_name="cilium",exported_pod="cilium-{node}",node="{node}"}}', "values": "1x80"},
        {"series": 'kube_pod_status_ready{exported_namespace="kube-system",condition="true",'
                   f'exported_pod="cilium-{node}"}}', "values": values}]
    return [
        Scenario(
            "cilium-agent-gone-on-one-node",
            "An agent missing on Ready node n2 warns for n2 even while n1 is healthy.",
            [ready("n1"), ready("n2"), *cilium("n1", "1x80"), *cilium("n2", "1x10 0x70")],
            "30m",
            alert={"group": "re8ch.network.alerts", "alertname": "Re8chCiliumAgentMissing",
                   "exp": [{"node": "n2", "severity": "?"}]},
        ),
        Scenario(
            "cilium-agent-lost-with-its-node",
            "When n2 itself is NotReady, its lost agent does not alert; the node alert owns it.",
            [ready("n1"), {**ready("n2"), "values": "1x10 0x70"},
             *cilium("n1", "1x80"), *cilium("n2", "1x10 0x70")],
            "30m",
            alert={"group": "re8ch.network.alerts", "alertname": "Re8chCiliumAgentMissing", "exp": []},
        ),
        Scenario(
            "cilium-agent-lost-on-flapping-node",
            "A node that keeps dropping out owns its fault; its agent does not alert between drops.",
            [ready("n1"), {**ready("n2"), "values": "1x10 0x4 1x24 0x4 1x40"},
             *cilium("n1", "1x80"), *cilium("n2", "1x10 0x70")],
            "20m",
            alert={"group": "re8ch.network.alerts", "alertname": "Re8chCiliumAgentMissing", "exp": []},
        ),
        Scenario(
            "cilium-inventory-gap-is-not-an-outage",
            "When kube-state-metrics stops reporting, unknown agents are not reported as lost.",
            [{**ready("n1"), "values": "1x10 _x70"}, *cilium("n1", "1x10 _x70")],
            "28m",
            alert={"group": "re8ch.network.alerts", "alertname": "Re8chCiliumAgentMissing", "exp": []},
        ),
        Scenario(
            "cilium-one-of-three-is-tolerated",
            "One lost agent out of three Ready nodes is not a fleet outage.",
            [ready("n1"), ready("n2"), ready("n3"),
             *cilium("n1", "1x80"), *cilium("n2", "1x10 0x70"), *cilium("n3", "1x80")],
            "30m",
            alert={"group": "re8ch.network.alerts", "alertname": "Re8chCiliumFleetDegraded", "exp": []},
        ),
        Scenario(
            "ksm-namespace-collision",
            "Two Deployments named `api` in namespaces a and b keep separate desired-replica series.",
            [{"series": 'kube_deployment_spec_replicas{namespace="observability-system",'
                        'exported_namespace="a",deployment="api"}', "values": "2x40"},
             {"series": 'kube_deployment_spec_replicas{namespace="observability-system",'
                        'exported_namespace="b",deployment="api"}', "values": "3x40"}],
            "10m",
            expr={"expr": "re8ch:workload:desired_replicas",
                  "exp": [{"labels": '{__name__="re8ch:workload:desired_replicas",namespace="a",deployment="api"}', "value": 2},
                          {"labels": '{__name__="re8ch:workload:desired_replicas",namespace="b",deployment="api"}', "value": 3}]},
            note="Series are shaped exactly as the live store holds them (scraper overwrote `namespace`). "
                 "The fix is at the scrape (honorLabels: true), not in the rule.",
        ),
        Scenario(
            "latency-median-high",
            "If every request takes between 10 and 30 s, Re8chApplicationHighLatency (median > 5 s) fires.",
            [{"series": f're8ch_toolchain_http_request_duration_seconds_{name}{{cluster="c",namespace="n",service="s",'
                        f'component="a"{le}}}',
              "values": f"0+{inc}x120"} for name, le, inc in (
                  ("bucket", ',le="10"', 0), ("bucket", ',le="30"', 10), ("bucket", ',le="+Inf"', 10), ("count", "", 10))],
            "45m",
            alert={"group": "re8ch.stateless.alerts", "alertname": "Re8chApplicationHighLatency",
                   "exp": [{"cluster": "c", "namespace": "n", "service": "s", "component": "a", "severity": "?"}]},
        ),
        Scenario(
            "node-cpu-utilisation-sanity",
            "2 cores used of 4 allocatable gives instance:node_cpu_utilisation:rate:sum = 0.5.",
            [{"series": 'container_cpu_usage_seconds_total{node="n1",container="c",image="i",pod="p"}',
              "values": "0+60x40"},
             {"series": 'kube_node_status_allocatable{node="n1",resource="cpu",unit="core"}', "values": "4x40"}],
            "15m",
            expr={"expr": "instance:node_cpu_utilisation:rate:sum",
                  "exp": [{"labels": '{__name__="instance:node_cpu_utilisation:rate:sum",node="n1",instance="n1"}',
                           "value": 0.5}]},
        ),
        Scenario(
            "trimaran-cpu-ratio",
            "instance:node_cpu:ratio equals instance:node_cpu_utilisation:rate:sum.",
            [{"series": 'container_cpu_usage_seconds_total{node="n1",container="c",image="i",pod="p"}',
              "values": "0+60x40"},
             {"series": 'kube_node_status_allocatable{node="n1",resource="cpu",unit="core"}', "values": "4x40"}],
            "15m",
            expr={"expr": "instance:node_cpu:ratio",
                  "exp": [{"labels": '{__name__="instance:node_cpu:ratio",node="n1",instance="n1"}', "value": 0.5}]},
        ),
        Scenario(
            "node-cpu-busy-counts-host-processes",
            "7 cores used on an 8-core node, 3 of them in containers, gives siren:node:cpu_busy:ratio = 0.875.",
            [{"series": 'container_cpu_usage_seconds_total{job="observability-system/kubelet-cadvisor",node="n1",id="/"}',
              "values": "0+420x40"},
             {"series": 'container_cpu_usage_seconds_total{job="observability-system/kubelet-cadvisor",node="n1",id="/x",container="c",image="i",pod="p"}',
              "values": "0+180x40"},
             {"series": 'machine_cpu_cores{node="n1"}', "values": "8x40"}],
            "15m",
            expr={"expr": "siren:node:cpu_busy:ratio",
                  "exp": [{"labels": '{__name__="siren:node:cpu_busy:ratio",node="n1",instance="n1"}', "value": 0.875}]},
        ),
    ]


def _test_file(sc: Scenario, flavor: str) -> dict:
    t: dict = {"interval": "30s", "input_series": sc.series}
    if sc.alert:
        exp = [{"exp_labels": {k: v for k, v in lab.items() if v != "?"}} for lab in sc.alert["exp"]]
        case = {"eval_time": sc.eval_time, "alertname": sc.alert["alertname"], "exp_alerts": exp}
        if flavor == "vm":
            case["groupname"] = sc.alert["group"]
        t["alert_rule_test"] = [case]
    if sc.expr:
        key = "metricsql_expr_test" if flavor == "vm" else "promql_expr_test"
        t[key] = [{"expr": sc.expr["expr"], "eval_time": sc.eval_time, "exp_samples": sc.expr["exp"]}]
    return {"rule_files": ["rules.yaml"], "evaluation_interval": "30s", "tests": [t]}


def _with_severity(groups: list[dict], sc: Scenario) -> None:
    """Expected alerts must carry the rule's static labels; copy them in.

    Annotations are templated prose; intent tests are about *when* a rule
    fires and with which identity, so annotations are dropped.
    """
    for g in groups:
        for r in g.get("rules", []):
            r.pop("annotations", None)
    if not sc.alert:
        return
    for g in groups:
        for r in g.get("rules", []):
            if r.get("alert") == sc.alert["alertname"]:
                for lab in sc.alert["exp"]:
                    for k, v in (r.get("labels") or {}).items():
                        if lab.get(k, "?") == "?":
                            lab[k] = v
    for lab in sc.alert["exp"]:
        for k in [k for k, v in lab.items() if v == "?"]:
            lab.pop(k)


def _apply_fix(groups: list[dict], fix: dict) -> list[dict]:
    out = copy.deepcopy(groups)
    for g in out:
        if g["name"] == fix["group"]:
            for i, r in enumerate(g["rules"]):
                if r.get("alert") == fix["rule"].get("alert") or (
                        r.get("record") and r.get("record") == fix["rule"].get("record")):
                    keep = {k: v for k, v in r.items() if k in ("labels", "annotations")}
                    g["rules"][i] = {**fix["rule"], **keep}
    return out


def _run(tool: str, binary: str, groups: list[dict], sc: Scenario) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as d:
        Path(d, "rules.yaml").write_text(yaml.safe_dump({"groups": groups}, sort_keys=False))
        Path(d, "t.yaml").write_text(yaml.safe_dump(_test_file(sc, tool), sort_keys=False))
        cmd = [binary, "unittest", "--files", "t.yaml"] if tool == "vm" else [binary, "test", "rules", "t.yaml"]
        res = subprocess.run(cmd, cwd=d, capture_output=True, text=True, timeout=300)
    out = (res.stdout + res.stderr).strip()
    return res.returncode == 0, out[-1500:]


def run(m: Model, sources: list[Path], vmalert_tool: Optional[str], promtool: Optional[str]) -> list[dict]:
    base = rule_groups(m, sources)
    results = []
    for sc in scenarios():
        groups = copy.deepcopy(base)
        _with_severity(groups, sc)
        row: dict = {"scenario": sc.name, "intent": sc.intent, "note": sc.note}
        for tool, binary in (("vm", vmalert_tool), ("prom", promtool)):
            if not binary:
                continue
            ok, out = _run(tool, binary, groups, sc)
            row[f"{tool}_holds"] = ok
            row[f"{tool}_output"] = out if not ok else ""
            if sc.fix:
                ok_fix, out_fix = _run(tool, binary, _apply_fix(groups, sc.fix), sc)
                row[f"{tool}_fix_holds"] = ok_fix
                row[f"{tool}_fix_output"] = out_fix if not ok_fix else ""
                row["fix"] = sc.fix["rule"]["expr"]
        results.append(row)
    return results
