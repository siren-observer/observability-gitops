# Siren Observer plugin

Lets an AI assistant take the first pass of an on-call shift on the Re8ch cluster. It answers three questions: what is new, what changed around it, and which associations survive testing. It reads only, and it never reports an association as a cause.

## Use it

Ask "anything new that needs me?", "why did this alert fire?", "what changed before 14:00?" or "does API latency move with anything?". The assistant signs in with your Re8ch account the first time.

| Tool | Answers |
|---|---|
| `siren_triage` | Alerts split into new, recurring and chronic; nodes, pressure, scrape gaps, recent releases |
| `siren_alert` | One alert: affected instances, firing pattern, releases before it and their base rate |
| `siren_timeline` | Alerts, releases and node readiness on one time axis |
| `siren_evidence` | One cluster signal tested against the others, graded L0 to L2 with the reason it stops there |

## Install

Claude Code:

```
/plugin marketplace add siren-observer/observability-gitops
/plugin install siren-observer@siren-observer
```

On claude.ai or in Cowork, open Customize > Plugins > Add and either add this repository as a marketplace or upload a zip of this folder.

The tools need ops-lens 0.7.0 at `siren.service.re8ch.com`. Until it is released, the skill uses fixed queries through the Re8ch Tenant connector, without evidence grading.

## Data

Questions go to `siren.service.re8ch.com` with your Re8ch token, and answers carry the workload names your organization may see. Accounts without access get nothing. The plugin stores nothing.
