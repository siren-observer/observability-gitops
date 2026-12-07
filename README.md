# RE8CH Observability GitOps

<!-- gitops-status:start -->
[![Reconcile](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml?query=branch%3Amain)

A badge reports its latest workflow, not whole-domain health. Inspect the run's
declared scope, accepted digest, SSA result and separate runtime observation.
<!-- gitops-status:end -->

This repository is the desired-state authority for RE8CH metrics, logs, alerts
and metering. Siren product source remains product-owned.

Siren focuses on [correlation and notification evidence](docs/siren-product-boundary.md).
IncidentRelay and Secretary are Siren components. Reuse native component
CLI, MCP and API interfaces through the [data access contract](docs/native-data-access.md);
Siren needs no separate umbrella CLI.

## Authority

- `clusters/re8ch` is the production root.
- GitHub Actions and the bounded cloud SSA executor are the only delivery path.
- Secret values, tenant/resource mappings and raw telemetry do not belong in
  Git, public Issues, Discussions, Wiki, Pages or Actions artifacts.

## Delivery

Reviewed changes compile deterministic, signed release artifacts. `publish`
creates a new artifact; `reconcile` verifies and replays an already accepted
digest without rebuilding it. Blocked or suspended releases fail closed.

Runtime contracts cannot write RBAC, bind, escalate or impersonate. Adoption
requires each declared object to exist and uses its resource version as a
concurrency precondition. CRDs, RBAC, generated credentials, hooks and
platform-owned bootstrap resources stay outside replay ownership.

An SSA result proves delivery execution, not service health. A separate
read-only observation records `healthy`, `degraded` or `unknown` without
changing accepted state or triggering automatic rollback.

## Evidence and context

Public evidence follows the shared
[privacy contract](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md).
Only coarse signed claims and randomized commitments are public; private
witnesses stay in the
[Observability GitOps Observations Project](https://github.com/orgs/siren-observer/projects/1)
or an approved evidence system.

Current contracts:

- [Telemetry correlation](docs/telemetry-correlation-contract.md)
- [Collaboration runtime](operations/releases/COLLABORATION.md)
- [Cross-organization context](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [Dynamic tools](docs/RE8CH-TOOLS.md)
