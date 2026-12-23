# Siren product boundary

Siren is being built as a complete observability platform: metrics, logs, traces,
dashboards, alerting, on-call, external probes and incident judgement, from the
first alert to a verified end. This is the product direction. It does not state
that any capability is qualified for customers; see
[qualification](#qualification-before-independence-claims).

Siren is responsible for the whole experience: installation, upgrade, navigation
between signals, authorization and support. Components keep their own authority.
Reuse the existing providers and their native APIs before introducing a product
runtime or CLI. This repository owns reviewed observability delivery
declarations; product implementation stays in its owning source repository.

Secretary is a Siren component. Grafana, IncidentRelay, VictoriaMetrics,
VictoriaLogs, VictoriaTraces and OpenTelemetry are third-party upstreams that
Siren integrates. [IncidentRelay](https://github.com/roxy-wi/IncidentRelay) is
maintained by roxy-wi. Review the licence of each pinned version, and the
upstream trademark policies, before delivering it to an external customer.

## Capability ownership

| Capability | Existing authority | Siren responsibility |
| --- | --- | --- |
| Dashboards, exploration and signal navigation | Grafana and provisioned datasources | Supply reviewed correlation links and preserve the viewer's authorization boundary |
| Log/event search and live tail | The deployed log provider's native API/client | Reference source evidence and time bounds without copying the event store |
| Metrics and trace queries | The deployed metrics/trace providers | Relate evidence using existing identifiers; preserve the low-cardinality metric contract |
| Alert evaluation | VMAlert and application-owned rules | Reference the rule, release and evidence that explain a decision |
| Deduplication, grouping, inhibition, silences and receiver routing | Alertmanager | Reuse native behavior and make its decisions inspectable |
| On-call scheduling, escalation and attributed actions | IncidentRelay, where enabled and qualified | Preserve native incident and action receipts |
| External probes | The selected probe provider, where enabled and qualified | Report results by location; show a lost probe as unknown, not as a target failure |
| Incident judgement, including whether an incident is over | Siren | State the evidence and its limits for each affected location; missing data stays unknown |
| Interaction evidence and declared/observed route comparison | Secretary, where enabled and qualified | Reuse authoritative observations; expose unavailable evidence as unknown |

The current production declarations provision VictoriaLogs for events/logs,
including native OpenTelemetry Kubernetes event collection and a Grafana Event
Stream dashboard. Loki/LogCLI applies to customers actually using Loki; it is
not a substitute protocol for VictoriaLogs. Log tailing is an observation stream,
not an authoritative ledger of notifications, ACKs or replayable business events.
VictoriaLogs provides `vlogscli` with LogsQL query and live-tail support.
Select and qualify the client against the installed provider/version and
authenticated tenant endpoint before calling it a working customer entry.

Grafana's trace datasource already declares trace-to-log and trace-to-metric
navigation. Such links aid investigation; they do not establish causality or
root cause. Alertmanager groups likewise do not establish a causal incident.

## Correlation and notification claims

An association must retain its source references, authorized scope, bounded time
window and basis: a shared source identifier, a declared relationship, or an
explicitly identified inference. Timing alone cannot establish causality.
Existing private operation/event/trace identifiers may link evidence; they must
not become metric labels. Follow the [telemetry correlation contract](telemetry-correlation-contract.md)
and the shared privacy contract for all exported observations.

Notification evidence remains separated by the authority that can prove it:
receiver invocation, provider acceptance, endpoint delivery, human attention,
attributed responsibility acknowledgement, and verified recovery. None of these
facts alone establishes the others. They are not a mandatory linear sequence;
unsupported observations remain unknown. Preserve native receipt/action
references and their provenance rather than inventing success from an HTTP 200,
a log line, or a Grafana health check. Secretary's side-channel intake observes
receiver invocation; it does not replace IncidentRelay delivery or ACK authority.

## CLI decision

Siren does not need a separate umbrella CLI. Component-level native clients
and upstream MCP/API tools remain valid product entry points. Grafana resource administration, provider log
queries/tail, and native Alertmanager operations should use compatible upstream
clients/APIs. Do not create a generic Siren metrics/log-query wrapper merely to
provide a branded executable.

Additional component tooling requires an Issue demonstrating a repeated,
authorized operation that existing native interfaces cannot express. Candidate gaps
include explaining a cross-source association or inspecting the evidence for a
notification outcome. These are product requirements to qualify, not published
commands or implemented APIs. Any component CLI should be a thin client of the
reviewed product contract, without another collector, scheduler, notification
ledger or cluster writer.

## Qualification before independence claims

Record exact provider versions, native client compatibility, customer identity
and scopes in private evidence. Verify authorized queries and forbidden-scope
reads, stream disconnect/reconnect behavior, actual correlation navigation,
notification receipts, duplicate/retry behavior and attributed ACK/recovery.
Record source checks, artifact provenance, bounded delivery and real consumer
acceptance separately. Configuration presence and a successful grant are not
runtime evidence. Implementation gaps and changing acceptance results belong in
[#230](https://github.com/siren-observer/observability-gitops/issues/230) and its
scoped child Issues.

Upstream interfaces:
[Grafana CLI lifecycle](https://grafana.com/docs/grafana/latest/ai-tools/grafana-cli/grafanactl/),
[LogCLI](https://grafana.com/docs/loki/latest/query/logcli/),
[VictoriaLogs querying](https://docs.victoriametrics.com/victorialogs/querying/),
[vlogscli](https://docs.victoriametrics.com/victorialogs/querying/vlogscli/),
[Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/).
Choose a supported Grafana CLI for the installed version; its documentation
currently deprecates `grafanactl` in favor of `gcx`. A tool's existence does not
prove compatibility with this cluster's authenticated endpoint.
