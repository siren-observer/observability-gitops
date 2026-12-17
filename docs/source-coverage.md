# Metric source coverage

Run one reconciliation in a private customer observation job using Python 3.10+
and an explicitly authorized context. Keep this job independent of the GitOps
publish, apply and rollback decisions.

```sh
python3 -m operations.coverage --context "$CUSTOMER_CONTEXT" --policy "$CUSTOMER_POLICY"
```

This adapter uses the reviewed Re8ch installation's service paths. It only
executes eight bounded reads. It never connects to candidate addresses, writes
cluster resources, tests credentials, or adopts a new source. Operators review
candidates and authorize any new scrape through the owning product.

When using the Re8ch platform, check the active organization and discover its
published operations first. Use the approved read operation with the fixed
requests in `operations/coverage/__main__.py`. Do not switch identities or
substitute a different context to work around denial. If a read is unavailable
record its input key, authorization result and audit reference privately.
An unavailable read yields `unknown`, never an empty successful inventory.

## Inventory decisions

The optional private JSON policy has three arrays. Each entry of `required`
identifies an expected named port using `namespace/service:port-name`. This also
checks for complete disappearance of the Service. The `retired` and
`unverified` arrays use `namespace/service` references for explicitly
decommissioned sources and candidates awaiting ownership review. A required
port cannot belong to an excluded service. Unexpected active scraping of an
excluded service is a finding. Keep policy bindings under customer control.

## Evidence inputs

The approved reader needs list access to Services and EndpointSlices in the
intended inventory, list access to managed VictoriaMetrics scrape declarations
in the observability namespace, and get access to the named vmagent and
vmselect service proxies. A context must be scoped to one installation and one
authorized metrics tenant. The target view comes from one vmagent replica.
Use an unsharded HA pair with equivalent discovery configuration. This check
does not certify arbitrary sharded or multi-cluster queries.

For brokered reads use `python3 -m operations.coverage --stdin` with one JSON
object on a private pipe. The Python interface is
`operations.coverage.evaluate(snapshot)`. Supply these fields from the same
observation window and omit denied, truncated, or incomplete responses.

| Field | Native response |
|---|---|
| `services` | Kubernetes List with Service metadata and port declarations |
| `slices` | EndpointSlice List with Service labels, ports and endpoint addresses |
| `scrapes` | Managed VMServiceScrape, VMPodScrape, VMStaticScrape and VMNodeScrape List with kind, metadata and spec |
| `targets` | vmagent `/api/v1/targets?state=active` response |
| `queries` | Map each key in `operations.coverage.QUERIES` to the query's VictoriaMetrics instant-vector response |
| `policy` | Optional private policy. A supplied file takes precedence. |

Keep raw inputs in memory. Never upload target URLs, native labels, returned
errors or customer mappings to Git, Actions logs, Pages, or public Issues.
The output contains aggregate counts and fixed role names for private review.

## Interpretation

- `inventory` counts advertised address/port pairs, with one `noEndpoints`
  entry for each advertised port without an address. Discovery considers
  named metrics, prometheus and exporter ports, scrape hints, exporter
  services and required ports. It includes endpoints regardless of readiness.
  Unadvertised services need an explicit policy or a provider integration.
- `contracts` compares each managed scrape pool with vmagent. An active pool
  can contain down targets. Missing pools include selectors matching nothing.
- `targets` compares vmagent with stored samples by job, instance, namespace,
  service and endpoint. A fresh failed scrape is `down`. Data older than five
  minutes is `stale`. Missing target or payload evidence is `missing`.
  When vmagent is unavailable the check can still show partial evidence from
  stored `up` series, but cannot certify active pool membership.
- `providers` shows evidence by known role, including missing contract pools
  and unmatched advertised endpoints. Each role needs a fresh matching native
  measurement family. Other targets need positive post-relabel sample counts.
  An observed metric can report a failing service. For example, a DNS failure
  is observable even though the customer's DNS is unhealthy.

These counts have different denominators. Never sum them into a release score.
Exit 0 means the evaluation completed, including `degraded` coverage. Exit 2
means `unknown` due to unavailable evidence or invalid input. Keep both
outcomes visible in the observation system. Neither outcome attests customer
installation, logs, traces, end-to-end connectivity or notification delivery.
