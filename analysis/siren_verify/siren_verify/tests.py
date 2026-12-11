"""相关性显著性检验：同一个统计量，不同的零分布。核心问题永远是"零分布对不对"。"""
import numpy as np
from .stats import pearson, spearman, effective_n, r_pvalue, prewhiten, xcorr_max
from .surrogates import GENERATORS


def _analytic(x, y, max_lag, n_for_p, fn=pearson, lag_correct=True):
    r, l = xcorr_max(x, y, max_lag, fn)
    p = r_pvalue(r, n_for_p(x, y))
    m = 2 * max_lag + 1
    if lag_correct and m > 1:
        p = 1 - (1 - p) ** m  # Šidák：扫了 m 个滞后就要为 m 次检验付费
    return r, l, min(1.0, p)


def _surrogate(x, y, max_lag, gen, B, rng, fn=pearson):
    r, l = xcorr_max(x, y, max_lag, fn)
    T = abs(r)
    g = GENERATORS[gen]
    cnt = 0
    for _ in range(B):
        ys = g(y, rng)
        rs, _ = xcorr_max(x, ys, max_lag, fn)
        cnt += abs(rs) >= T
    return r, l, (1 + cnt) / (1 + B)


def _surrogate_gauss(x, y, max_lag, B, rng, fn=pearson):
    """小 B 估计零分布的尺度，再用正态尾部给出连续 p 值。
    规模化时必须这么做：纯置换 p 的最小值是 1/(B+1)，m 次检验做 Bonferroni 需要 B ≥ m/α。"""
    from scipy.stats import norm
    from .surrogates import circular_shift
    r, l = xcorr_max(x, y, max_lag, fn)
    null = np.array([fn(x, circular_shift(y, rng)) for _ in range(B)])
    sd = np.sqrt(np.mean(null ** 2)) + 1e-12
    p = 2 * norm.sf(abs(r) / sd)
    m = 2 * max_lag + 1
    if m > 1:
        p = 1 - (1 - p) ** m
    return r, l, float(min(1.0, p))


def _surrogate_gumbel(x, y, max_lag, B, rng, fn=pearson):
    """替代数据直接给出'扫完所有滞后后的最大 |r|'的零分布，再用 Gumbel（极值分布）拟合尾部，
    得到连续的小 p 值。比正态尾近似更诚实：自动包含滞后扫描和重尾的影响。"""
    from scipy.stats import gumbel_r
    from .surrogates import circular_shift
    r, l = xcorr_max(x, y, max_lag, fn)
    null = np.array([abs(xcorr_max(x, circular_shift(y, rng), max_lag, fn)[0]) for _ in range(B)])
    beta = null.std() * np.sqrt(6) / np.pi + 1e-12
    mu = null.mean() - 0.5772 * beta
    p_tail = float(gumbel_r.sf(abs(r), mu, beta))
    p_emp = (1 + np.sum(null >= abs(r))) / (1 + B)
    # 经验 p 足够大时用经验值；只在尾部外推
    return r, l, float(p_emp if p_emp > 10 / (B + 1) else min(p_tail, p_emp))


def corr_test(x, y, method="shift", max_lag=0, B=199, rng=None):
    """返回 (r, best_lag, p)。method 见 CORR_METHODS。"""
    rng = rng if rng is not None else np.random.default_rng(0)
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    if method == "naive":  # iid 假设 + 挑最好的滞后不付费（多数看板/脚本的默认做法）
        return _analytic(x, y, max_lag, lambda a, b: len(a), lag_correct=False)
    if method == "naive_lagfix":
        return _analytic(x, y, max_lag, lambda a, b: len(a))
    if method == "neff_lag1":  # ops-lens 当前做法（水平值 + lag-1 有效样本量）
        return _analytic(x, y, max_lag, lambda a, b: effective_n(a, b, "lag1"))
    if method == "neff_bartlett":
        return _analytic(x, y, max_lag, lambda a, b: effective_n(a, b, "bartlett"))
    if method == "diff":
        dx, dy = np.diff(x), np.diff(y)
        return _analytic(dx, dy, max_lag, lambda a, b: len(a))
    if method == "diff_neff":
        dx, dy = np.diff(x), np.diff(y)
        return _analytic(dx, dy, max_lag, lambda a, b: effective_n(a, b, "bartlett"))
    if method == "prewhiten":
        dx, dy = np.diff(x), np.diff(y)
        wx, wy, _ = prewhiten(dx, dy)
        return _analytic(wx, wy, max_lag, lambda a, b: len(a))
    if method in ("shift_gauss", "diff_shift_gauss"):
        if method.startswith("diff_"):
            x, y = np.diff(x), np.diff(y)
        return _surrogate_gauss(x, y, max_lag, B, rng)
    if method in ("shift_gumbel", "diff_shift_gumbel"):
        if method.startswith("diff_"):
            x, y = np.diff(x), np.diff(y)
        return _surrogate_gumbel(x, y, max_lag, B, rng)
    if method in ("shift", "block", "phase", "iaaft"):
        return _surrogate(x, y, max_lag, method, B, rng)
    if method.startswith("diff_") and method[5:] in GENERATORS:
        return _surrogate(np.diff(x), np.diff(y), max_lag, method[5:], B, rng)
    raise ValueError(method)


CORR_METHODS = ["naive", "naive_lagfix", "neff_lag1", "neff_bartlett", "diff", "diff_neff",
                "prewhiten", "shift", "block", "iaaft", "diff_shift", "diff_iaaft",
                "shift_gauss", "diff_shift_gauss", "shift_gumbel", "diff_shift_gumbel"]
