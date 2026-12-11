"""E8：Siren Lens 模拟微服务集（14 天、1 分钟、61 指标、20 起已知根因故障、26 次发布其中 25 次无害）上的端到端评估。
数据：/mnt/project-files/siren-lens/sim/（X.npy + meta.json，主线线程生成）。可用 SIREN_LENS_SIM 覆盖路径。
真值：延迟沿调用图自下而上同分钟内叠加（callee → caller），共同驱动为 gateway.rps（负载）。"""
import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_sys.path.insert(0, _os.path.join(_HERE, "..")); _sys.path.insert(0, _HERE)
RESULTS = _os.environ.get("SIREN_VERIFY_RESULTS", _os.path.join(_HERE, "..", "results"))
SIM = _os.environ.get("SIREN_LENS_SIM", "/mnt/project-files/siren-lens/sim")
import json, itertools, time
import numpy as np
from scipy.stats import rankdata
from siren_verify import verify_batch
from siren_verify.api import intervention_check
from siren_verify.stats import r_pvalue, pearson
from siren_verify.multiple import bh

X = np.load(f"{SIM}/X.npy").astype(float)
meta = json.load(open(f"{SIM}/meta.json"))
names = meta["names"]
idx = {n: i for i, n in enumerate(names)}
G = meta["graph"]
svcs = [s for s in G if f"{s}.p99_ms" in idx]


def descendants(s):
    out, st = set(), list(G.get(s, []))
    while st:
        c = st.pop()
        if c not in out:
            out.add(c); st += G.get(c, [])
    return out


related = {frozenset((a, b)) for a in svcs for b in descendants(a) if b in svcs}
direct = {frozenset((a, b)) for a in svcs for b in G[a] if b in svcs}
res = {"services": len(svcs), "pairs": len(svcs) * (len(svcs) - 1) // 2, "related_pairs": len(related), "direct_edges": len(direct)}

# A) 全时段：p99 两两，比较朴素检验与 verify_batch（period=1440，控制负载）
P = np.column_stack([X[:, idx[f"{s}.p99_ms"]] for s in svcs])
pairs = list(itertools.combinations(range(len(svcs)), 2))
lab = np.array([frozenset((svcs[i], svcs[j])) in related for i, j in pairs])
naive_p = np.array([r_pvalue(pearson(P[:, i], P[:, j]), len(P)) for i, j in pairs])
rej = bh(naive_p) < 0.05
res["naive_levels_BH"] = {"reported": int(rej.sum()), "true_related": int((rej & lab).sum()), "unrelated_reported": int((rej & ~lab).sum())}
print("naive", res["naive_levels_BH"], flush=True)

t = time.perf_counter()
out = verify_batch(P, svcs, max_lag=5, period=1440, controls={"traffic": X[:, idx["gateway.rps"]]}, B=99)
res["verify_batch_seconds"] = time.perf_counter() - t
rows = []
for r in out:
    rel = frozenset((r["x"], r["y"])) in related
    rows.append(dict(x=r["x"], y=r["y"], related=rel, direct=frozenset((r["x"], r["y"])) in direct, level=r["level"],
                     lag=r["lag"], effect=r["effect"], q=r["q"], blocked_by=r["blocked_by"], all=r["blocked_by_all"]))
for L in (1, 2, 3):
    sel = [r for r in rows if r["level"] >= L]
    res[f"verify_L{L}+"] = {"reported": len(sel), "true_related": sum(r["related"] for r in sel),
                            "unrelated_reported": sum(not r["related"] for r in sel)}
from collections import Counter
res["blocked_by_related"] = dict(Counter(r["blocked_by"] for r in rows if r["related"]))
res["blocked_by_unrelated"] = dict(Counter(r["blocked_by"] for r in rows if not r["related"]))
res["lag_of_related_L1plus"] = dict(Counter(r["lag"] for r in rows if r["related"] and r["level"] >= 1))
print(json.dumps({k: v for k, v in res.items()}, ensure_ascii=False), flush=True)

# B) 发布事件研究：每次发布单独检验该服务 p99 与 error_rate 的响应（安慰剂时刻对照）
rng = np.random.default_rng(0)
dep = []
for d in meta["deploys"]:
    s = d["svc"]
    ps = []
    for m in ("p99_ms", "error_rate"):
        k = f"{s}.{m}"
        if k in idx:
            ps.append(intervention_check(np.diff(X[:, idx[k]]), [d["at"]], 0, rng, w=10)[1])
    p = min(ps) * len(ps) if ps else 1.0
    dep.append(dict(svc=s, at=d["at"], benign=bool(d.get("benign")), p=min(1.0, p)))
b = [x for x in dep if x["benign"]]
nb = [x for x in dep if not x["benign"]]
res["deploys"] = {"benign": len(b), "benign_false_confirm": sum(x["p"] < 0.05 for x in b),
                  "bad": len(nb), "bad_confirmed": sum(x["p"] < 0.05 for x in nb), "bad_p": [x["p"] for x in nb]}
print(res["deploys"], flush=True)
# C) 故障窗口：每起故障 [s-180, e+180]，同样的 verify_batch。真值 = 根因服务及其所有上游调用方之间的配对。
callers = {s: [a for a in G if s in G[a]] for s in G}


def ancestors(s):
    o, st = set(), list(callers[s])
    while st:
        c = st.pop()
        if c not in o:
            o.add(c); st += callers[c]
    return o


win = dict(aff_pairs=0, aff_L1=0, aff_L2=0, aff_L3=0, other_pairs=0, other_L1=0, other_L2=0, other_L3=0)
win_rows = []
for f in meta["faults"]:
    a, b = max(0, f["s"] - 180), min(len(X), f["e"] + 180)
    aff = {f["svc"]} | ancestors(f["svc"])
    o = verify_batch(P[a:b], svcs, max_lag=5, controls={"traffic": X[a:b, idx["gateway.rps"]]}, B=49, panel_factor=False)
    for r in o:
        k = "aff" if (r["x"] in aff and r["y"] in aff) else "other"
        win[k + "_pairs"] += 1
        for L in (1, 2, 3):
            win[f"{k}_L{L}"] += r["level"] >= L
        if r["level"] >= 1:
            win_rows.append(dict(fault=f["kind"], root=f["svc"], x=r["x"], y=r["y"], level=r["level"], lag=r["lag"], blocked_by=r["blocked_by"], affected=k == "aff"))
res["fault_windows"] = win
print(win, flush=True)
json.dump(dict(summary=res, pairs=rows, deploys=dep, fault_window_findings=win_rows), open(_os.path.join(RESULTS, "e8.json"), "w"), indent=1, ensure_ascii=False, default=str)
