# Without the Siren tools

Use this when the assistant has a tool that runs PromQL against the Re8ch stores, such as `grafana_query_prometheus` in the Re8ch Tenant connector. Say in the answer that this was the reduced path. There is no evidence grading here: do not correlate raw series yourself.

Run these as instant queries, one at a time, with the evaluation time two minutes in the past: newer alert samples may not be written yet, and a missing sample looks like a resolved alert. Do not add others beyond the drill-down.

## 1. Alerts (datasource `re8ch-analytics`)

```promql
label_replace(count_over_time((count by (alertname, severity) (ALERTS{alertstate="firing"}))[7d:1h]) and on (alertname, severity) count by (alertname, severity) (ALERTS{alertstate="firing"}), "q", "hours_7d", "", "")
or label_replace(max by (alertname, severity) (time() - ALERTS_FOR_STATE) / 3600 and on (alertname, severity) count by (alertname, severity) (ALERTS{alertstate="firing"}), "q", "timer_hours", "", "")
or label_replace(count by (alertname, severity) (ALERTS{alertstate="firing"}), "q", "instances", "", "")
or label_replace(count_over_time((count(ALERTS))[7d:1h]), "q", "observed_hours", "", "")
```

Classify each alert, in this order:

1. The name contains `Watchdog`: it should fire. If it is absent, no alert can be trusted.
2. `hours_7d / observed_hours` is 0.8 or more, or `timer_hours` is 24 or more: **chronic**.
3. `hours_7d` is at most `timer_hours + 2`: **new**.
4. Otherwise: **recurring**.

When `timer_hours` is far below `hours_7d` and several alerts share the same `timer_hours`, the rule engine restarted. It is not a shared incident.

## 2. State (datasource `ds-prometheus`)

```promql
label_replace(max by (node) (kube_node_status_condition{condition="Ready",status="true"}) < 1, "q", "node_not_ready", "", "")
or label_replace(max by (entity) (siren_entity_pressure) > 1, "q", "pressure", "", "")
or label_replace(topk(5, sum by (exported_namespace, exported_pod) (increase(kube_pod_container_status_restarts_total[1h])) > 0), "q", "restarts_1h", "", "")
or label_replace(count by (job) (up == 0), "q", "targets_down", "", "")
```

The workload is in `exported_namespace` and `exported_pod`. The plain `namespace` and `pod` labels name the exporter.

Then look for workloads that keep adding pods. The value is the number of pods beyond the desired count; run it again with `offset 1h` on both metrics to see growth.

```promql
topk(10, count by (exported_namespace, created_by_name) (kube_pod_info{created_by_kind="ReplicaSet"}) - on (exported_namespace, created_by_name) label_replace(max by (exported_namespace, replicaset) (kube_replicaset_spec_replicas), "created_by_name", "$1", "replicaset", "(.+)") >= 10)
```

## 3. Releases in the last 7 hours (datasource `ds-prometheus`)

```promql
max by (exported_namespace, owner_name, replicaset) (kube_replicaset_created * on (exported_namespace, replicaset) group_left(owner_name) kube_replicaset_owner{owner_kind="Deployment"}) > time() - 25200
```

The value is the release time in Unix seconds. Before you mention a release close to an alert, count how much of the window has a release in the previous 30 minutes. If it is above 20%, say that the closeness is weak evidence.

## Drill-down for one alert (datasource `re8ch-analytics`)

```promql
ALERTS{alertstate="firing",alertname="NAME"}
```
