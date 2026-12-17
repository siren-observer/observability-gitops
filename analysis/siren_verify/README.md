# siren_verify：让时序相关/因果结论可验证

研究线"验证相关性结论的数理方法"的交付物。不在任何部署路径上，不写集群，不读凭据。

方法论与全部实验数字：[Siren 相关性与因果结论的可验证方法](https://claude.ai/artifact/FWi3oXzSeWXj8DjkP47vHi)

## 给 Siren Lens 的入口

```python
from siren_verify import verify_pair, verify_batch, BLOCKERS

r = verify_pair(x, y, max_lag=6, period=288,
                controls={"coverage_targets": cov, "traffic": rps},
                events=[1203, 1580])
r["level"], r["label"], r["lag"], r["blocked_by"], r["blocked_reason"]

rows = verify_batch(X, names, max_lag=6, period=288)  # 一个事件窗口的 top-k 指标，统一 BH
```

纯函数，只吃 numpy 数组，不做 IO。`blocked_by` 是固定枚举（`BLOCKERS`），证据等级 L0~L4：

| 等级 | 晋升条件 |
|---|---|
| L1 稳健关联 | 去周期+差分后的环移替代检验（Gumbel 尾）q<0.05；n_eff≥30；截尾 1% 后仍成立 |
| L2 可复现关联 | 前后两半各自显著、同号、同滞后；控制采集元指标/共同驱动后不消失 |
| L3 有方向 | 条件 Granger 单向成立，与相关的领先方向一致 |
| L4 干预验证 | x 的发布/注入/变更事件后 y 的响应超过随机安慰剂时刻 |

## 模块

| 模块 | 内容 |
|---|---|
| `stats.py` | Pearson/Spearman、ACF、Bartlett 有效样本量、AR 预白化、滞后扫描 |
| `surrogates.py` | 环移、平稳块自助、相位随机化、IAAFT |
| `tests.py` | 12+ 种相关显著性检验（朴素 → 替代数据 + Gumbel 尾） |
| `multiple.py` | Bonferroni、Holm、BH、BY、Storey q |
| `granger.py` / `te.py` | （条件）Granger、离散转移熵，均可用替代数据给 p |
| `commonmode.py` | 共变检验（采集假象）、面板第一主成分、偏相关 |
| `evidence.py` / `api.py` | 证据等级、前后半段复现、事件研究、对外接口 |

## 复现实验

```bash
pip install -r requirements.txt
python -m pytest -q tests
# 数据：NAB、PetShop 放到 data/（或设 SIREN_VERIFY_DATA）
git clone --depth 1 https://github.com/numenta/NAB data/NAB
git clone --depth 1 https://github.com/amazon-science/petshop-root-cause-analysis data/petshop
python experiments/e1_null_calibration.py   # 结果写到 results/（或 SIREN_VERIFY_RESULTS）
```

| 实验 | 问题 |
|---|---|
| E1 / E1c | 12 种检验在真实无关序列对上的假阳性率；尾部外推的校准 |
| E2 | 注入已知耦合时的检出力 |
| E3 | 10~40 个指标规模下的多重检验 FDR，以及置换 p 的分辨率瓶颈 |
| E4 | 复刻"17 个库同时变点"的采集假象 |
| E5a/b/c | Granger/转移熵/PCMCI 在季节性、隐藏驱动、规模下的表现；PetShop 拓扑恢复；补救措施 |
| E6 | PetShop 68 个注入故障的根因定位，与先验基线对比 |
| E7 | L1→L2 的误报与检出力代价 |
| E8 | Siren Lens 模拟微服务集端到端：全时段、故障窗口、发布事件研究（数据在 /mnt/project-files/siren-lens/sim/，SIREN_LENS_SIM 覆盖） |

`results/` 里是本次运行的原始 JSON，文档里的数字都来自这里。
