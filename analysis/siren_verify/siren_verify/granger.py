"""Granger 因果：x 的过去是否在 y 自身过去之外提供了 y 的预测信息。
注意：Granger ≠ 因果。共同驱动、采样频率过粗（同期效应）、非平稳都会造成假阳性。"""
import numpy as np
from scipy import stats as _st
from .surrogates import GENERATORS


def _lagmat(v, p, n):
    return np.column_stack([v[p - k: n - k] for k in range(1, p + 1)])


def _rss(X, Y):
    beta, *_ = np.linalg.lstsq(X, Y, rcond=None)
    r = Y - X @ beta
    return float(r @ r)


def granger_F(x, y, p, Z=None):
    n = len(y)
    Y = y[p:]
    base = [np.ones(n - p), _lagmat(y, p, n)]
    if Z is not None:
        for z in Z:
            base.append(_lagmat(z, p, n))
    Xr = np.column_stack(base)
    Xf = np.column_stack(base + [_lagmat(x, p, n)])
    rr, rf = _rss(Xr, Y), _rss(Xf, Y)
    df1, df2 = p, (n - p) - Xf.shape[1]
    if rf <= 1e-300 or df2 < 1:
        return 0.0, 1.0
    F = ((rr - rf) / df1) / (rf / df2)
    return F, float(_st.f.sf(F, df1, df2))


def granger_test(x, y, p=3, diff=True, surrogate=None, B=199, rng=None, Z=None):
    """返回 (F, p 值)。surrogate='shift' 时用环移 x 构造零分布（保留 x 的自相关）。"""
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if diff:
        x, y = np.diff(x), np.diff(y)
        Z = [np.diff(np.asarray(z, float)) for z in Z] if Z is not None else None
    F, pv = granger_F(x, y, p, Z)
    if surrogate is None:
        return F, pv
    rng = rng if rng is not None else np.random.default_rng(0)
    g = GENERATORS[surrogate]
    cnt = sum(granger_F(g(x, rng), y, p, Z)[0] >= F for _ in range(B))
    return F, (1 + cnt) / (1 + B)
