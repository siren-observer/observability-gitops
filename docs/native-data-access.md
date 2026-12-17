# Siren native data access

Siren includes Grafana, the telemetry providers, IncidentRelay and Secretary.
Expose data already held by those components through native interfaces. A
product-wide CLI or a second data store is unnecessary. Preserve the earlier
query-client exploration as an experiment; it is not the product entry point.

| Component/data | Reused agent interface | Human/programmatic interface | Integration requirement |
| --- | --- | --- | --- |
| Grafana dashboards, datasources, correlations and alerts | [grafana/mcp-grafana](https://github.com/grafana/mcp-grafana) | Compatible upstream Grafana client and HTTP API | Exact read tool allowlist and organization-scoped identity; a read-only process flag does not establish tenancy |
| Prometheus-compatible metrics through Grafana | Grafana MCP Prometheus tools | Native query API | Discover the actual datasource and validate its query model and enforced scope |
| Direct VictoriaMetrics data and diagnostics | [VictoriaMetrics/mcp-victoriametrics](https://github.com/VictoriaMetrics/mcp-victoriametrics) | Native MetricsQL/Prometheus-compatible API | Use a bounded authorized endpoint; diagnostic/export tools may require a narrower allowlist |
| Current VictoriaLogs event/log data | [VictoriaMetrics/mcp-victorialogs](https://github.com/VictoriaMetrics/mcp-victorialogs) | vlogscli and native LogsQL query/tail API | Native VictoriaLogs protocol; do not assume a Loki datasource or durable cursor semantics from tail |
| Loki, when actually deployed | Grafana MCP Loki tools | LogCLI and native LogQL query/tail API | Qualify that customer's actual backend and authentication; do not deploy Loki solely for its client |
| IncidentRelay delivery and attributed actions | Reuse the installed upstream's documented API/tool support after discovery | Installed native API/UI | Discover the installed schema and separate read operations from notification/ACK mutations; no generic Grafana on-call tool is assumed compatible |
| Secretary interaction/notification evidence | Existing FastAPI reads exposed as explicit OpenAPI operations | Component Rust `secretary` client and Scalar reference | Custom source work in [service-backend#4425](https://github.com/re8ch/service-backend/issues/4425); rollout and live consumer checks are separate |

The current source declarations already contain a digest-pinned read-only
Grafana MCP deployment and network allowance. They do not establish current
MCP discovery, authentication, query results or customer access. The Victoria
upstream projects provide reusable MCP implementations; listing them here does
not install or publish them.

## Callable contract

For each enabled component publish its exact schema, compatible native
executable/version, identity requirements and authorized endpoint through the
customer's private service binding. Keep OpenAPI operation IDs stable. Serve
Scalar against the same OpenAPI document as the machine-callable tools; Scalar
is a reference/client UI, not an alternative API protocol. Do not fabricate an
OpenAPI contract for MCP JSON-RPC or claim an upstream has OpenAPI unless its
actual published artifact has been inspected.

Keep upstream tools in their original implementation language. A Rust component
client may consume an existing API where needed; there is no requirement to
rewrite upstream Go MCPs/CLIs in Rust. Secretary needs custom development because
its evidence contract is product-owned, not because every component needs a new
adapter. Use a read-only tool importer for the reviewed OpenAPI read operations
when available; a separate Secretary MCP server needs a demonstrated gap.

## First acceptance

Prove an authenticated datasource listing and one bounded real metrics result,
one real log/event result, and a Secretary evidence page with a resumable cursor.
Exercise the actual published entry, an invalid/forbidden identity, disconnect
behavior where streaming is used, and the documented error response. Record
component availability independently: a discoverable schema is not data access,
a successful query does not prove collection completeness, and notification
invocation does not prove delivery or ACK. Keep all query output and customer
bindings private. Track evolving results and deployment blockers in
[#230](https://github.com/siren-observer/observability-gitops/issues/230).
