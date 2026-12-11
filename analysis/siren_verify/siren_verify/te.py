"""转移熵 TE(x→y) = I(y_t ; x_{t-1..} | y_{t-1..})。离散化（分位数分箱）估计。
对高斯线性系统 TE = ½·ln(RSS_r/RSS_f)，与 Granger 等价；它的优势只在非线性/非高斯耦合上，
代价是样本需求按 bins^(k+l+1) 增长。"""
import numpy as np
from .surrogates import GENERATORS


def _disc(v, bins):
    q = np.quantile(v, np.linspace(0, 1, bins + 1)[1:-1])
    return np.searchsorted(q, v, side="right")


def _H(*cols, bins):
    code = np.zeros(len(cols[0]), dtype=np.int64)
    for c in cols:
        code = code * bins + c
    _, cnt = np.unique(code, return_counts=True)
    p = cnt / cnt.sum()
    return -np.sum(p * np.log(p))


def transfer_entropy(x, y, bins=3, k=1, lag=1):
    x = _disc(np.asarray(x, float), bins)
    y = _disc(np.asarray(y, float), bins)
    n = len(y)
    s = max(k, lag)
    yt = y[s:]
    yp = [y[s - j: n - j] for j in range(1, k + 1)]
    xp = x[s - lag: n - lag]
    # TE = H(yt,yp) + H(yp,xp) - H(yp) - H(yt,yp,xp)
    return (_H(yt, *yp, bins=bins) + _H(*yp, xp, bins=bins)
            - _H(*yp, bins=bins) - _H(yt, *yp, xp, bins=bins))


def te_test(x, y, bins=3, k=1, lag=1, diff=True, B=199, rng=None, surrogate="shift", tail="empirical"):
    """tail='gauss'：用替代分布的均值/标准差做正态尾部近似，得到连续 p 值（大规模 FDR 必需）。"""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if diff:
        x, y = np.diff(x), np.diff(y)
    T = transfer_entropy(x, y, bins, k, lag)
    rng = rng if rng is not None else np.random.default_rng(0)
    g = GENERATORS[surrogate]
    null = np.array([transfer_entropy(g(x, rng), y, bins, k, lag) for _ in range(B)])
    if tail == "gauss":
        from scipy.stats import norm
        return T, float(norm.sf((T - null.mean()) / (null.std() + 1e-12)))
    return T, (1 + np.sum(null >= T)) / (1 + B)
