# Collaboration runtime contract

Tracking: https://github.com/siren-observer/observability-gitops/issues/50

This repository owns tenant-api deployment, module registration and
self-service routing. Collaboration, provider administration and temporary
bootstrap publication are independent switches and remain disabled by default.

Activation requires all of the following:

- the provider's scoped authorization behavior is verified with nonproduction
  data;
- application-tenant authorization is separate from infrastructure-admin
  membership;
- management credentials stay in approved Secret custody and never enter Git,
  logs or public evidence;
- runtime RBAC is installed by platform bootstrap and cannot be self-granted by
  the bounded SSA executor;
- reviewed plans constrain management writes; arbitrary native calls and
  caller-selected credential destinations are rejected;
- a real consumer probe verifies consent, isolation, revocation and negative
  cross-subject access before enablement.

The temporary bootstrap catalog is not a steady-state management surface. After
dedicated credentials exist, remove its mounts and disable the switch. A merged
PR, published image or active grant alone is never completion evidence.

Raw provider results, identities, credential metadata and operation timelines
remain in the private observation Project or approved evidence store. Public
completion uses the shared sanitized evidence envelope.
