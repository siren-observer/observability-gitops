"""E5b：真实微服务（PetShop 正常期，~2 天、5 分钟粒度）上，能否从指标相关里恢复调用图？
真值 = 调用图的无向边。用 AUROC（对所有节点对排序）衡量，不依赖阈值。
5 分钟粒度远粗于调用传播时延（毫秒~秒），所以'谁先谁后'在这个粒度上不可见。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, itertools
import numpy as np, pandas as pd, networkx as nx
from scipy.stats import spearmanr, rankdata

ROOT = _os.path.join(DATA, "petshop", "dataset")


def auroc(score, label):
    r = rankdata(score)
    pos = label.astype(bool)
    n1, n0 = pos.sum(), (~pos).sum()
    return float((r[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)) if n1 and n0 else float("nan")


def partial_corr_matrix(Z):
    P = np.linalg.pinv(np.cov(Z, rowvar=False) + 1e-6 * np.eye(Z.shape[1]))
    d = np.sqrt(np.diag(P))
    return -P / np.outer(d, d)


res = {}
for sc in ["low_traffic", "high_traffic", "temporal_traffic1"]:
    G = nx.from_pandas_adjacency(pd.read_csv(f"{ROOT}/{sc}/graph.csv", index_col=0), create_using=nx.DiGraph)
    df = pd.read_csv(f"{ROOT}/{sc}/noissue/metrics.csv", header=[0, 1, 2], index_col=0)
    for metric, agg in [("latency", "Average"), ("requests", "Sum")]:
        cols = [c for c in df.columns if c[1] == metric and c[2] == agg and c[0] in G]
        M = df[cols].interpolate(limit_direction="both")
        M = M.loc[:, (M.std() > 0) & (M.isna().mean() < 0.2)].dropna(axis=1)
        M = M.loc[:, M.diff().iloc[1:].std() > 0]
        nodes = [c[0] for c in M.columns]
        X = M.to_numpy(float)
        pairs = list(itertools.combinations(range(len(nodes)), 2))
        U = G.to_undirected()
        lab = np.array([U.has_edge(nodes[i], nodes[j]) for i, j in pairs])
        R = rankdata(X, axis=0)
        dR = rankdata(np.diff(X, axis=0), axis=0)
        S_lvl = np.corrcoef(R, rowvar=False)
        S_dif = np.corrcoef(dR, rowvar=False)
        P_dif = partial_corr_matrix((dR - dR.mean(0)) / dR.std(0))
        # 共同驱动（总流量）作为条件：控制所有节点的平均秩变化（一阶主成分的廉价替身）
        drv = dR.mean(1, keepdims=True)
        resid = dR - drv @ np.linalg.lstsq(np.c_[np.ones(len(drv)), drv], dR, rcond=None)[0][1:] - dR.mean(0)
        S_ctrl = np.corrcoef(resid, rowvar=False)
        key = f"{sc}|{metric}/{agg}"
        res[key] = {"nodes": len(nodes), "true_edges": int(lab.sum()), "pairs": len(pairs), "edge_density": float(lab.mean())}
        for name, S in [("水平值秩相关", S_lvl), ("差分秩相关", S_dif), ("差分偏相关(全条件)", P_dif), ("差分秩相关|控制总体驱动", S_ctrl)]:
            s = np.nan_to_num(np.array([abs(S[i, j]) for i, j in pairs]))
            k = int(lab.sum())
            top = np.argsort(-s)[:k]
            res[key][name] = {"AUROC": auroc(s, lab), "precision@k": float(lab[top].mean())}
        print(key, json.dumps(res[key], ensure_ascii=False), flush=True)
json.dump(res, open(_os.path.join(RESULTS, f"e5b.json"), "w"), indent=1, ensure_ascii=False)
