"""E4：复刻'17 个库同时变点'。30 条真实背景序列（各自来自不同时间段），
t0 处采集覆盖变化：其中 17 条被乘上 1.3~2.0（多抓了目标/口径变化），同时一个采集元指标
（抓取目标数）阶跃。另有一对真实耦合（a→b，滞后 2）。看各方法会报出多少'相关'。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, itertools
import numpy as np
from common import load_nab
from siren_verify.tests import corr_test
from siren_verify.multiple import bh
from siren_verify.commonmode import cochange_test, common_factor_share, partial_corr, pc1
from siren_verify.stats import spearman, r_pvalue

n, N, K, t0 = 1000, 30, 17, 600


def change_points(v, w=48, z=3.0):
    """滑窗中位数跳变检测：跳变 / 前窗 MAD，取局部最大（演示用；生产可换 PELT/BOCPD）。"""
    v = np.asarray(v, float)
    J = np.zeros(len(v))
    for t in range(w, len(v) - w):
        pre = v[t - w:t]
        s = np.median(np.abs(pre - np.median(pre))) * 1.4826 + 1e-9
        J[t] = (np.median(v[t:t + w]) - np.median(pre)) / s
    cps = []
    for t in np.argsort(-np.abs(J)):
        if abs(J[t]) < z:
            break
        if all(abs(t - c) > w for c in cps):
            cps.append(int(t))
    return sorted(cps)


S = {k: v for k, v in load_nab().items() if len(v) >= n}
rng = np.random.default_rng(42)
names = list(S)
pick = rng.choice(len(names), N, replace=False)
X = np.column_stack([S[names[j]][(s := rng.integers(0, len(S[names[j]]) - n + 1)): s + n] for j in pick]).astype(float)
affected = rng.choice(np.arange(2, N), K, replace=False)
X0 = X.copy()  # 对照面板：没有采集变化
for j in affected:
    sd = np.median(np.abs(X[:, j] - np.median(X[:, j]))) * 1.4826 or np.std(X[:, j])
    X[t0:, j] += rng.uniform(2.0, 4.0) * sd  # 新增抓取目标带来的阶跃
a, b = 0, 1
X0[2:, b] += 0.4 * np.std(np.diff(X0[:, b])) / np.std(np.diff(X0[:, a])) * X0[:-2, a]
X[2:, b] += 0.4 * np.std(np.diff(X[:, b])) / np.std(np.diff(X[:, a])) * X[:-2, a]
coverage = np.r_[np.full(t0, 40.0), np.full(n - t0, 57.0)]  # 抓取目标数元指标
truth = {(a, b)}
art = set(itertools.combinations(sorted(affected), 2))

pairs = list(itertools.combinations(range(N), 2))
res = {}


CUR = {"tag": ""}


def summarize(name, p):
    name = name + CUR["tag"]
    q = bh(np.asarray(p))
    rej = [pairs[k] for k in np.where(q < 0.05)[0]]
    res[name] = {"discoveries": len(rej), "artifact_pairs": sum(r in art for r in rej),
                 "true_pair_found": (a, b) in rej}
    print(name, res[name], flush=True)

from siren_verify.stats import lagged_pair


def lagscan(fn, i, j, L=6):
    best = 1.0
    for l in range(-L, L + 1):
        xa, yb = lagged_pair(dX[:, i], dX[:, j], l)
        best = min(best, fn(xa, yb, l))
    return 1 - (1 - best) ** (2 * L + 1)


def _sl(v, l, which):
    if l > 0:
        return v[l:] if which == "y" else v[:-l]
    if l < 0:
        return v[:l] if which == "y" else v[-l:]
    return v


def run_all(X, tag):
    CUR["tag"] = tag
    global dX
    # 1) 朴素：水平值 Pearson，iid p
    summarize("水平值 Pearson + iid p + BH", [corr_test(X[:, i], X[:, j], "naive")[2] for i, j in pairs])
    # 2) 差分 Pearson（差分对阶跃无免疫：t0 处一个共同尖峰就能撑起相关）
    summarize("差分 Pearson + iid p + BH", [corr_test(X[:, i], X[:, j], "diff", max_lag=6)[2] for i, j in pairs])
    # 3) 差分 Spearman（秩对单个尖峰稳健）
    dX = np.diff(X, axis=0)
    globals()["dX"] = dX


    summarize("差分 Spearman + iid p + BH", [lagscan(lambda u, w, l: r_pvalue(spearman(u, w), len(u)), i, j) for i, j in pairs])
    # 4) 替代检验（水平值，环移）
    summarize("水平值 环移替代 + BH", [corr_test(X[:, i], X[:, j], "shift_gauss", max_lag=6, B=99,
                                                rng=np.random.default_rng(k))[2] for k, (i, j) in enumerate(pairs)])
    # 5) 控制采集元指标后的偏相关（差分）
    dc = np.diff(coverage)
    summarize("差分 Pearson | 控制覆盖元指标", [lagscan(lambda u, w, l: r_pvalue(partial_corr(u, w, [_sl(dc, l, "y")]), len(u)), i, j) for i, j in pairs])
    summarize("差分 Spearman | 控制覆盖元指标", [lagscan(lambda u, w, l: r_pvalue(partial_corr(np.argsort(np.argsort(u)), np.argsort(np.argsort(w)), [_sl(dc, l, "y")]), len(u)), i, j) for i, j in pairs])
    # 6) 控制面板第一主成分（没有元指标时的替代品）
    f = pc1(dX)
    summarize("差分 Pearson | 控制面板 PC1", [lagscan(lambda u, w, l: r_pvalue(partial_corr(u, w, [_sl(f, l, "y")]), len(u)), i, j) for i, j in pairs])



if "debug" not in __import__("sys").argv: run_all(X0, "【对照：无采集变化】")
if "debug" not in __import__("sys").argv: run_all(X, "【有采集变化】")

# 共变检测
cps = {j: change_points(X[:, j]) for j in range(N)}
hot, cnt, p, members = cochange_test(cps, n, bucket=48, B=999)
share, frac = common_factor_share(X, t0=t0, w=24)
res["cochange"] = {"hot_bucket_start": hot, "series_changed": cnt, "p": p, "true_t0": t0,
                   "affected_detected": len(set(members) & set(affected.tolist())), "affected_total": K,
                   "frac_series_jump_gt3": frac,
                   "coverage_changes_same_bucket": any(abs(t - hot) <= 48 for t in change_points(coverage + rng.normal(0, .01, n)))}
print(res["cochange"])
json.dump(res, open(_os.path.join(RESULTS, "e4.json"), "w"), indent=1, ensure_ascii=False)

if __name__ == "__main__" and "debug" in __import__("sys").argv:
    for j in affected:
        print(j, [c for c in cps[j]], round(float(np.median(np.abs(X0[:, j]-np.median(X0[:, j])))),2))
