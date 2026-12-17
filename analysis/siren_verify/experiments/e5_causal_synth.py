"""E5a：带真值的因果发现对比。N 个节点的稀疏滞后 DAG（滞后 1~3），外加：
- 1 个隐藏共同驱动同时影响两个节点（它们之间没有边，报出边即假阳性）
- 所有节点共享日周期（随机相位）与慢趋势
方法：两两滞后相关 / 两两 Granger / 两两转移熵 / 条件 Granger（全 VAR）/ PCMCI(ParCorr)。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, sys, time, itertools
import numpy as np
import os
from multiprocessing import Pool
from siren_verify.tests import corr_test
from siren_verify.granger import granger_test
from siren_verify.te import te_test
from siren_verify.multiple import bh
DIFF = os.environ.get("E5_DIFF", "1") == "1"


def simulate(N, T, rng, p_edge=None, season=1.5, trend=2.0, conf=0.7):
    p_edge = p_edge or min(0.3, 2.0 / N)
    order = rng.permutation(N)
    edges = {}
    for a, b in itertools.combinations(range(N), 2):
        if rng.random() < p_edge:
            i, j = order[a], order[b]
            edges[(i, j)] = (rng.integers(1, 4), rng.choice([-1, 1]) * rng.uniform(0.3, 0.6))
    hidden_pair = tuple(rng.choice(N, 2, replace=False))
    burn = 200
    L = T + burn
    X = np.zeros((L, N))
    h = np.zeros(L)
    for t in range(1, L):
        h[t] = 0.8 * h[t - 1] + rng.standard_normal()
    E = rng.standard_normal((L, N))
    for t in range(3, L):
        X[t] = 0.5 * X[t - 1] + E[t]
        for (i, j), (lag, w) in edges.items():
            X[t, j] += w * X[t - lag, i]
        X[t, hidden_pair[0]] += conf * h[t - 1]
        X[t, hidden_pair[1]] += conf * h[t - 2]
    X = X[burn:]
    tt = np.arange(T)
    period = 288
    for k in range(N):  # 共享日周期 + 慢趋势：运维指标的标配
        X[:, k] += season * np.sin(2 * np.pi * tt / period + rng.uniform(0, 2 * np.pi)) + rng.uniform(-trend, trend) * tt / T
    return X, set(edges), set([hidden_pair, hidden_pair[::-1]]), h[burn:]


def score(found, truth, conf):
    tp = len(found & truth)
    prec = tp / len(found) if found else 1.0
    rec = tp / len(truth) if truth else 1.0
    return {"precision": prec, "recall": rec, "n_found": len(found), "confounder_false_edge": bool(found & conf)}


def pw_job(a):
    i, j, x, y, seed, which = a
    rng = np.random.default_rng(seed)
    if which == "corr":
        r, l, p = corr_test(x, y, "diff_shift_gauss" if DIFF else "shift_gauss", max_lag=3, B=99, rng=rng)
        return p if l > 0 else 1.0
    if which == "granger":
        return granger_test(x, y, p=3, diff=DIFF)[1]
    if which == "te":
        return te_test(x, y, bins=3, k=1, lag=1, diff=DIFF, B=99, rng=rng, tail="gauss")[1]


def run_pairwise(X, which):
    N = X.shape[1]
    pairs = [(i, j) for i in range(N) for j in range(N) if i != j]
    with Pool(4) as pool:
        p = pool.map(pw_job, [(i, j, X[:, i], X[:, j], 31 * i + j, which) for i, j in pairs])
    q = bh(np.array(p))
    return set(pairs[k] for k in np.where(q < 0.05)[0])


def run_mv_granger(X):
    N = X.shape[1]
    D = np.diff(X, axis=0) if DIFF else X
    out, ps = [], []
    from siren_verify.granger import granger_F
    for j in range(N):
        for i in range(N):
            if i == j:
                continue
            Z = [D[:, k] for k in range(N) if k not in (i, j)]
            ps.append(granger_F(D[:, i], D[:, j], 3, Z)[1])
            out.append((i, j))
    q = bh(np.array(ps))
    return set(out[k] for k in np.where(q < 0.05)[0])


def run_pcmci(X):
    from tigramite import data_processing as pp
    from tigramite.pcmci import PCMCI
    from tigramite.independence_tests.parcorr import ParCorr
    D = np.diff(X, axis=0) if DIFF else X
    df = pp.DataFrame(D)
    pc = PCMCI(dataframe=df, cond_ind_test=ParCorr(significance="analytic"), verbosity=0)
    r = pc.run_pcmci(tau_min=1, tau_max=3, pc_alpha=0.05)
    q = pc.get_corrected_pvalues(p_matrix=r["p_matrix"], fdr_method="fdr_bh")
    N = X.shape[1]
    return set((i, j) for i in range(N) for j in range(N) if i != j and np.any(q[i, j, 1:] < 0.05))


def deseason(X, period=288):
    """按相位减去季节均值（周期已知时最便宜的去季节）。"""
    X = X.copy()
    ph = np.arange(len(X)) % period
    for k in range(period):
        X[ph == k] -= X[ph == k].mean(0)
    return X


METHODS = [("两两滞后相关(替代检验)", lambda X: run_pairwise(X, "corr")),
           ("两两 Granger", lambda X: run_pairwise(X, "granger")),
           ("两两转移熵", lambda X: run_pairwise(X, "te")),
           ("条件 Granger(全VAR)", run_mv_granger),
           ("PCMCI(ParCorr)", run_pcmci)]

SCENARIOS = {
    "干净（无季节、无隐藏驱动）": dict(season=0, trend=0, conf=0),
    "+共享日周期": dict(season=1.5, trend=0, conf=0),
    "+隐藏共同驱动": dict(season=0, trend=0, conf=0.7),
    "全部（季节+趋势+隐藏驱动）": dict(season=1.5, trend=2.0, conf=0.7),
}


def evaluate(N, T, kw, reps, fix=None, methods=METHODS):
    agg = {}
    for rep in range(reps):
        rng = np.random.default_rng(1000 * N + T + rep)
        X, truth, conf, h = simulate(N, T, rng, **kw)
        if fix == "deseason":
            X = deseason(X)
        if fix == "observe_driver":  # 把驱动量测出来并纳入条件集（例如总请求量、采集覆盖数）
            X = np.column_stack([deseason(X), h])
        for name, fn in methods:
            t = time.perf_counter()
            found = {e for e in fn(X) if e[0] < N and e[1] < N}
            sc = score(found, truth, conf)
            sc["seconds"] = time.perf_counter() - t
            agg.setdefault(name, []).append(sc)
    return {name: {k: float(np.mean([s[k] for s in v])) for k in v[0]} for name, v in agg.items()}


if __name__ == "__main__":
    res = {}
    for sname, kw in SCENARIOS.items():
        res[f"场景:{sname}"] = evaluate(10, 1000, kw, 4)
        print(sname, {m: (round(v["precision"], 2), round(v["recall"], 2)) for m, v in res[f"场景:{sname}"].items()}, flush=True)
    for fix in ("deseason", "observe_driver"):
        res[f"补救:{fix}"] = evaluate(10, 1000, SCENARIOS["全部（季节+趋势+隐藏驱动）"], 4, fix=fix)
        print(fix, {m: (round(v["precision"], 2), round(v["recall"], 2)) for m, v in res[f"补救:{fix}"].items()}, flush=True)
    for N in (5, 10, 20, 40):
        ms = [m for m in METHODS if not (N > 20 and m[0] == "两两转移熵")]
        res[f"规模:N={N}"] = evaluate(N, 1000, SCENARIOS["干净（无季节、无隐藏驱动）"], 2 if N < 40 else 1, methods=ms)
        print(N, {m: (round(v["precision"], 2), round(v["recall"], 2), round(v["seconds"], 2)) for m, v in res[f"规模:N={N}"].items()}, flush=True)
    for T in (150, 300, 3000):
        res[f"样本:T={T}"] = evaluate(10, T, SCENARIOS["干净（无季节、无隐藏驱动）"], 3)
        print(T, {m: (round(v["precision"], 2), round(v["recall"], 2)) for m, v in res[f"样本:T={T}"].items()}, flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e5a.json"), "w"), indent=1, ensure_ascii=False)
