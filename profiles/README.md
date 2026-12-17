# Siren installation profiles

Run from a reviewed checkout with Python and PyYAML. Each command emits a
canonical JSON plan and its SHA-256 digest. Both commands work offline.

```sh
python -m operations.releases.install_profile --profile full-stack
python -m operations.releases.install_profile --profile integration
```

| Profile | Provider inputs | Customer prerequisites |
| --- | --- | --- |
| `full-stack` | Pinned Grafana, PostgreSQL and renderer images, VictoriaMetrics and OpenTelemetry operator charts, kube-state-metrics and IncidentRelay charts | Platform bootstrap including CRDs and RBAC, a scoped Secretary interface and reviewed telemetry resources for collection, metrics, logs, traces and alerts |
| `integration` | No infrastructure changes | Existing authorized Grafana, metrics, logs, traces, alerting, IncidentRelay and Secretary interfaces |

Both Re8ch and Atlantic can select either profile. Store the chosen plan digest,
target, storage policy, credential references and endpoint bindings in the
authorized customer environment. Keep existing data and volume bindings during
adoption. For full-stack installations, use `requiredCustomerResources` to check
the customer render. The operator charts alone cannot create the telemetry stack.

The plan identifies provider inputs and prerequisites. It contains no rendered
cluster objects and grants no write access. Before delivery, bind the inputs to
the customer's reviewed release contracts and verify the exact target and
authorization. Only GitHub Actions and the bounded Cloud SSA executor deliver
the signed customer bundle. Its accepted digest is distinct from `planDigest`.

Verify each listed interface with a scoped native consumer using the
[native access contract](../docs/native-data-access.md). Report installation,
reconcile and live reads separately under the [evidence contract](../customers/README.md).
An unverified interface remains unknown.

When upgrading a managed provider, review the changed pin in
[providers.lock.json](providers.lock.json) alongside its release input.
CI compares chart digests and Grafana stack images to the reviewed sources.
