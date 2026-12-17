"""证据等级：把"相关"翻译成"我们有多确定、确定的是什么"。"""
import numpy as np
from .stats import pearson


LEVELS = {
    0: "L0 巧合候选：只有原始相关系数，未经与自相关匹配的检验",
    1: "L1 稳健关联：替代数据检验通过且经多重检验校正（q<α），差分后仍成立",
    2: "L2 可复现关联：前后两半样本独立复现、同号同滞后，且控制共模/采集元指标后不消失",
    3: "L3 有方向的预测关系：条件 Granger/PCMCI 在控制其它候选后仍成立，滞后方向与拓扑一致",
    4: "L4 干预验证：自然实验（变更/发布/故障注入）或主动注入下，预测的响应出现且反事实对照没有",
}


def split_half_replicates(x, y, test, alpha=0.05, **kw):
    """前后半段各自检验：两段都显著且同号、最佳滞后相同（或相差≤1）才算复现。"""
    n = len(x)
    h = n // 2
    r1, l1, p1 = test(x[:h], y[:h], **kw)
    r2, l2, p2 = test(x[h:], y[h:], **kw)
    ok = p1 < alpha and p2 < alpha and np.sign(r1) == np.sign(r2) and abs(l1 - l2) <= 1
    return bool(ok), dict(r1=r1, r2=r2, p1=p1, p2=p2, lag1=l1, lag2=l2)


def grade(q=None, diff_ok=None, replicated=None, survives_common_mode=None,
          conditional_directional=None, topology_consistent=None, intervention_confirmed=None):
    """逐级晋升；任一级缺证据就停在上一级，并说明卡在哪一步。"""
    steps = [
        (1, q is not None and q < 0.05 and bool(diff_ok), "替代检验+FDR 或差分检验未通过"),
        (2, bool(replicated) and bool(survives_common_mode), "未复现或被共模/采集假象解释"),
        (3, bool(conditional_directional) and topology_consistent is not False, "条件方向性检验未通过或与拓扑矛盾"),
        (4, bool(intervention_confirmed), "尚无干预/自然实验证据"),
    ]
    level, blocker = 0, None
    for lv, ok, why in steps:
        if ok:
            level = lv
        else:
            blocker = why
            break
    return {"level": level, "label": LEVELS[level], "blocked_by": blocker}
