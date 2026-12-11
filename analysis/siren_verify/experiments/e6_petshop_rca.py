"""E6：PetShop（Hardt et al., CLeaR 2024）68 个注入故障的根因定位。
每个故障只有 5 个 5 分钟点（20 分钟窗口）——这是生产事故分析的真实规模：n 极小。
对比：随机 / '最常见根因'先验 / 与目标指标相关 / 纯异常分数 / 调用图约束 / 调用图遍历。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import glob, json, os
import numpy as np, pandas as pd, networkx as nx
from scipy.stats import spearmanr

ROOT = _os.path.join(DATA, "petshop", "dataset")
SCEN = ["low_traffic", "high_traffic", "temporal_traffic1", "temporal_traffic2"]


def node_cols(df):
    out = {}
    for c in df.columns:
        out.setdefault(c[0], []).append(c)
    return out


def robust_z(issue, normal):
    """每列：故障窗口均值相对正常期 (中位数, MAD) 的稳健 z；节点分数取各指标最大 |z|。"""
    med = normal.median()
    mad = (normal - med).abs().median() * 1.4826
    mad = mad.where(mad > 0, normal.std().where(normal.std() > 0, 1.0))
    return ((issue.mean() - med) / mad).abs().fillna(0)


rows = []
for sc in SCEN:
    G = nx.from_pandas_adjacency(pd.read_csv(f"{ROOT}/{sc}/graph.csv", index_col=0), create_using=nx.DiGraph)
    C = G.reverse()  # 因果方向：被调用方 → 调用方
    normal = pd.read_csv(f"{ROOT}/{sc}/noissue/metrics.csv", header=[0, 1, 2], index_col=0)
    for d in sorted(glob.glob(f"{ROOT}/{sc}/*/issue_*")):
        tg = json.load(open(f"{d}/target.json"))
        df = pd.read_csv(f"{d}/metrics.csv", header=[0, 1, 2], index_col=0)
        common = [c for c in df.columns if c in normal.columns]
        z = robust_z(df[common], normal[common])
        node_z = z.groupby(level=0).max()
        # 指标匹配：只看与目标同类的指标（延迟问题看延迟，可用性问题看可用性）
        zm = z[[c for c in z.index if c[1] == tg["target"]["metric"]]]
        node_zm = zm.groupby(level=0).max()
        cand = [n for n in node_z.index if n in G]
        tnode = tg["target"]["node"]
        tcol = (tnode, tg["target"]["metric"], tg["target"]["agg"])
        rc = tg["root_cause"]["node"]
        # 1) 相关：每个节点各指标与目标列在 5 个点上的 |Spearman| 最大值
        corr = {}
        for n in cand:
            best = 0
            for c in [c for c in df.columns if c[0] == n and c != tcol]:
                a, b = df[c].to_numpy(), df[tcol].to_numpy()
                if np.nanstd(a) > 0 and np.nanstd(b) > 0 and np.all(np.isfinite(a)) and np.all(np.isfinite(b)):
                    best = max(best, abs(spearmanr(a, b)[0]))
            corr[n] = best
        # 2) 调用图约束：只有能沿因果方向到达目标的节点才可能是根因
        anc = set(nx.ancestors(C, tnode)) | {tnode} if tnode in C else set(cand)
        gz = {n: node_z.get(n, 0) for n in cand if n in anc}
        # 3) 遍历：异常(z>3)且其因果父节点（它调用的下游）都不异常的节点优先
        anom = {n for n, v in gz.items() if v > 3}
        trav = {n: (1 if not (set(C.predecessors(n)) & anom) and n in anom else 0, gz[n]) for n in gz}
        rankings = {
            "相关(5个点上的|Spearman|)": sorted(cand, key=lambda n: -corr[n]),
            "纯异常分数(无拓扑)": sorted(cand, key=lambda n: -node_z.get(n, 0)),
            "调用图约束+异常分数": sorted(gz, key=lambda n: -gz[n]),
            "调用图遍历(最下游的异常节点)": sorted(trav, key=lambda n: (-trav[n][0], -trav[n][1])),
            "同类指标异常分数": sorted(cand, key=lambda n: -node_zm.get(n, 0)),
            "同类指标异常+排除目标自身": sorted([n for n in cand if n != tnode], key=lambda n: -node_zm.get(n, 0)),
        }
        row = {"scenario": sc, "issue": os.path.basename(d), "target": tg["target"]["metric"], "root": rc,
               "n_candidates": len(cand), "root_in_candidates": rc in cand, "n_reachable": len(gz)}
        for k, r in rankings.items():
            row[k] = r.index(rc) + 1 if rc in r else 999
        rows.append(row)

R = pd.DataFrame(rows)
prior = R["root"].value_counts()
res = {"n_issues": len(R), "root_in_candidates": float(R["root_in_candidates"].mean()),
       "median_candidates": float(R["n_candidates"].median()), "median_reachable": float(R["n_reachable"].median()),
       "distinct_roots": int(R["root"].nunique())}
res["随机"] = {"top1": float((1 / R["n_candidates"]).mean()), "top3": float((3 / R["n_candidates"]).clip(upper=1).mean())}
# 先验基线：总猜训练集里最常见的根因（留一法，避免偷看自己）
ranks = []
for i, r in R.iterrows():
    pc = R.drop(i)["root"].value_counts()
    ranks.append(list(pc.index).index(r["root"]) + 1 if r["root"] in pc.index else 999)
R["'最常见根因'先验(留一)"] = ranks
for k in ["同类指标异常分数", "同类指标异常+排除目标自身", "'最常见根因'先验(留一)", "相关(5个点上的|Spearman|)", "纯异常分数(无拓扑)", "调用图约束+异常分数", "调用图遍历(最下游的异常节点)"]:
    res[k] = {"top1": float((R[k] <= 1).mean()), "top3": float((R[k] <= 3).mean()),
              "by_target": {t: float((g[k] <= 1).mean()) for t, g in R.groupby("target")}}
print(json.dumps(res, ensure_ascii=False, indent=1))
json.dump(res, open(_os.path.join(RESULTS, f"e6.json"), "w"), indent=1, ensure_ascii=False)
R.to_csv(_os.path.join(RESULTS, f"e6_rows.csv"), index=False)
