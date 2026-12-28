"""Service-output alerting: one source for the long expressions in resources.yaml.

The alert question is "does the service still produce output?", not "is every
node and replica healthy?". Three layers:

1. node     - unhealthy when NotReady or flapping, or Ready but unreachable.
              Nodes are expected to fail, so this is information, not an error.
2. service  - replicas that are Ready *and* on a healthy node serve output.
3. alert    - output lost to a failed node is degraded (warning, one per node).
              Output lost on healthy nodes, or too much output lost for any
              reason, is an error (critical).

vmalert evaluates against the raw store and writes recordings to the analytics
store, so a rule cannot read another rule's recording. Every expression below
is therefore expanded in full. Edit here, then run:

    python -m verification.service_health --write
    python operations/releases/compile_domain.py
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "clusters/re8ch/resources.yaml"

KEY = "exported_namespace, kind, workload"
ON = f"on ({KEY})"
POD = "exported_namespace, exported_pod"

# More than this many services lost at once, without a faulty node to blame,
# is one cluster event and not a stack of separate service faults.
STORM = 10

# The cluster as one machine: below this share of serving services the machine
# itself is failing, whatever the cause. Over the 24 hours before this rule was
# written, with 3 to 5 of 10 nodes unhealthy, the lowest value was 0.919.
MIN_OUTPUT = 0.9

READY_NOW = 'max by (node) (kube_node_status_condition{condition="Ready",status="true"}) == 1'
REACH = 'max by (node) (avg_over_time(up{job="observability-system/kubelet",node!=""}[15m]))'
# Unreachable only counts while the collector still reaches most Ready nodes;
# otherwise the collector is the broken part, not the nodes.
BAD_NODE = f"""(
  max by (node) (avg_over_time(kube_node_status_condition{{condition="Ready",status="true"}}[15m])) < 0.8
  or (
    {REACH} < 0.5
    and on () (
      count({REACH} >= 0.5 and on (node) ({READY_NOW}))
      > 0.5 * count({READY_NOW})
    )
  )
)"""


def _workload(expr: str, label: str, kind: str) -> str:
    return (f'label_replace(label_replace({expr}, "workload", "$1", "{label}", "(.+)"), '
            f'"kind", "{kind}", "", "")')


_KINDS = [
    ("Deployment", "deployment", "kube_deployment_spec_replicas", "kube_deployment_status_replicas_ready"),
    ("StatefulSet", "statefulset", "kube_statefulset_replicas", "kube_statefulset_status_replicas_ready"),
    ("DaemonSet", "daemonset", "kube_daemonset_status_desired_number_scheduled", "kube_daemonset_status_number_ready"),
]


def _union(exprs) -> str:
    return "(max by (%s) (\n  %s\n) > 0)" % (KEY, "\n  or ".join(exprs))


DESIRED = _union(_workload(want, label, kind) for kind, label, want, _ in _KINDS)
# Point lookups instead of a 7-day range: the same question for a fraction of the cost.
# Filter each point on its own: `or` keeps the first match even when it is 0, so an
# unfiltered zero from an hour ago would hide a replica that was ready yesterday.
RECENT = _union(_workload(f"{ready} offset {o} > 0", label, kind)
                for o in ("1h", "6h", "1d", "3d", "7d") for kind, label, _, ready in _KINDS)

PODS = f"""max by ({KEY}, exported_pod, node) (
  label_replace(label_replace(kube_pod_info{{node!="",created_by_kind="ReplicaSet"}}, "workload", "$1", "created_by_name", "(.+)-[^-]+"), "kind", "Deployment", "", "")
  or label_replace(label_replace(kube_pod_info{{node!="",created_by_kind=~"StatefulSet|DaemonSet"}}, "workload", "$1", "created_by_name", "(.+)"), "kind", "$1", "created_by_kind", "(.+)")
)"""
READY_PODS = f'max by ({POD}) (kube_pod_status_ready{{condition="true"}} == 1)'
LIVE_PODS = f'max by ({POD}) (kube_pod_status_phase{{phase=~"Pending|Running|Unknown"}} == 1)'
SERVING = f"""count by ({KEY}) (
  ({PODS} and on ({POD}) {READY_PODS})
  unless on (node) {BAD_NODE}
)"""
ON_BAD_NODE = f"({PODS} and on ({POD}) {LIVE_PODS} and on (node) {BAD_NODE})"
IDLE_OR_LOST = f"({DESIRED} unless {ON} {SERVING})"
LOST = f"({IDLE_OR_LOST} and {ON} {RECENT})"
LOST_BY_ITSELF = f"({LOST} unless {ON} {ON_BAD_NODE})"
LOST_BY_NODE = f"count by (node) (max by (node, {KEY}) {ON_BAD_NODE} and {ON} {LOST})"
IDLE = f"({IDLE_OR_LOST} unless {ON} {RECENT})"
IN_USE = f"({DESIRED} and {ON} {RECENT})"
OUTPUT_RATIO = f"count({IN_USE} and {ON} {SERVING}) / count({IN_USE})"
FLEET = f'count by ({KEY}) ({PODS} and on ({POD}) {LIVE_PODS} unless on (node) {BAD_NODE})'


def _named(expr: str) -> str:
    """Expose the failing object as namespace/service, which routing groups by."""
    return (f'max by (namespace, kind, service) (label_replace(label_replace({expr}, '
            f'"namespace", "$1", "exported_namespace", "(.+)"), "service", "$1", "workload", "(.+)"))')


RUNBOOK = "https://github.com/siren-observer/observability-gitops/blob/main/verification/SERVICE-HEALTH.md"


def _alert(name, expr, hold, severity, summary, description, domain="service-output"):
    return {"alert": name, "expr": expr, "for": hold,
            "labels": {"alert_layer": "prometheus", "owner": "platform-infra", "policy_id": "platform-default",
                       "severity": severity, "signal_domain": domain},
            "annotations": {"summary": summary, "description": description, "runbook_url": RUNBOOK}}


def unavailable(namespace, deployment):
    selected = _workload(f'kube_deployment_spec_replicas{{exported_namespace=~"{namespace}",deployment=~"{deployment}"}} > 0', "deployment", "Deployment")
    return _named(f"({selected} unless {ON} {SERVING})")


DISK = 'node_filesystem_avail_bytes{job="re8ch-node-storage-exporter",fstype=~"ext4|xfs|btrfs"}'
FORECAST = (f"predict_linear({DISK}[6h], 7200) < 0 and predict_linear({DISK}[1h], 7200) < 0 "
            f"and {DISK} / {DISK.replace('avail','size')} < 0.1 unless on(node) {BAD_NODE}")


def group() -> dict:
    return {"name": "siren.service.health", "interval": "1m", "rules": [
        {"record": "siren:node:healthy",
         "expr": f'(max by (node) (kube_node_status_condition{{condition="Ready",status="true"}}) * 0 + 1)\n'
                 f"unless on (node) {BAD_NODE}\n"
                 f'or max by (node) (kube_node_status_condition{{condition="Ready",status="true"}}) * 0'},
        {"record": "siren:service:serving_replicas", "expr": _named(f"({SERVING} or {DESIRED} * 0)")},
        {"record": "siren:service:desired_replicas", "expr": _named(DESIRED)},
        {"record": "siren:cluster:service_output:ratio", "expr": OUTPUT_RATIO},
        _alert("SirenP0ServiceDown", unavailable("payments|auth", "commerce-api|auth-postgrest"), "5m", "critical",
               "P0 · {{ $labels.namespace }}/{{ $labels.service }} has no serving replica",
               "Check failed rollout and healthy endpoints. Restore the last working revision."),
        _alert("SirenP1ServiceDown", unavailable("llm-gateway|supabase-billing", "litellm|billing-invocation-rest"), "10m", "warning",
               "P1 · {{ $labels.namespace }}/{{ $labels.service }} unavailable",
               "Inspect dependencies and restore service after automatic rescheduling failed."),
        _alert("SirenDeliveryUnavailable", unavailable("incidentrelay|re8ch-secretary", "incidentrelay-.*|secretary-api|secretary-cluster-watcher"), "10m", "warning",
               "P1 · {{ $labels.service }} cannot process incidents",
               "Check scheduling and webhook delivery before replaying events.", "delivery"),
        _alert("SirenDnsQuorumLost", "count(max by(node) (max_over_time(re8ch_dns_peer_query_success[3m])) == 0) >= 2 and on() max(max_over_time(re8ch_dns_peer_query_success[3m])) == 0", "3m", "critical",
               "P0 · multiple observers cannot resolve through any DNS peer",
               "Check DNS endpoints and the shared network path.", "network"),
        _alert("SirenDiskForecast", FORECAST, "20m", "info",
               "P2 · {{ $labels.node }} may exhaust {{ $labels.mountpoint }} within two hours",
               "Check growth and retention. Do not automatically delete data.", "storage"),
        _alert("SirenClusterOutputLow", f"{OUTPUT_RATIO} < {MIN_OUTPUT}", "10m", "critical",
               "Only {{ $value | humanizePercentage }} of the services in use still serve",
               "The cluster no longer absorbs its faults. SirenNodeTookServicesDown and SirenServicesDownTogether "
               "show the cause; siren:service:serving_replicas == 0 lists the services."),
        _alert("SirenServiceDown",
               f"{_named(LOST_BY_ITSELF)}\nunless on () (count({LOST_BY_ITSELF}) > {STORM})",
               "10m", "critical",
               "{{ $labels.namespace }}/{{ $labels.service }} has no serving replica",
               "{{ $labels.kind }} {{ $labels.namespace }}/{{ $labels.service }} wants {{ $value }} replicas and none "
               "serves. Its nodes are healthy, so look at the workload: crash, image, scheduling or quota."),
        _alert("SirenNodeTookServicesDown", LOST_BY_NODE, "10m", "warning",
               "Node {{ $labels.node }} took {{ $value }} services down with it",
               "{{ $value }} services have no serving replica left and are bound to {{ $labels.node }}, which is "
               "NotReady, flapping or unreachable. siren:service:serving_replicas == 0 lists them."),
        _alert("SirenServicesDownTogether", f"count({LOST_BY_ITSELF}) > {STORM}", "5m", "critical",
               "{{ $value }} services lost all output at the same time",
               "The services failed together while their nodes look healthy. Look for a shared cause first: control "
               "plane, storage, network or an eviction. siren:service:serving_replicas == 0 lists them."),
        _alert("SirenAgentFleetDegraded",
               _named(f'(({SERVING} or {DESIRED} * 0) / {ON} {FLEET} <= 0.5 and {ON} '
                      f'{DESIRED.replace(" > 0)", " > 1)")}) and {ON} '
                      f'label_replace(label_replace(kube_daemonset_created{{daemonset!="cilium"}}, "workload", "$1", '
                      f'"daemonset", "(.+)"), "kind", "DaemonSet", "", "")').replace("max by", "min by", 1),
               "10m", "warning",
               "{{ $labels.namespace }}/{{ $labels.service }} is missing on most healthy nodes",
               "Only {{ $value | humanizePercentage }} of the {{ $labels.service }} agents on healthy nodes serve."),
        _alert("SirenServiceRedundancyReduced",
               _named(f'({SERVING} < {ON} {DESIRED}) unless {ON} label_replace(label_replace('
                      f'kube_daemonset_created, "workload", "$1", "daemonset", "(.+)"), "kind", "DaemonSet", "", "")'),
               "30m", "info",
               "{{ $labels.namespace }}/{{ $labels.service }} still serves, with fewer replicas than wanted",
               "{{ $value }} replicas serve. Output continues; the next fault may stop it."),
        _alert("SirenServicesIdle", f"count({IDLE}) > 0", "1h", "info",
               "{{ $value }} workloads want replicas but had none for a week",
               "They are likely abandoned. Repair them or scale them to zero so that real losses stand out."),
    ]}


def expressions() -> dict[str, str]:
    """Rules outside the group that reuse the node test, keyed by alert name."""
    pods_on_bad = (f'max by (namespace, pod) (label_replace(label_replace({ON_BAD_NODE}, "namespace", "$1", '
                   f'"exported_namespace", "(.+)"), "pod", "$1", "exported_pod", "(.+)"))')
    return {
        "Re8chNodeInventoryNotReady": BAD_NODE,
        "SirenFabricAgentUnobserved":
            'max by (cluster, node) (kube_pod_info{exported_namespace="kube-system",created_by_name="advanced-fabric-agent"})\n'
            f"unless on (cluster, node) advanced_fabric_tracking_ready\nunless on (node) {BAD_NODE}",
        "Re8chReadyNodeStorageTelemetryMissing":
            '(kube_node_status_condition{condition="Ready",status="true"} == 1)\n'
            'unless on (node) node_memory_SwapTotal_bytes{job="re8ch-node-storage-exporter"}\n'
            f"unless on (node) {BAD_NODE}",
        "Re8chScrapeTargetDown":
            f'up == 0\nunless on (node) {BAD_NODE}\nunless on (namespace, pod) {pods_on_bad}',
    }


def _block(text: str, pad: int) -> str:
    return "|-\n" + "\n".join((" " * pad + line).rstrip() for line in text.splitlines())


def render_group() -> str:
    g = group()
    out = [f"  - interval: {g['interval']}", f"    name: {g['name']}", "    rules:"]
    for r in g["rules"]:
        if "record" in r:
            out += [f"    - record: {r['record']}", "      expr: " + _block(r["expr"], 8)]
            continue
        out += [f"    - alert: {r['alert']}", "      annotations:"]
        out += [f"        {k}: '{v}'" for k, v in r["annotations"].items()]
        out += ["      expr: " + _block(r["expr"], 8), f"      for: {r['for']}", "      labels:"]
        out += [f"        {k}: {v}" for k, v in r["labels"].items()]
    return "\n".join(out) + "\n"


BEGIN = "  # BEGIN generated by verification/service_health.py\n"
END = "  # END generated by verification/service_health.py\n"


def apply(text: str) -> str:
    head, rest = text.split(BEGIN)
    text = head + BEGIN + render_group() + END + rest.split(END)[1]
    for name, expr in expressions().items():
        pat = re.compile(rf"(    - alert: {name}\n(?:(?!    - alert: ).*\n)*?      expr: )(?:.*\n)(?:        .*\n)*")
        text, n = pat.subn(lambda m: m.group(1) + _block(expr, 8) + "\n", text)
        if n != 1:
            raise SystemExit(f"{name}: expected one rule, found {n}")
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="rewrite the rules instead of checking them")
    a = ap.parse_args()
    text = SOURCE.read_text()
    new = apply(text)
    if a.write:
        SOURCE.write_text(new)
    elif new != text:
        print("resources.yaml differs from verification/service_health.py; run with --write")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
