"""替代数据（surrogate）生成器：保留单条序列的某些性质、打断两条序列之间的关系。
- circular_shift：保留全部单变量结构（趋势除外的自相关、季节性、分布），只打乱对齐。最便宜，O(n)。
- block_bootstrap：平稳块自助，保留块内自相关。
- phase_randomize：保留功率谱（线性自相关），分布变成高斯。
- iaaft：同时保留功率谱与边缘分布，O(n log n · iters)，最贵但对"重尾 + 自相关"最诚实。
"""
import numpy as np


def circular_shift(x, rng, min_shift=None):
    n = len(x)
    m = min_shift if min_shift is not None else max(1, n // 10)
    k = rng.integers(m, n - m + 1) if n > 2 * m else rng.integers(1, n)
    return np.roll(x, k)


def block_bootstrap(x, rng, mean_block=None):
    n = len(x)
    L = mean_block or max(2, int(round(n ** (1 / 3) * 2)))
    out = np.empty(n)
    i = 0
    while i < n:
        s = rng.integers(0, n)
        l = min(rng.geometric(1.0 / L), n - i)
        idx = (s + np.arange(l)) % n
        out[i: i + l] = x[idx]
        i += l
    return out


def phase_randomize(x, rng):
    n = len(x)
    f = np.fft.rfft(x - x.mean())
    ph = rng.uniform(0, 2 * np.pi, len(f))
    ph[0] = 0
    if n % 2 == 0:
        ph[-1] = 0
    return np.fft.irfft(np.abs(f) * np.exp(1j * ph), n) + x.mean()


def iaaft(x, rng, iters=50):
    x = np.asarray(x, float)
    n = len(x)
    amp = np.abs(np.fft.rfft(x))
    sorted_x = np.sort(x)
    s = rng.permutation(x)
    for _ in range(iters):
        f = np.fft.rfft(s)
        s = np.fft.irfft(amp * np.exp(1j * np.angle(f)), n)
        ranks = np.argsort(np.argsort(s))
        s_new = sorted_x[ranks]
        if np.array_equal(s_new, s):
            break
        s = s_new
    return s


GENERATORS = {
    "shift": circular_shift,
    "block": block_bootstrap,
    "phase": phase_randomize,
    "iaaft": iaaft,
}
