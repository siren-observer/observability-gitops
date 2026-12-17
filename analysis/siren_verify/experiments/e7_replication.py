"""E7：证据等级的代价与收益。同一批真实背景对，β=0（无关）与 β>0（真耦合，滞后 3）。
L1 = 差分+环移替代检验 p<0.05；L2 = L1 且前后半段各自显著、同号、滞后一致。
看 L2 把假阳性压到多低、又损失多少检出力。"""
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
from siren_verify.evidence import split_half_replicates

BETAS = [0.0, 0.1, 0.2, 0.4]
D = 3


def job(a):
    i, x, bg = a
    rng = np.random.default_rng(i)
    sc = np.std(np.diff(bg)) / np.std(np.diff(x))
    out = {}
    for b in BETAS:
        y = bg.copy()
        y[D:] += b * sc * x[:-D]
        r, l, p = corr_test(x, y, "diff_shift_gumbel", max_lag=6, B=99, rng=rng)
        l1 = p < 0.05
        rep, info = split_half_replicates(x, y, corr_test, method="diff_shift_gumbel", max_lag=6, B=99, rng=rng)
        out[b] = (l1, l1 and rep, l1 and rep and info["lag1"] == D)
    return out


if __name__ == "__main__":
    S = load_nab()
    res = {}
    for n in (400, 1000, 4000):
        pairs = null_pairs(S, n, 300, np.random.default_rng(n))
        with Pool(4) as pool:
            outs = pool.map(job, [(i, x, y) for i, (_, _, x, y) in enumerate(pairs)])
        res[f"n={n}"] = {str(b): {"L1": float(np.mean([o[b][0] for o in outs])),
                                  "L2": float(np.mean([o[b][1] for o in outs]))} for b in BETAS}
        print(n, res[f"n={n}"], flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e7.json"), "w"), indent=1)
