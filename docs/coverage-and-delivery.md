# Delivery and customer observations

Use four independent signals for each reviewed release.

| Signal | Evidence | Failure handling |
| --- | --- | --- |
| GitOps delivery | Signed bundle, target authorization, SSA result and inventory | Reject an invalid bundle, conflict or incomplete write. |
| Release workload readiness | Separate runtime observation artifact, including Victoria operator resource status | Report degraded or unknown. Keep the execution receipt immutable. |
| Coverage | VMAlert rules in siren.customer.coverage plus native target checks | Report absent targets, failed scrapes and missing application signals separately. |
| Customer health | Node readiness, database and network signals | Route by impact. Never use the number of customer alerts to decide deployment success. |

The customer VMRule evaluates service inventory independently of scrape success.
An exporter or metrics service without a matching namespace and service label
is a review candidate. Pod scrapes, retired endpoints or another monitoring
owner can explain the difference. Discovery grants no network or tenant access.
Verify a candidate's owner, supported endpoint and scope before reviewing a scrape.
Missing inventory is itself a coverage gap. An up value of zero is a failed
scrape. Missing up samples require a separate absence check.

The general node warning and rolling readiness warning cover intermittent
failures. Control plane and core storage nodes retain critical escalation.
A collector outage cannot prove the health or failure of the observed service.
