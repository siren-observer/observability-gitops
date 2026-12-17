# Telemetry correlation contract

Toolchain HTTP metrics use fixed, low-cardinality labels only: component,
environment, phase, method, status class, outcome and error category. Build
identity uses component, release, repository and environment. Trace, operation,
event, tenant and resource identifiers are forbidden metric labels.

Structured private logs may retain correlation identifiers for an authorized
viewer. Links into an error or trace backend rely on that viewer's authenticated
session; a public dashboard or metric never embeds a backend credential.

Public exports follow the shared
[evidence privacy contract](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md):

- suppress cohorts smaller than five;
- publish range and day-level buckets, not exact values or times;
- rotate opaque subject handles;
- publish a randomized commitment and signed verifier claim;
- keep raw series, logs, traces, topology and commitment nonces private.

Datasource and collector discovery remain namespace- and service-scoped.
Successful configuration checks do not prove a caller received a result;
acceptance requires a real authorized functional probe recorded as private
evidence plus a sanitized public claim.
