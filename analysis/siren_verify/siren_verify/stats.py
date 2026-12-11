import numpy as np
from scipy import stats as _st


def _z(a):
    a = np.asarray(a, float)
    s = a.std()
    return (a - a.mean()) / s if s > 0 else a * 0.0


def pearson(x, y):
    x, y = _z(x), _z(y)
    return float(np.mean(x * y))


def spearman(x, y):
    return pearson(_st.rankdata(x), _st.rankdata(y))


def acf(x, nlags):
    x = _z(x)
    n = len(x)
    f = np.fft.rfft(x, 2 * n)
    r = np.fft.irfft(f * np.conj(f))[: nlags + 1] / n
    return r / r[0] if r[0] > 0 else r


def effective_n(x, y, method="bartlett", max_lag=None):
    """有效样本量。lag1: n(1-r1r1')/(1+r1r1')（ops-lens 现在用的近似）。
    bartlett: n / (1 + 2 Σ_k (1-k/n) ρx(k)ρy(k))，截断到 max_lag（默认 n/4）。
    强趋势序列 ρ(k)≈1 时 n_eff→很小，这正是该有的结果。"""
    n = len(x)
    if method == "lag1":
        a, b = acf(x, 1)[1], acf(y, 1)[1]
        return max(3.0, n * (1 - a * b) / (1 + a * b))
    L = max_lag or max(1, n // 4)
    ax, ay = acf(x, L), acf(y, L)
    k = np.arange(1, L + 1)
    s = 1 + 2 * np.sum((1 - k / n) * ax[1:] * ay[1:])
    return float(np.clip(n / max(s, 1e-9), 3.0, n))


def r_pvalue(r, n):
    n = max(n, 3.0)
    r = float(np.clip(r, -0.999999, 0.999999))
    t = r * np.sqrt((n - 2) / (1 - r * r))
    return float(2 * _st.t.sf(abs(t), n - 2))


def ar_fit(x, max_p=12):
    """AIC 选阶的 AR(p) 最小二乘拟合，返回系数（含截距）与阶数。"""
    x = np.asarray(x, float)
    n = len(x)
    best = (np.inf, 0, np.array([x.mean()]))
    for p in range(0, max_p + 1):
        if n - p < 3 * (p + 2):
            break
        Y = x[p:]
        X = np.column_stack([np.ones(n - p)] + [x[p - k: n - k] for k in range(1, p + 1)])
        beta, *_ = np.linalg.lstsq(X, Y, rcond=None)
        rss = np.sum((Y - X @ beta) ** 2)
        aic = (n - p) * np.log(rss / (n - p) + 1e-300) + 2 * (p + 1)
        if aic < best[0]:
            best = (aic, p, beta)
    return best[1], best[2]


def ar_apply(x, p, beta):
    x = np.asarray(x, float)
    n = len(x)
    X = np.column_stack([np.ones(n - p)] + [x[p - k: n - k] for k in range(1, p + 1)])
    return x[p:] - X @ beta


def prewhiten(x, y, max_p=12):
    """Box-Jenkins 预白化：用 x 的 AR 模型同时过滤 x 和 y。过滤后 x 近似白噪声，
    此时互相关的 iid 方差 1/n 才成立。"""
    p, beta = ar_fit(x, max_p)
    return ar_apply(x, p, beta), ar_apply(y, p, beta), p


def lagged_pair(x, y, lag):
    """lag>0 表示 x 领先 y：比较 x[t] 与 y[t+lag]。"""
    if lag > 0:
        return x[:-lag], y[lag:]
    if lag < 0:
        return x[-lag:], y[:lag]
    return x, y


def xcorr_max(x, y, max_lag=0, fn=pearson):
    best_r, best_l = 0.0, 0
    for l in range(-max_lag, max_lag + 1):
        a, b = lagged_pair(x, y, l)
        r = fn(a, b)
        if abs(r) > abs(best_r):
            best_r, best_l = r, l
    return best_r, best_l
