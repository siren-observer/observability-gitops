# Alert-strategy verification (Siren)

This directory checks whether the observation and alerting strategy in
`clusters/re8ch/resources.yaml` works. It does not check whether the YAML is
well formed. Every claim here is either a proof, a reproducible test, or a
measurement that can be recomputed from public data.

| Layer | What it checks | How | Gate |
|---|---|---|---|
| Static proof | The rule cannot fire (`count(...) < 1`). The rule overwrites the identity labels of the failing object. Meta-monitoring is missing. | `python -m siren_verify.lint` | Provable defects ratchet against `catalog/lint-baseline.json`. |
| Fault injection | For each failure mode in `catalog/failure_modes.yaml`, which alerts fire, how fast, and with what collateral alerts. | `vmalert-tool unittest` evaluates every alert at every checkpoint. | `covered` modes must fire before their deadline. A `known_gap` that starts passing fails CI until the catalog is updated. |
| Theory | Burn-rate detection time, budget spent per page, reset time, and the `for` false-alarm rate under an i.i.d. assumption. CUSUM ARL. | `siren_verify/theory.py` | `tests/` asserts that the simulator matches the formulas. |
| Backtest | Detectors scored on NAB (24 series, 49 labelled windows, 971 days) and SMD (5 hosts × 38 metrics). | `experiments/run_all.py` | Report only. |

```bash
cd verification
python -m pytest -q tests
python -m siren_verify.lint --baseline catalog/lint-baseline.json
python -m siren_verify.coverage --tool /path/to/vmalert-tool --json results/coverage.json
python3 -I experiments/run_all.py --nab DATA/nab --smd DATA/smd --out results/experiments.json
```

Datasets are downloaded and are not vendored:
- NAB: `numenta/NAB`, `data/realKnownCause/*`, `data/realAWSCloudwatch/*` and `labels/combined_{windows,labels}.json` (AGPL-3.0).
- SMD: `NetManAIOps/OmniAnomaly`, `ServerMachineDataset/{test,test_label}` for machine-1-1, 1-6, 2-1, 3-4 and 3-7 (MIT).

`catalog/proposed_rules.yaml` holds candidate rules that close the confirmed
gaps. The harness evaluates them together with the live rules, so every
proposal comes with evidence. The candidates are not deployed from here.
