# Observability GitOps repository

- Use signed commits and pull requests for every desired-state change.
- Never commit credentials or decrypted SOPS material.
- Pin images and OCI/Helm artifacts by digest.
- The production root is `clusters/re8ch`.
- Local Flux writers are permanently retired and forbidden. Never create, restore, scale, restart, repair, proxy or grant RBAC to Source, Kustomize, Helm, Notification, image automation, compatibility or domain Flux controllers.
- Retained Flux CRDs and manifests are historical/migration inputs only. GitHub webhooks/Actions plus the bounded cloud SSA executor are the sole delivery path, including emergency recovery.

- Before using RE8CH self-service or platform tools, read [docs/RE8CH-TOOLS.md](docs/RE8CH-TOOLS.md) and inspect the current Re8ch model-callable tool list and schemas. Backend authorization or a workflow example does not prove plugin publication.

## Shared developer context

- This repository is the desired-state authority for its own domain. The
  [service-backend developer-context declaration](https://github.com/re8ch/service-backend/blob/main/workspace/developer-context.yaml)
  supplies cross-repository navigation only and never overrides this file.
- Start every change from current `origin/main` in a task-specific `codex/*`
  worktree. Keep the base checkout clean; preserve dirty work before cleanup.
- A Codespace is an ephemeral developer machine, not a reconciliation
  controller. GitHub Actions and runtime read-back remain delivery evidence.
- Wiki, Projects and Gists are projections or task evidence. Stable context and
  desired state must be reviewed in Git; never place credentials in them.
- Public evidence follows the [shared privacy contract](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md).
  Public surfaces contain sanitized claims and commitments, never raw tenant or
  resource mappings, topology, telemetry, exact event timing or nonces.

## Agent presence (all runtimes)

Before editing any shared resource (Issue, pull request, branch, path or
cluster object), follow the
[agent presence protocol](https://github.com/re8ch/service-backend/blob/main/contracts/agent-presence/README.md):
list active `agent-claim` Issues on `re8ch/service-backend`, do not touch
anything another agent holds, claim what you will touch with a TTL, heartbeat
before every push or apply, and release with the outcome when done. This holds
for Claude, ChatGPT/Codex, Cursor, Gemini and in-cluster agents alike. With a
shell and token use
`python3 operations/agent-presence/presence.py` from `re8ch/service-backend`;
with GitHub tools only, use the Issue procedure in the protocol.
