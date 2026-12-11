"""E3：规模化的多重检验。N 个指标的面板、N(N-1)/2 对、每对扫 ±6 个滞后。
随机挑 ~5% 的对注入真实耦合。比较 不校正 / Bonferroni / BH / BY 的实际 FDR 与检出力，
以及置换 p 的分辨率瓶颈（B=199 时最小 p=0.005）。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, sys, time, itertools
from multiprocessing import Pool
import numpy as np
from common import load_nab
from siren_verify.tests import corr_test
from siren_verify.multiple import bonferroni, bh, by

N_LIST = [10, 20, 40]
n = 1000


def panel(S, N, rng):
    names = list(S)
    pick = rng.choice(len(names), N, replace=False)
    X = []
    for j in pick:
        v = S[names[j]]
        s = rng.integers(0, len(v) - n + 1)
        X.append(v[s:s + n].copy())
    return X


def pair_job(a):
    i, j, x, y, seed = a
    rng = np.random.default_rng(seed)
    out = {}
    for m in ("diff_shift_gumbel", "diff_shift", "prewhiten"):
        t = time.perf_counter()
        out[m] = (corr_test(x, y, m, max_lag=6, B=199, rng=rng)[2], time.perf_counter() - t)
    return i, j, out


if __name__ == "__main__":
    S = {k: v for k, v in load_nab().items() if len(v) >= n}
    res = {}
    for N in N_LIST:
        agg = {}
        for rep in range(3):
            rng = np.random.default_rng(100 * N + rep)
            X = panel(S, N, rng)
            pairs = list(itertools.combinations(range(N), 2))
            truth = set(tuple(pairs[k]) for k in rng.choice(len(pairs), max(1, len(pairs) // 20), replace=False))
            for (i, j) in truth:  # i 领先 j 3 步
                sc = np.std(np.diff(X[j])) / np.std(np.diff(X[i]))
                X[j][3:] += 0.3 * sc * X[i][:-3]
            jobs = [(i, j, X[i], X[j], 7 * i + j + rep) for (i, j) in pairs]
            with Pool(4) as pool:
                outs = pool.map(pair_job, jobs)
            T = np.array([(i, j) in truth for i, j, _ in outs])
            for m in ("diff_shift_gumbel", "diff_shift", "prewhiten"):
                p = np.array([o[m][0] for _, _, o in outs])
                for name, adj in (("none", p), ("bonferroni", bonferroni(p)), ("BH", bh(p)), ("BY", by(p))):
                    rej = adj < 0.05
                    fd = np.sum(rej & ~T)
                    agg.setdefault((m, name), []).append((fd / max(1, rej.sum()), np.sum(rej & T) / T.sum(), fd))
                agg.setdefault((m, "ms"), []).append(1000 * np.mean([o[m][1] for _, _, o in outs]))
        for (m, name), v in agg.items():
            if name == "ms":
                res[f"N={N}|{m}|ms_per_pair"] = float(np.mean(v))
            else:
                v = np.array(v)
                res[f"N={N}|{m}|{name}"] = {"FDR": float(v[:, 0].mean()), "power": float(v[:, 1].mean()),
                                            "false_discoveries": float(v[:, 2].mean())}
        print(N, {k: v for k, v in res.items() if k.startswith(f"N={N}|")}, flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e3.json"), "w"), indent=1)
