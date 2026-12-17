# Retained Job evidence

The existing event collector also watches Jobs and Job-owned Pods in the reviewed
identity and platform test namespaces. Namespace Roles grant only get/list/watch
on Jobs and Pods; the existing Event path and VLAgent node file-tail path remain
separate. Deployment admission and release execution never wait on telemetry.

The evidence pipeline flattens objects and immediately keeps only identity,
controller owner, creation time and bounded container status fields. It removes
specifications, annotations, messages, environment values and image paths before
export. Transform errors propagate, preventing unprojected records from being
exported. Container indices above 31 are omitted. Initial state is included when
the collector restarts; watch updates preserve subsecond terminal and deletion
states without a new controller or workload replay.

Records use the existing native VictoriaLogs destination and its 14-day retention
and disk cap. The GitHub observer consumes only namespace/Job/container-bound
projections using its separate read identity, checks every container stream, and
retains a private Project snapshot. The service-backend diagnostic sweeper handles
Project expiry independently of Kubernetes object garbage collection.
