"""多重检验校正。N 个指标两两配对、扫 L 个滞后 → m = N(N-1)/2·(2L+1) 次检验。"""
import numpy as np


def bonferroni(p):
    p = np.asarray(p, float)
    return np.minimum(1, p * len(p))


def holm(p):
    p = np.asarray(p, float)
    m = len(p)
    o = np.argsort(p)
    adj = np.maximum.accumulate((m - np.arange(m)) * p[o])
    out = np.empty(m)
    out[o] = np.minimum(1, adj)
    return out


def bh(p, c=1.0):
    """Benjamini-Hochberg q 值。c>1 用于 BY。"""
    p = np.asarray(p, float)
    m = len(p)
    o = np.argsort(p)
    q = p[o] * m * c / np.arange(1, m + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    out = np.empty(m)
    out[o] = np.minimum(1, q)
    return out


def by(p):
    """Benjamini-Yekutieli：任意相关结构下仍控制 FDR，代价是乘 ln(m)+0.577。"""
    m = len(p)
    return bh(p, c=np.sum(1.0 / np.arange(1, m + 1)))


def storey_q(p, lam=0.5):
    p = np.asarray(p, float)
    pi0 = min(1.0, np.mean(p > lam) / (1 - lam))
    return np.minimum(1, bh(p) * pi0)
