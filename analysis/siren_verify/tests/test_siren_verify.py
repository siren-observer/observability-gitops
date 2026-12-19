"""快速自检：在已知真值的合成数据上，检验方法的校准与检出。运行：python -m pytest -q tests"""
import numpy as np
import pytest
from siren_verify import (corr_test, bh, by, bonferroni, granger_test, te_test, cochange_test,
                          partial_corr, effective_n, grade, split_half_replicates)


def rw(n, rng):
    return np.cumsum(rng.standard_normal(n))


def test_random_walks_fool_naive_but_not_surrogate():
    rng = np.random.default_rng(1)
    naive, sur = 0, 0
    for i in range(40):
        x, y = rw(300, rng), rw(300, rng)
        naive += corr_test(x, y, "naive")[2] < 0.05
        sur += corr_test(x, y, "diff_shift", B=99, rng=rng)[2] < 0.05
    assert naive >= 20          # 独立随机游走：朴素检验大面积误报
    assert sur <= 6             # 差分+环移替代：接近名义 5%


def test_true_lagged_coupling_found_at_right_lag():
    rng = np.random.default_rng(2)
    x = rw(800, rng)
    y = rw(800, rng)
    y[3:] += 0.6 * x[:-3]
    r, lag, p = corr_test(x, y, "diff_shift_gauss", max_lag=6, B=99, rng=rng)
    assert p < 1e-3 and lag == 3 and r > 0


def test_effective_n_shrinks_for_trends():
    t = np.arange(500.0)
    rng = np.random.default_rng(3)
    assert effective_n(t + rng.standard_normal(500), t + rng.standard_normal(500)) < 50
    assert effective_n(rng.standard_normal(500), rng.standard_normal(500)) > 300


def test_fdr_adjustments_monotone_and_ordered():
    p = np.array([0.001, 0.01, 0.02, 0.04, 0.5])
    assert np.all(bonferroni(p) >= bh(p) - 1e-12)
    assert np.all(by(p) >= bh(p) - 1e-12)
    assert np.all(bh(p) >= p - 1e-12)


def test_granger_direction():
    rng = np.random.default_rng(4)
    n = 1500
    x = rng.standard_normal(n)
    y = np.zeros(n)
    for t in range(2, n):
        y[t] = 0.3 * y[t - 1] + 0.5 * x[t - 2] + rng.standard_normal()
    assert granger_test(x, y, p=3, diff=False)[1] < 1e-6
    assert granger_test(y, x, p=3, diff=False)[1] > 0.01


def test_transfer_entropy_nonlinear():
    rng = np.random.default_rng(5)
    n = 3000
    x = rng.standard_normal(n)
    y = np.r_[0, np.abs(x[:-1])] + 0.3 * rng.standard_normal(n)  # 纯非线性：线性相关≈0
    assert abs(np.corrcoef(x[:-1], y[1:])[0, 1]) < 0.1
    assert te_test(x, y, bins=3, diff=False, B=99, rng=rng)[1] < 0.05


def test_cochange_flags_simultaneous_shift():
    rng = np.random.default_rng(6)
    cps = {f"db{i}": list(rng.choice(1000, 3, replace=False)) for i in range(30)}
    for i in range(17):
        cps[f"db{i}"].append(600)
    t0, cnt, p, members = cochange_test(cps, 1000, bucket=12, B=499, rng=rng)
    assert t0 <= 600 < t0 + 12 and cnt >= 17 and p < 0.01


def test_partial_corr_removes_common_driver():
    rng = np.random.default_rng(7)
    z = rng.standard_normal(2000)
    x = z + 0.5 * rng.standard_normal(2000)
    y = z + 0.5 * rng.standard_normal(2000)
    assert np.corrcoef(x, y)[0, 1] > 0.7
    assert abs(partial_corr(x, y, [z])) < 0.08


def test_grade_ladder():
    assert grade()["level"] == 0
    g = grade(q=0.01, diff_ok=True, replicated=True, survives_common_mode=False)
    assert g["level"] == 1 and "共模" in g["blocked_by"]
    assert grade(q=0.01, diff_ok=True, replicated=True, survives_common_mode=True,
                 conditional_directional=True, intervention_confirmed=True)["level"] == 4


def test_common_mode_catches_sign_flip():
    """共同驱动让 x、y 正相关，但两者之间还有一条负的直接耦合：控制驱动后相关变号，必须判 common_mode。"""
    from siren_verify.api import verify_pair
    rng = np.random.default_rng(3)
    n = 1500
    d = np.cumsum(rng.normal(size=n))
    e = rng.normal(size=n)
    x = d + np.cumsum(e)
    y = d - 0.6 * np.cumsum(e) + np.cumsum(0.3 * rng.normal(size=n))
    res = verify_pair(x, y, max_lag=2, controls={"driver": d}, B=199)
    assert res["checks"]["controlled_driver"]["effect"] < 0 < res["effect"]
    assert "common_mode" in res["blocked_by_all"]
