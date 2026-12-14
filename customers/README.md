# Customer evidence publication contract

Re8ch and Atlantic are Siren customers, not product prerequisites. The public
catalog records that relationship only. Customer registration does not establish
installation, delivery or native data access.

Three independent badges are rendered for each customer:

| Track | Evidence kind | Accepted outcomes | Positive claim |
| --- | --- | --- | --- |
| `installation` | `native-installation-receipt` | `installed`, `not-installed`, `failed`, `unknown` | Native ownership-qualified installation of the listed components |
| `reconcile` | `native-reconcile-receipt` | `applied`, `failed`, `blocked`, `unknown` | Last qualified native reconcile of the listed components |
| `live-read` | `authenticated-functional-read` | `readable`, `failed`, `denied`, `unknown` | Real authenticated functional reads of existing data from the listed components |

The existing legacy GitOps workflow badge is displayed separately. A successful
legacy SSA workflow does not become an independent native installation receipt,
and an installation receipt does not establish currently healthy reads. Each
positive message includes its exact component scope, never a whole-product claim.

## Producer boundary

The Re8ch reconcile track reads the latest main-branch run of this repository's
`.github/workflows/static-release.yml` through the Pages Actions-read identity.
It accepts a single native executor result for a reviewed component contract
at the Pages revision or a revision with matching Git objects for that contract,
its rendered release, executor, workflow, local actions and schemas. The original
source SHA and UTC day survive unrelated changes. It verifies the repository, run,
artifact digest, target, approved and observed bundle digests, complete applied
inventory and contract inventory digest. Only the matched component scope and
original UTC completion day are projected. Missing results, dry runs, retries,
legacy delivery, unrelated releases and failed runs leave this track unknown.
This receipt says nothing about installation, health or functional access.

For the installation and live-read tracks the renderer accepts only the latest
main-branch run of `.github/workflows/siren-customer-observe.yml` (display name
`siren-customer-observe`). Each opted-in customer gets its own artifact
`siren-customer-status-<customer>` that may contain only
`<customer>-installation.json` and `<customer>-live-read.json`; a reconcile claim
or another customer's file rejects the run. The Pages workflow cannot read any
cluster or write customer resources. It only reads this repository's artifacts
through its Actions-read identity and publishes strictly allowlisted coarse claims.

The only allowed claim fields are `schemaVersion` (1), `customer`, `track`,
`outcome`, `scope`, `observedDay`, `sourceRevision`, and `evidenceKind`. `scope`
is a nonempty unique list of `grafana`, `victoriametrics`, `victorialogs`, `loki`,
`alertmanager`, `incidentrelay`, or `secretary`. The source revision must match
the reviewed producer run's full Git SHA. No credentials, resource/tenant
mappings, URLs, query output, receipt IDs, precise times or raw native payloads
are accepted. Claims older than one UTC day become stale. A failed or incomplete
latest producer replaces older green evidence with unknown; it never revives the
previous successful report.

## Onboarding a customer (read-only pull)

This follows the Pillars Cloud customer-report model. Siren never installs a
writer or a resident agent in the customer cluster.

1. Register the customer in [`customers.json`](customers.json). Without an
   `observe` block every track shows `not onboarded`. With one, declare the
   cluster, a dedicated GitHub Environment, the OIDC audience and the HTTPS API
   server. Run `python3 operations/customers/render_readme.py` so the README
   tables follow the registry; validation fails on drift.
2. The customer's cluster admin applies a read-only grant once, for example
   [`access/re8ch/reader.yaml`](access/re8ch/reader.yaml): `get` on exact named
   objects (executor accepted state, the component custom resources) and on three
   named service-proxy query endpoints. No list, watch, secrets or writes.
3. The customer's API server accepts GitHub OIDC only for
   `siren-observer/observability-gitops`, `refs/heads/main`,
   `siren-customer-observe.yml`, that Environment and audience, on GitHub-hosted
   runners, and maps it to one dedicated user with no groups.
4. Store the API server CA as the Environment secret `KUBE_API_CA_PEM`.

Each run proves the grant is narrow with `kubectl auth can-i` (expected allows
and denials) before collecting. `collect.py` checks:

- installation: the native executor's accepted state is unblocked, applied equals
  accepted, its inventory digest equals the reviewed contract and lists the
  component, and the live object reports operational/available;
- live-read: VictoriaMetrics returns up targets, VictoriaLogs returns rows from
  the last hour, Alertmanager returns its receivers. Grafana is outside this
  scope because a functional read needs a user credential.

Raw objects and query output stay in memory; only the coarse claim is uploaded.
To opt out, delete the grant; the badges then turn unknown, then stale.

## Published surface

`customer-status/index.json` lists the scope, observation day and source revision
of the rendered claims. The six `<customer>-<track>.json` endpoints implement the
Shields endpoint schema. The root README, public product page and organization
profile use these same endpoints; they do not maintain independent badge state.
