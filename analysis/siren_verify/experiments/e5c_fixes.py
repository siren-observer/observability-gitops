"""E5c：补救措施（在'全部'场景上）。去季节用 2 阶傅里叶回归 + 线性去趋势（每序列 5 个参数），
而不是按相位均值（288 个参数会把噪声一起减掉）。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
DATA = _os.environ.get("SIREN_VERIFY_DATA", _os.path.join(_HERE, "..", "data"))
import json, os, sys
os.environ["E5_DIFF"] = "0"
sys.path.insert(0, ".."); sys.path.insert(0, ".")
import numpy as np
import e5_causal_synth as E


def deseason_fourier(X, period=288, K=2):
    t = np.arange(len(X))
    cols = [np.ones(len(X)), t / len(X)]
    for k in range(1, K + 1):
        cols += [np.sin(2 * np.pi * k * t / period), np.cos(2 * np.pi * k * t / period)]
    A = np.column_stack(cols)
    return X - A @ np.linalg.lstsq(A, X, rcond=None)[0]


def run(fix):
    agg = {}
    for rep in range(4):
        rng = np.random.default_rng(1000 * 10 + 1000 + rep)
        X, truth, conf, h = E.simulate(10, 1000, rng, **E.SCENARIOS["全部（季节+趋势+隐藏驱动）"])
        X = deseason_fourier(X)
        if fix == "observe_driver":
            X = np.column_stack([X, h])
        for name, fn in E.METHODS:
            found = {e for e in fn(X) if e[0] < 10 and e[1] < 10}
            agg.setdefault(name, []).append(E.score(found, truth, conf))
    return {n: {k: float(np.mean([s[k] for s in v])) for k in v[0]} for n, v in agg.items()}


if __name__ == "__main__":
    res = {}
    for fix in ("去季节+去趋势", "observe_driver"):
        res[fix] = run(fix)
        print(fix, {m: (round(v["precision"], 2), round(v["recall"], 2), v["confounder_false_edge"]) for m, v in res[fix].items()}, flush=True)
    json.dump(res, open(_os.path.join(RESULTS, f"e5c.json"), "w"), indent=1, ensure_ascii=False)
