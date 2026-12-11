"""E2：检出力。在真实背景序列里注入已知强度、已知滞后的耦合：
y = bg_y + β·(sd(Δbg_y)/sd(Δx))·x_{t-d}。β 以"差分噪声单位"计，对齐了运维里'一个变化带动另一个变化'的语义。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, sys, time
from multiprocessing import Pool
import numpy as np
from common import load_nab, null_pairs
from siren_verify.tests import corr_test

METHODS = ["naive", "neff_lag1", "neff_bartlett", "diff", "prewhiten", "shift", "iaaft",
           "diff_shift", "diff_shift_gauss", "shift_gauss"]
BETAS = [0.0, 0.05, 0.1, 0.2, 0.4]
D = 3


def run(a):
    i, x, bg, n = a
    rng = np.random.default_rng(i)
    sc = np.std(np.diff(bg)) / np.std(np.diff(x))
    out = {}
    for b in BETAS:
        y = bg.copy()
        y[D:] += b * sc * x[:-D]
        for m in METHODS:
            r, l, p = corr_test(x, y, m, max_lag=6, B=199, rng=rng)
            out[(b, m)] = (p < 0.05, p < 0.05 and l == D)
    return out


if __name__ == "__main__":
    K = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    S = load_nab()
    res = {}
    for n in (200, 1000):
        pairs = null_pairs(S, n, K, np.random.default_rng(7 + n))
        with Pool(4) as pool:
            outs = pool.map(run, [(i, x, y, n) for i, (_, _, x, y) in enumerate(pairs)])
        for m in METHODS:
            res[f"n={n}|{m}"] = {str(b): {"reject": float(np.mean([o[(b, m)][0] for o in outs])),
                                          "reject_at_true_lag": float(np.mean([o[(b, m)][1] for o in outs]))}
                                 for b in BETAS}
            print(n, m, [round(res[f'n={n}|{m}'][str(b)]['reject_at_true_lag'], 2) for b in BETAS], flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e2.json"), "w"), indent=1)
