"""E1c：规模化 p 值（尾部外推）的校准：正态尾 vs Gumbel 极值尾，与 E1 同样的无关配对。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, sys
from multiprocessing import Pool
import numpy as np
from common import load_nab, null_pairs
from siren_verify.tests import corr_test
M = ["diff_shift_gauss", "diff_shift_gumbel"]


def run(a):
    i, x, y, L = a
    rng = np.random.default_rng(1000 + i)
    return {m: corr_test(x, y, m, max_lag=L, B=99, rng=rng)[2] for m in M}


if __name__ == "__main__":
    S = load_nab()
    res = {}
    for n, L in ((200, 6), (1000, 0), (1000, 6)):
        pairs = null_pairs(S, n, 300, np.random.default_rng(n + L))
        with Pool(4) as pool:
            outs = pool.map(run, [(i, x, y, L) for i, (_, _, x, y) in enumerate(pairs)])
        k = f"n={n},lags=±{L}"
        res[k] = {m: {a: float(np.mean([o[m] < a for o in outs])) for a in (0.05, 0.01, 0.001)} for m in M}
        print(k, res[k], flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e1c.json"), "w"), indent=1)
