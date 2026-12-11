"""共模 / 测量假象检测。很多序列"同时变化"首先要怀疑：采集器、抓取覆盖、标签重写、
时钟、单位或聚合口径变了，而不是业务真的同时出事。"""
import numpy as np
from .stats import _z


def cochange_test(change_idx, n, bucket=1, B=999, rng=None):
    """change_idx: {series: [变点下标...]}。统计同一时间桶里发生变点的序列数的最大值，
    零分布：每条序列的变点独立环移（保留各自的变点数量与间隔）。
    返回 (最热桶起点, 序列数, p 值, 该桶里的序列名)。"""
    rng = rng if rng is not None else np.random.default_rng(0)
    names = list(change_idx)
    nb = int(np.ceil(n / bucket))

    def counts(idx_lists):
        c = np.zeros(nb, int)
        for ix in idx_lists:
            b = np.unique(np.asarray(ix, int) // bucket)
            c[b[(b >= 0) & (b < nb)]] += 1
        return c

    obs = counts([change_idx[k] for k in names])
    T = obs.max()
    hot = int(obs.argmax())
    cnt = 0
    for _ in range(B):
        sh = [(np.asarray(change_idx[k], int) + rng.integers(0, n)) % n for k in names]
        cnt += counts(sh).max() >= T
    members = [k for k in names if np.any(np.asarray(change_idx[k], int) // bucket == hot)]
    return hot * bucket, int(T), (1 + cnt) / (1 + B), members


def step_sizes(X, t0, w):
    """X: (T, N)。每列在 t0 前后各 w 点的中位数跳变，以前段 MAD 归一。"""
    a, b = X[max(0, t0 - w): t0], X[t0: t0 + w]
    mad = np.median(np.abs(a - np.median(a, 0)), 0) * 1.4826 + 1e-12
    return (np.median(b, 0) - np.median(a, 0)) / mad


def common_factor_share(X, t0=None, w=None):
    """第一主成分方差占比；若给 t0，再返回在 t0 处 |跳变|>3 的序列比例。"""
    Z = np.apply_along_axis(_z, 0, np.asarray(X, float))
    s = np.linalg.svd(Z - Z.mean(0), compute_uv=False)
    share = float(s[0] ** 2 / np.sum(s ** 2))
    if t0 is None:
        return share, None
    st = step_sizes(np.asarray(X, float), t0, w or 12)
    return share, float(np.mean(np.abs(st) > 3))


def partial_corr(x, y, Z):
    """控制 Z（列表或矩阵）后的偏相关。Z 可以是共同驱动、采集元指标（scrape 数、up 数）或面板第一主成分。"""
    x, y = np.asarray(x, float), np.asarray(y, float)
    Z = np.column_stack([np.ones(len(x))] + [np.asarray(z, float) for z in (Z if isinstance(Z, (list, tuple)) else Z.T)])
    rx = x - Z @ np.linalg.lstsq(Z, x, rcond=None)[0]
    ry = y - Z @ np.linalg.lstsq(Z, y, rcond=None)[0]
    return float(np.mean(_z(rx) * _z(ry)))


def pc1(X):
    Z = np.apply_along_axis(_z, 0, np.asarray(X, float))
    u, s, vt = np.linalg.svd(Z - Z.mean(0), full_matrices=False)
    return u[:, 0] * s[0]
