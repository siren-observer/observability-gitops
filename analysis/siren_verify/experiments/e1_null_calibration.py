"""E1：真实'无关'序列对上的假阳性率（FPR）。α=0.05，合格方法 FPR 应≈5%。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, time, sys
from multiprocessing import Pool
import numpy as np
from common import load_nab, null_pairs
from siren_verify.tests import corr_test

METHODS = ["naive", "naive_lagfix", "neff_lag1", "neff_bartlett", "diff", "diff_neff",
           "prewhiten", "shift", "block", "iaaft", "diff_shift", "diff_iaaft"]


def run(args):
    i, x, y, n, L = args
    rng = np.random.default_rng(1000 + i)
    out = {}
    for m in METHODS:
        t = time.perf_counter()
        r, l, p = corr_test(x, y, m, max_lag=L, B=199, rng=rng)
        out[m] = (p, time.perf_counter() - t, r)
    return out


if __name__ == "__main__":
    K = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    S = load_nab()
    res = {}
    for n in (200, 1000):
        for L in (0, 6):
            rng = np.random.default_rng(n + L)
            pairs = null_pairs(S, n, K, rng)
            with Pool(4) as pool:
                outs = pool.map(run, [(i, x, y, n, L) for i, (_, _, x, y) in enumerate(pairs)])
            key = f"n={n},lags=±{L}"
            res[key] = {m: {"fpr": float(np.mean([o[m][0] < 0.05 for o in outs])),
                            "ms_per_test": 1000 * float(np.mean([o[m][1] for o in outs])),
                            "median_abs_r": float(np.median([abs(o[m][2]) for o in outs]))}
                        for m in METHODS}
            print(key, {m: round(v["fpr"], 3) for m, v in res[key].items()}, flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e1.json"), "w"), indent=1, ensure_ascii=False)
