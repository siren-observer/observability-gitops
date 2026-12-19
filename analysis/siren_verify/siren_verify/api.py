"""面向 Siren Lens 的纯函数入口。不做 IO，只吃 numpy 数组，返回可序列化 dict。

    verify_pair(x, y, max_lag=6, period=None, controls=None, events=None) -> dict
    verify_batch(X, names, max_lag=6, period=None, controls=None, events=None, alpha=0.05) -> list[dict]

blocked_by 是固定枚举（见 BLOCKERS），页面可直接映射成中文解释。
"""
import numpy as np
from .stats import pearson, effective_n, lagged_pair
from .surrogates import circular_shift
from .granger import granger_F
from .multiple import bh
from .commonmode import partial_corr, pc1

BLOCKERS = {
    "low_n_eff": "有效样本量太小（强自相关/趋势），任何相关都不可信",
    "not_significant": "与自相关匹配的替代检验 + 多重检验校正后不显著",
    "spike_driven": "相关只由少数几个尖峰撑起，去掉后消失",
    "shared_daily_cycle": "只是两边都有同一个日/周周期，去掉周期后不相关",
    "not_replicated": "前后两半时间段没有各自复现（符号或滞后不一致）",
    "common_mode": "控制面板共同因素（第一主成分/给定驱动）后消失：更像共同驱动",
    "collection_artifact": "控制采集元指标（抓取目标数、覆盖率、up）后消失：更像测量假象",
    "no_direction": "条件 Granger 两个方向都不成立或都成立，或最强相关在同一采样点（传播比采样间隔快），无法判定谁先",
    "direction_conflict": "相关的最佳滞后方向与 Granger 方向相反",
    "no_intervention_evidence": "没有可用的变更/发布/注入事件来做干预验证",
    "intervention_not_confirmed": "在 x 的干预事件后，y 没有出现超出安慰剂时间点的响应",
}

LEVEL_LABEL = {0: "L0 巧合候选", 1: "L1 稳健关联", 2: "L2 可复现关联", 3: "L3 有方向的预测关系", 4: "L4 干预验证"}


def _fourier_resid(v, period, K=2):
    t = np.arange(len(v))
    cols = [np.ones(len(v)), t / len(v)]
    for k in range(1, K + 1):
        cols += [np.sin(2 * np.pi * k * t / period), np.cos(2 * np.pi * k * t / period)]
    A = np.column_stack(cols)
    return v - A @ np.linalg.lstsq(A, v, rcond=None)[0], A


def _deseason(v, period):
    """周期足够多（≥4 个）时按相位中位数去季节；否则用 2 阶傅里叶回归（参数少，不吃掉噪声）。"""
    v = np.asarray(v, float)
    if period is None or period < 2 or len(v) < 2 * period:
        return v
    if len(v) >= 4 * period:
        ph = np.arange(len(v)) % period
        prof = np.array([np.median(v[ph == k]) for k in range(period)])
        return v - prof[ph]
    return _fourier_resid(v, period)[0]


def _scan(x, y, max_lag, rng, B, controls=None):
    """差分后（可选控制变量回归掉）在 ±max_lag 上取最强相关。零分布 = 环移替代下"扫完所有滞后的最大 |r|"，
    尾部用 Gumbel 外推（E1c：n=1000、±6 滞后时 α=0.05/0.01 的实际假阳性 3%/0.3%）。"""
    from .tests import _surrogate_gumbel
    if controls is not None and len(controls):
        x = _resid(x, controls)
        y = _resid(y, controls)
    r, l, p = _surrogate_gumbel(x, y, max_lag, B, rng)
    return float(r), int(l), float(p)


def _resid(v, C):
    A = np.column_stack([np.ones(len(v))] + list(C))
    return v - A @ np.linalg.lstsq(A, v, rcond=None)[0]


def _winsor(v, q=0.01):
    lo, hi = np.quantile(v, [q, 1 - q])
    return np.clip(v, lo, hi)


def intervention_check(dy, events, lag, rng, w=3, n_placebo=999):
    """事件研究（输入 y 的差分）：x 的干预时刻 e（发布/注入/变更）之后 [e, e+lag+w) 内 y 的累计变化，
    减去之前同长度窗口的累计变化；对比随机安慰剂时刻。统计量 = |各事件有符号效应的均值|
    （同类干预应同向起作用；取绝对值的均值会被随机游走噪声淹没）。返回 (以 sd(dy) 为单位的效应, p)。"""
    dy = np.asarray(dy, float)
    n = len(dy)
    L = max(0, lag) + w

    def eff(ts):
        out = [dy[e:e + L].sum() - dy[e - L:e].sum() for e in ts if e - L >= 0 and e + L <= n]
        return abs(np.mean(out)) if out else np.nan

    events = [int(e) for e in events]
    obs = eff(events)
    if not np.isfinite(obs):
        return np.nan, 1.0
    k = len(events)
    null = np.array([eff(rng.integers(L, n - L, k)) for _ in range(n_placebo)])
    null = null[np.isfinite(null)]
    return float(obs / (dy.std() + 1e-12)), float((1 + np.sum(null >= obs)) / (1 + len(null)))


def verify_pair(x, y, max_lag=6, period=None, controls=None, events=None, alpha=0.05,
                B=99, seed=0, _q=None, _panel_factor=None):
    """controls: {"coverage": 数组, "traffic": 数组, ...}，键名以 coverage/scrape/up 开头的按采集元指标处理，
    其余按共同驱动处理。events: x 的干预事件下标列表（发布、注入、配置变更）。"""
    rng = np.random.default_rng(seed)
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    n = len(x)
    out = {"n": n, "checks": {}, "blocked_by_all": []}
    blocked = out["blocked_by_all"]
    ck = out["checks"]

    # 先差分再去季节：对随机游走类指标，水平值去季节会把低频信号一起减掉
    dx, dy = _deseason(np.diff(x), period), _deseason(np.diff(y), period)
    n_eff = effective_n(dx, dy, "bartlett")
    out["n_eff"] = round(float(n_eff), 1)
    if n_eff < 30:
        blocked.append("low_n_eff")

    r, lag, p = _scan(dx, dy, max_lag, rng, B)
    q = p if _q is None else _q
    out.update(effect=round(r, 4), lag=lag, p=p, q=q,
               direction="x_leads" if lag > 0 else ("y_leads" if lag < 0 else "same_time"))
    sig = q < alpha
    if not sig:
        blocked.append("not_significant")

    if period:
        r_raw, _, p_raw = _scan(np.diff(x), np.diff(y), max_lag, rng, B)
        ck["raw_effect_with_cycle"] = round(r_raw, 4)
        if p_raw < alpha and not sig:
            blocked.append("shared_daily_cycle")

    # 尖峰稳健性：截尾 1% 后重测
    r_w, lag_w, p_w = _scan(_winsor(dx), _winsor(dy), max_lag, rng, B)
    ck["winsorized_effect"] = round(r_w, 4)
    if sig and (p_w >= alpha or np.sign(r_w) != np.sign(r)):
        blocked.append("spike_driven")

    # 前后半段复现
    h = len(dx) // 2
    r1, l1, p1 = _scan(dx[:h], dy[:h], max_lag, rng, B)
    r2, l2, p2 = _scan(dx[h:], dy[h:], max_lag, rng, B)
    rep = p1 < alpha and p2 < alpha and np.sign(r1) == np.sign(r2) and abs(l1 - l2) <= 1
    ck["split_half"] = {"r1": round(r1, 4), "r2": round(r2, 4), "lag1": l1, "lag2": l2, "ok": bool(rep)}
    if sig and not rep:
        blocked.append("not_replicated")

    # 共模 / 采集假象
    ctrl = dict(controls or {})
    if _panel_factor is not None:
        ctrl["_panel_pc1"] = _panel_factor
    for name, c in ctrl.items():
        c = _deseason(np.diff(np.asarray(c, float)), period)
        rc, _, pc = _scan(dx, dy, max_lag, rng, B, controls=[c])
        ck[f"controlled_{name}"] = {"effect": round(rc, 4), "p": pc}
        # 控制后变号也算被解释掉：原相关的方向来自共同因素，剩下的是另一种关系
        if sig and (pc >= alpha or abs(rc) < 0.5 * abs(r) or np.sign(rc) != np.sign(r)):
            kind = "collection_artifact" if name.lower().startswith(("coverage", "scrape", "up", "series_count")) else "common_mode"
            if kind not in blocked:
                blocked.append(kind)

    # 方向：条件 Granger（控制变量一并放入条件集）
    Z = [_deseason(np.diff(np.asarray(c, float)), period) for c in ctrl.values()] or None
    p_order = max(1, min(max_lag, 6))
    _, p_xy = granger_F(dx, dy, p_order, Z)
    _, p_yx = granger_F(dy, dx, p_order, Z)
    ck["granger"] = {"x_to_y_p": p_xy, "y_to_x_p": p_yx}
    gdir = "x_to_y" if (p_xy < alpha <= p_yx) else ("y_to_x" if (p_yx < alpha <= p_xy) else None)
    ck["granger"]["direction"] = gdir
    if gdir is None or lag == 0:
        # 最强相关在同一采样点：传播比采样间隔快，先后不可见，Granger 的单向结论不可信（E5b/E8）
        blocked.append("no_direction")
    elif (gdir == "x_to_y" and lag < 0) or (gdir == "y_to_x" and lag > 0):
        blocked.append("direction_conflict")

    # 干预
    if not events:
        blocked.append("no_intervention_evidence")
    else:
        # 事件属于 x（例如 x 所在服务的发布）；看 y 是否响应
        eff, pe = intervention_check(np.diff(y), events, max(0, lag), rng)
        ck["intervention"] = {"effect": eff, "p": pe, "events": len(events)}
        if pe >= alpha:
            blocked.append("intervention_not_confirmed")

    gate = [
        (1, {"low_n_eff", "not_significant", "spike_driven", "shared_daily_cycle"}),
        (2, {"not_replicated", "common_mode", "collection_artifact"}),
        (3, {"no_direction", "direction_conflict"}),
        (4, {"no_intervention_evidence", "intervention_not_confirmed"}),
    ]
    priority = ["low_n_eff", "shared_daily_cycle", "spike_driven", "not_significant",
                "collection_artifact", "common_mode", "not_replicated",
                "direction_conflict", "no_direction", "intervention_not_confirmed", "no_intervention_evidence"]
    blocked.sort(key=priority.index)
    level, first = 0, None
    for lv, stops in gate:
        hit = [b for b in blocked if b in stops]
        if hit:
            first = hit[0]
            break
        level = lv
    out["level"] = level
    out["label"] = LEVEL_LABEL[level]
    out["blocked_by"] = first
    out["blocked_reason"] = BLOCKERS.get(first)
    return out


def verify_batch(X, names, max_lag=6, period=None, controls=None, events=None, alpha=0.05,
                 B=99, seed=0, panel_factor=True):
    """X: (T, k) 一个事件窗口里 top-k 指标。两两检验、统一 BH，再逐对补齐其余检查。
    events: {指标名: [事件下标]}。panel_factor=True 时把面板第一主成分作为共同因素对照（k≥5 才启用）。"""
    X = np.asarray(X, float)
    k = X.shape[1]
    D = np.column_stack([_deseason(np.diff(X[:, j]), period) for j in range(k)])
    rng = np.random.default_rng(seed)
    pairs = [(i, j) for i in range(k) for j in range(i + 1, k)]
    ps = [_scan(D[:, i], D[:, j], max_lag, rng, B)[2] for i, j in pairs]
    qs = bh(np.array(ps)) if pairs else []
    f = None
    if panel_factor and k >= 5:
        f = np.r_[0.0, np.cumsum(pc1(D))]  # 回到水平尺度，verify_pair 内部会再差分
    out = []
    for (i, j), q in zip(pairs, qs):
        ev = (events or {}).get(names[i])
        res = verify_pair(X[:, i], X[:, j], max_lag, period, controls, ev, alpha, B, seed + i * k + j,
                          _q=float(q), _panel_factor=f)
        res.update(x=names[i], y=names[j])
        out.append(res)
    out.sort(key=lambda r: (-r["level"], r["q"]))
    return out
