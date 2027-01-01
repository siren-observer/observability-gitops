# Siren · Correlation and notification

**English** · [简体中文](README.zh-CN.md)

<!-- gitops-status:start -->
[![Siren release](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml?query=branch%3Amain)
[![Customer observation](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml?query=branch%3Amain)
[![Contract validation](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml?query=branch%3Amain)

Workflow badges track execution. Customer evidence appears below.
[Re8ch replay reports](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml?query=branch%3Amain) list eligible and excluded releases. Inventory drift blocks replay for the affected release until reviewed publication.
[Penrose scheduling delivery](https://github.com/siren-observer/penrose/actions/workflows/scheduling.yml?query=branch%3Amain) requires private repository access.
<!-- gitops-status:end -->

Siren is an independent observability product, being built as a complete
platform on native Grafana, telemetry, IncidentRelay and Secretary components. Re8ch and Atlantic are customers. Product contracts and releases
remain customer-independent; this repository holds reviewed integration and
delivery declarations, while component implementation stays product-owned.

The [product boundary](docs/siren-product-boundary.md) covers the path from the
first alert to a verified end. Secretary is a Siren component; Grafana and
IncidentRelay are third-party upstreams. Reuse native component
CLI, MCP and API interfaces through the [data access contract](docs/native-data-access.md);
Siren needs no separate umbrella CLI.

## Customers

<!-- customers:start -->
| Customer | Native installation | Native reconcile | Live data read |
| --- | --- | --- | --- |
| **Re8ch** | [![Re8ch installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Re8ch reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Re8ch live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) |
| **Atlantic** | [![Atlantic installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Atlantic reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Atlantic live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) |
<!-- customers:end -->

Badges report only their named component scope. A registered customer without
an opted-in producer shows `not onboarded`; unknown and stale states remain
explicit until qualified native evidence exists. Legacy delivery, native
installation and current functional data reads are separate claims. Rows are
generated from [`customers/customers.json`](customers/customers.json); see the
[customer evidence contract](customers/README.md) to onboard another customer.

## Authority

- `clusters/re8ch` is the current legacy customer integration root, not the product identity.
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

## Collaboration

```text
Project → parent Issue → Issue → branch/worktree → signed commits → PR
        → checks → runtime evidence → Project status
```

Use [the Project context template](.github/PROJECT_CONTEXT_TEMPLATE.md). Standard views are `List`, `Status`, and `Timeline`. Runtime observations belong in Issues, Discussions, the Wiki or observability systems; start at [Runtime context](docs/RUNTIME-CONTEXT.md).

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
- [Long-term product build and external integration acceptance criteria](docs/hybrid-acceptance.zh.md) (Simplified Chinese)

## License

[Apache-2.0](LICENSE). Third-party files and brand assets are listed in [NOTICE](NOTICE).
To run the data service on your own metrics, see [self-hosted](operations/self-hosted/README.md).
