# 观测公式验证器（siren_verify）

验证 `clusters/re8ch` 里的告警、recording 和看板公式**是否计算了它声称计算的东西，并且有输入可算**。
只依赖 Python 标准库和 PyYAML；引擎（VictoriaMetrics、vmalert-tool、promtool）只有对拍层和意图测试层需要。

方法论文档：https://claude.ai/artifact/827dy6NUcq2ow6JuGGxMpA

## 五层，各自能证明什么

| 层 | 命令 | 需要 | 能证明 | 证明不了 |
|---|---|---|---|---|
| 静态检查 | `lint` | 无 | 公式在任何数据下都错的问题：缺失陷阱、读写分库、honorLabels、单位/窗口/比率命名、非可加量聚合、NoData=OK | 输入是否存在 |
| 线上检查 | `live-plan` / `live-judge` / `live-run` | 数据源 HTTP | 输入序列是否存在、采样密度、标签是否被改写、join 覆盖率、桶格式 | 公式的数学性质 |
| 合成真值对拍 | `conformance` | VM 实例 + promtool | `increase()` 和 `histogram_quantile()` 相对真值的误差，以及模型与引擎是否逐位一致 | 真实负载的长尾 |
| 性质测试 | `properties` | 无 | 窗口可加、起点不变、单位缩放、rate/sum 交换、分位数落桶、avg-of-ratios、OHLC 降采样损失 | — |
| 意图测试 | `scenarios` | vmalert-tool / promtool | 生产规则在构造场景下该触发时是否触发 | 读写分库的拓扑（单元测试盲区） |

三类盲区互补：单元测试看不到拓扑，静态检查看不到数据，线上检查看不到数学性质。

## 用法

```bash
# CI 门槛：只拒绝 baseline 之外的新 error
python -m verification.siren_verify lint clusters/re8ch --baseline verification/baseline.json

# 清理掉一条存量 error 后重写 baseline
python -m verification.siren_verify lint clusters/re8ch --write-baseline verification/baseline.json

# 线上：生成探针 → 在集群内执行并判定
python -m verification.siren_verify live-plan clusters/re8ch > plan.json
python -m verification.siren_verify live-run clusters/re8ch \
  --url default=http://vmselect:8481/select/0/prometheus \
  --url re8ch-analytics=http://vmsingle-re8ch-analytics:8429 --save snapshot.json
python -m verification.siren_verify live-judge clusters/re8ch --snapshot snapshot.json

# 对拍与性质（引擎可选，缺失时对应部分跳过）
python -m verification.siren_verify conformance --vm-url http://127.0.0.1:8428 --promtool "$(command -v promtool)" -n 25
python -m verification.siren_verify properties --scale 0.5
python -m verification.siren_verify scenarios clusters/re8ch --vmalert-tool ./vmalert-tool --promtool promtool

# 全部可用层 → JSON + Markdown
python -m verification.siren_verify report clusters/re8ch --out /tmp/report --snapshot snapshot.json
```

`live-run` 的快照含拓扑和遥测，**不要提交进仓库**，也不要放到公开表面（见 AGENTS.md 的公开证据规则）。

## 获取引擎

GitHub Release 下载在某些环境里被拦截，可以从 Go module 源码构建：

```bash
GOFLAGS=-mod=mod go install github.com/prometheus/prometheus/cmd/promtool@v0.316.0
# VictoriaMetrics 有 replace 指令，需先 go mod download 再在模块目录内 go build：
#   ./app/victoria-metrics 和 ./app/vmalert-tool
```

## baseline 棘轮

`baseline.json` 记录已接受的存量 error（键为 `check|where`）。新 error 会让 CI 失败；
修掉一条后在同一个 PR 里从 baseline 删掉它。目标是把它清空，而不是往里加。

## 测试

`tests/test_formula_verifier.py`：解析全部生产公式、已知反例（remoteWrite 路径、链式 record、缺失陷阱）、
baseline 棘轮、模型参考值、性质违例；找到 promtool / VM 时额外跑对拍。

## Alert-strategy verification

This directory checks whether the observation and alerting strategy in
`clusters/re8ch/resources.yaml` works. It does not check whether the YAML is
well formed. Every claim here is either a proof, a reproducible test, or a
measurement that can be recomputed from public data.

These modules (`strategy_lint`, `coverage`, `rules`, `scoring`, `theory`) answer whether the *alerting strategy* detects the failures it should. The formula verifier above answers whether each formula computes what it claims. Workflow: `.github/workflows/alert-verification.yml`.

| Layer | What it checks | How | Gate |
|---|---|---|---|
| Static proof | The rule cannot fire (`count(...) < 1`). The rule overwrites the identity labels of the failing object. Meta-monitoring is missing. | `python -m siren_verify.strategy_lint` | Provable defects ratchet against `catalog/lint-baseline.json`. |
| Fault injection | For each failure mode in `catalog/failure_modes.yaml`, which alerts fire, how fast, and with what collateral alerts. | `vmalert-tool unittest` evaluates every alert at every checkpoint. | `covered` modes must fire before their deadline. A `known_gap` that starts passing fails CI until the catalog is updated. |
| Theory | Burn-rate detection time, budget spent per page, reset time, and the `for` false-alarm rate under an i.i.d. assumption. CUSUM ARL. | `siren_verify/theory.py` | `tests/` asserts that the simulator matches the formulas. |
| Backtest | Detectors scored on NAB (24 series, 49 labelled windows, 971 days) and SMD (5 hosts × 38 metrics). | `experiments/run_all.py` | Report only. |

```bash
cd verification
python -m pytest -q tests
python -m siren_verify.strategy_lint --baseline catalog/lint-baseline.json
python -m siren_verify.coverage --tool /path/to/vmalert-tool --json results/coverage.json
python3 -I experiments/run_all.py --nab DATA/nab --smd DATA/smd --out results/experiments.json
```

Datasets are downloaded and are not vendored:
- NAB: `numenta/NAB`, `data/realKnownCause/*`, `data/realAWSCloudwatch/*` and `labels/combined_{windows,labels}.json` (AGPL-3.0).
- SMD: `NetManAIOps/OmniAnomaly`, `ServerMachineDataset/{test,test_label}` for machine-1-1, 1-6, 2-1, 3-4 and 3-7 (MIT).

`catalog/proposed_rules.yaml` holds candidate rules that close the confirmed
gaps. The harness evaluates them together with the live rules, so every
proposal comes with evidence. The candidates are not deployed from here.
