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

For all other tracks the renderer accepts only the latest main-branch run of
`.github/workflows/siren-customer-observe.yml`. Its workflow display name is
`siren-customer-observe`; a trusted native producer will supply the artifact
`siren-customer-status`. The Pages workflow cannot read the cluster or write
customer resources. It only reads this repository's artifact through its
Actions-read identity and publishes strictly allowlisted coarse claims.

Each optional artifact file is named `<customer>-<track>.json`. The only allowed
fields are `schemaVersion` (1), `customer`, `track`, `outcome`, `scope`,
`observedDay`, `sourceRevision`, and `evidenceKind`. `scope` is a nonempty unique
list of `grafana`, `victoriametrics`, `victorialogs`, `loki`, `alertmanager`,
`incidentrelay`, or `secretary`. The source revision must match the reviewed
producer run's full Git SHA. No credentials, resource/tenant mappings, URLs,
query output, receipt IDs, precise times or raw native payloads are accepted.

The producer must validate actual native evidence in memory and retain detailed
witnesses in approved private custody before emitting a coarse claim. Use the
source observation's UTC day, never the time an old receipt was fetched or
republished. Missing tracks stay unknown. Claims older than one UTC day become
stale. A failed or incomplete latest producer replaces older green evidence
with unknown; it never revives the previous successful report.

Tracks without qualified native evidence remain explicitly unknown. No
customer native installer or new cluster writer is introduced by this contract.

## Published surface

`customer-status/index.json` lists the scope, observation day and source revision
of the rendered claims. The six `<customer>-<track>.json` endpoints implement the
Shields endpoint schema. The root README, public product page and organization
profile use these same endpoints; they do not maintain independent badge state.
