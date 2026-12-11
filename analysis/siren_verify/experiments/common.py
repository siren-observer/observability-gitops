import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import glob, os, sys
import numpy as np, pandas as pd
NAB = _os.path.join(DATA, "NAB", "data")


def load_nab(min_len=1200):
    out = {}
    for f in sorted(glob.glob(f"{NAB}/real*/*.csv")):
        v = pd.read_csv(f)["value"].to_numpy(float)
        if len(v) >= min_len and np.std(v) > 0:
            out[os.path.relpath(f, NAB)] = v
    return out


def null_pairs(series, n, k, rng):
    """来自不同类别（不同系统、不同时间）的序列对：真实的'无关'。随机起点。"""
    names = list(series)
    cats = {s: s.split("/")[0] for s in names}
    pairs = []
    while len(pairs) < k:
        a, b = rng.choice(len(names), 2, replace=False)
        A, Bn = names[a], names[b]
        if cats[A] == cats[Bn]:
            continue
        xa, xb = series[A], series[Bn]
        if len(xa) < n or len(xb) < n:
            continue
        ia = rng.integers(0, len(xa) - n + 1)
        ib = rng.integers(0, len(xb) - n + 1)
        x, y = xa[ia:ia + n], xb[ib:ib + n]
        if np.std(x) == 0 or np.std(y) == 0 or np.std(np.diff(x)) == 0 or np.std(np.diff(y)) == 0:
            continue
        pairs.append((A, Bn, x, y))
    return pairs
