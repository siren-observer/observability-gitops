# Service output alerts

The cluster is treated as one machine made of nodes that may fail at any time.
A failed node is a degraded state. An error is lost service output that the
cluster did not absorb.

| Situation | Alert | Severity |
|---|---|---|
| A node is NotReady, flapping, or Ready but unreachable | `Re8chNodeInventoryNotReady` | info |
| A control-plane or storage node is NotReady | `SirenCoreNodeNotReady` | warning |
| A failed node took the last replica of some services | `SirenNodeTookServicesDown`, one per node | warning |
| A service lost all output while its nodes are healthy | `SirenServiceDown` | critical |
| More than 10 services lost output that way at once | `SirenServicesDownTogether`, replaces the above | critical |
| Less than 90% of the services in use serve, for any reason | `SirenClusterOutputLow` | critical |
| An agent runs on half or less of the healthy nodes | `SirenAgentFleetDegraded` | warning |
| A service serves with fewer replicas than wanted | `SirenServiceRedundancyReduced` | info |
| Workloads want replicas but had none for a week | `SirenServicesIdle`, one in total | info |

## Definitions

- **Unhealthy node**: Ready for less than 80% of the last 15 minutes, or its
  kubelet scrape failed for more than half of them. The second test applies
  only while more than half of the Ready nodes are still reachable. Otherwise
  the collector is at fault, not the nodes.
- **Serving replica**: a Ready Pod on a healthy node.
- **In use**: the workload wants replicas and had a ready one 1 hour, 6 hours,
  1, 3 or 7 days ago.

## Find the affected services

Run these against the analytics store:

    siren:service:serving_replicas == 0
    siren:node:healthy == 0
    siren:cluster:service_output:ratio

`siren:service:serving_replicas == 0` also lists idle workloads.

## Limits

- A Ready replica stands for output. Failed requests are covered by the 5xx
  and error-budget rules.
- A service that never became ready counts as idle, not as lost.
- Past readiness is sampled at five points. A service that is ready only for
  short moments can miss all of them and count as idle.
- A lost service with one Pod on an unhealthy node is blamed on that node, even
  when it also has a broken Pod elsewhere.
- Disk rules ignore node health, because a full disk is often why a node fails.

## Change a rule

`resources.yaml` holds the expanded expressions because vmalert cannot read its
own recordings back. Edit `service_health.py`, then run:

    python -m verification.service_health --write
    python operations/releases/compile_domain.py

`forbid_alerts` in `catalog/failure_modes.yaml` keeps noise from coming back.
