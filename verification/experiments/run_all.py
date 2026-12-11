"""Experiments behind the methodology document.

    python3 -I verification/experiments/run_all.py --nab DIR --smd DIR --out results/experiments.json

E1  NAB (Numenta Anomaly Benchmark, realKnownCause + realAWSCloudwatch):
    static thresholds with and without ``for`` vs EWMA z-score vs CUSUM,
    scored with NAB and with on-call metrics.
E2  SMD (Server Machine Dataset, OmniAnomaly KDD'19): 38 metrics per host.
    "One static rule per metric, OR-ed" vs Bonferroni-corrected vs one
    calibrated multivariate statistic: the multiple-testing tax.
E3  ``for`` under autocorrelation: the i.i.d. false-alarm formula vs reality.
E4  SLO burn-rate policies on simulated Poisson traffic: detection time,
    budget spent, reset time and false pages vs the closed forms; low-traffic
    breakdown.
E5  CUSUM average run length: simulation vs Siegmund's approximation.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from siren_verify import rules as R  # noqa: E402
from siren_verify import scoring as S  # noqa: E402
from siren_verify import theory as T  # noqa: E402

RNG = np.random.default_rng(20261211)
BASE = 0.0005  # healthy baseline: burning half the budget


# ---------------------------------------------------------------- E1 NAB

def load_nab(d: Path):
    windows = json.loads((d / "combined_windows.json").read_text())
    labels = json.loads((d / "combined_labels.json").read_text())
    files = []
    for f in sorted(d.glob("*.csv")):
        key = next(k for k in windows if k.endswith("/" + f.name))
        df = pd.read_csv(f, parse_dates=["timestamp"])
        t = np.array([ts.timestamp() for ts in df["timestamp"]], dtype=float)
        ws = []
        for a, b in windows[key]:
            ta, tb = pd.Timestamp(a).timestamp(), pd.Timestamp(b).timestamp()
            onset = [pd.Timestamp(x).timestamp() for x in labels[key]
                     if ta <= pd.Timestamp(x).timestamp() <= tb]
            ws.append(S.Incident(ta, tb, onset[0] if onset else None))
        files.append((key, t, df["value"].to_numpy(dtype=float), ws))
    return files


def nab_detectors(x: np.ndarray, prob: int, step: float):
    base = x[:prob]
    lo, hi = np.quantile(base, [0.001, 0.999])
    span = hi - lo
    static_cond = ((x > hi + 0.05 * span) | (x < lo - 0.05 * span)).astype(float)
    z = R.ewma_zscore(x, alpha=0.01, warmup=min(prob, 300))
    c = R.cusum(x, k=0.5, warmup=min(prob, 300))
    spec = lambda k: R.RuleSpec(step, k * step)  # noqa: E731
    return {
        "static p99.9 for=0": R.fire_state(static_cond, spec(0)),
        "static p99.9 for=10m": R.fire_state(static_cond, spec(2)),
        "static p99.9 for=30m": R.fire_state(static_cond, spec(6)),
        "EWMA |z|>4 for=0": R.fire_state(R.threshold(z, ">", 4), spec(0)),
        "EWMA |z|>4 for=10m": R.fire_state(R.threshold(z, ">", 4), spec(2)),
        "EWMA |z|>6 for=0": R.fire_state(R.threshold(z, ">", 6), spec(0)),
        "CUSUM h=8": R.fire_state(R.threshold(c, ">", 8), spec(0)),
        "CUSUM h=20": R.fire_state(R.threshold(c, ">", 20), spec(0)),
    }


def e1_nab(d: Path) -> dict:
    files = load_nab(d)
    agg: dict[str, dict] = {}
    for key, t, x, ws in files:
        prob = int(0.15 * len(x))
        dt = np.diff(t)
        step = float(np.median(dt[dt > 0]))
        for name, fire in nab_detectors(x, prob, step).items():
            a = agg.setdefault(name, {p: [] for p in S.NAB_PROFILES} | {"n_w": [], "ev": []})
            for p, prof in S.NAB_PROFILES.items():
                a[p].append(S.nab_raw(t, S.rising(fire), ws, prof, probation_end=t[prob]))
            a["n_w"].append(len(ws))
            a["ev"].append(S.event_score(t, fire, ws, ignore_before=t[prob]))
    out = []
    for name, a in agg.items():
        ev = a["ev"]
        inc = sum(e.incidents for e in ev)
        det = sum(e.detected for e in ev)
        al = sum(e.alerts for e in ev)
        tr = sum(e.true_alerts for e in ev)
        days = sum(e.days for e in ev)
        lat = [x for e in ev for x in e.latencies_s]
        out.append({
            "detector": name,
            **{f"nab_{p}": round(S.nab_normalised(a[p], a["n_w"], prof), 1)
               for p, prof in S.NAB_PROFILES.items()},
            "recall": round(det / inc, 3),
            "precision": round(tr / al, 3) if al else None,
            "false_alerts_per_day": round((al - tr) / days, 3),
            "median_latency_min": round(float(np.median(lat)) / 60, 1) if lat else None,
            "incidents": inc,
        })
    return {"files": len(files), "windows": sum(len(f[3]) for f in files),
            "days": round(sum((f[1][-1] - f[1][0]) / 86400 for f in files), 1),
            "detectors": sorted(out, key=lambda r: -r["nab_standard"])}


# ---------------------------------------------------------------- E2 SMD

def e2_smd(d: Path) -> dict:
    rows = []
    for f in sorted((d / "test").glob("*.txt")):
        X = np.loadtxt(f, delimiter=",")
        y = np.loadtxt(d / "test_label" / f.name).astype(int)
        n, m = X.shape
        t = np.arange(n) * 60.0
        prob = int(0.2 * n)
        # incidents = contiguous label runs
        dy = np.diff(np.concatenate([[0], y, [0]]))
        incs = [S.Incident(t[a], t[b - 1]) for a, b in zip(np.where(dy == 1)[0], np.where(dy == -1)[0])]
        base = X[:prob]
        med = np.median(base, axis=0)
        mad = np.median(np.abs(base - med), axis=0) * 1.4826
        sd = np.maximum(mad, np.maximum(base.std(axis=0), 1e-3))
        Z = np.abs(X - med) / sd
        live = base.std(axis=0) > 1e-6  # constant-in-probation metrics excluded
        m_live = int(live.sum())
        spec0 = R.RuleSpec(60, 0)
        spec5 = R.RuleSpec(60, 300)

        def per_metric(q):
            hi = np.quantile(base[:, live], q, axis=0)
            lo = np.quantile(base[:, live], 1 - q, axis=0)
            rng_ = np.maximum(hi - lo, 1e-6)
            return ((X[:, live] > hi + 0.05 * rng_) | (X[:, live] < lo - 0.05 * rng_)).any(axis=1).astype(float)

        stat_max = Z[:, live].max(axis=1)
        stat_l2 = np.sqrt((np.minimum(Z[:, live], 50) ** 2).mean(axis=1))
        thr_max = np.quantile(stat_max[:prob], 0.999)
        thr_l2 = np.quantile(stat_l2[:prob], 0.999)
        dets = {
            f"{m_live} static rules p99.9, OR": R.fire_state(per_metric(0.999), spec0),
            f"{m_live} static rules p99.9, OR, for=5m": R.fire_state(per_metric(0.999), spec5),
            f"{m_live} static rules Bonferroni, OR": R.fire_state(per_metric(1 - 0.001 / m_live), spec0),
            "1 multivariate max|z| (calibrated)": R.fire_state((stat_max > thr_max).astype(float), spec0),
            "1 multivariate RMS z (calibrated)": R.fire_state((stat_l2 > thr_l2).astype(float), spec0),
            "1 multivariate RMS z, for=5m": R.fire_state((stat_l2 > thr_l2).astype(float), spec5),
        }
        for name, fire in dets.items():
            ev = S.event_score(t, fire, incs, ignore_before=t[prob])
            rows.append({"machine": f.stem, "detector": name, "m": m_live, **{
                k: ev.summary()[k] for k in ("incidents", "detected", "alerts", "true_alerts",
                                              "false_alerts", "days")}, "lat": ev.latencies_s})
    df = pd.DataFrame(rows)
    df["detector_norm"] = df["detector"].str.replace(r"^\d+ static", "N static", regex=True)
    out = []
    for name, g in df.groupby("detector_norm", sort=False):
        lat = [x for l in g["lat"] for x in l]
        out.append({
            "detector": name,
            "recall": round(g.detected.sum() / g.incidents.sum(), 3),
            "precision": round(g.true_alerts.sum() / max(g.alerts.sum(), 1), 3),
            "false_alerts_per_day": round(g.false_alerts.sum() / g.days.sum(), 2),
            "median_latency_min": round(float(np.median(lat)) / 60, 1) if lat else None,
        })
    m_avg = float(df.m.mean())
    return {"machines": int(df.machine.nunique()), "metrics_per_host_live": round(m_avg, 1),
            "incidents": int(df.groupby("machine").incidents.first().sum()),
            "familywise_fp_prob_per_eval_iid": round(1 - (1 - 0.002) ** m_avg, 3),
            "detectors": out}


# ---------------------------------------------------------------- E3 for vs autocorrelation

def e3_for(files) -> dict:
    ks = [1, 2, 3, 6, 12]
    pred = {k: [] for k in ks}
    obs = {k: [] for k in ks}
    rho_all = []
    for key, t, x, ws in files:
        mask = np.ones(len(x), bool)
        for w in ws:
            mask &= ~((t >= w.start - 86400) & (t <= w.end + 86400))
        q = x[mask]
        if len(q) < 1000:
            continue
        b = (q > np.quantile(q, 0.95)).astype(int)
        p = b.mean()
        rho = np.corrcoef(b[:-1], b[1:])[0, 1]
        rho_all.append(rho)
        for k in ks:
            # episodes reaching run length k (rising edge of 'k consecutive')
            run = np.zeros(len(b), int)
            for i in range(len(b)):
                run[i] = run[i - 1] + 1 if b[i] and i else b[i]
            n_obs = int(((run == k)).sum())
            n_pred = len(b) * (1 - p) * p ** k
            obs[k].append(n_obs)
            pred[k].append(n_pred)
    return {
        "exceedance_quantile": 0.95,
        "series": len(rho_all),
        "median_lag1_autocorr_of_exceedance": round(float(np.median(rho_all)), 3),
        "rows": [{"for_samples": k - 1, "run_length": k,
                  "observed_episodes": int(sum(obs[k])),
                  "iid_predicted": round(float(sum(pred[k])), 1),
                  "observed_over_predicted": round(sum(obs[k]) / max(sum(pred[k]), 1e-9), 1)}
                 for k in ks],
    }


# ---------------------------------------------------------------- E4 burn rate

def e4_burn() -> dict:
    slo, eps = 0.999, 0.001
    step = 60.0
    days = 10
    n = int(days * 86400 / step)
    onset = int(7 * 86400 / step)
    t = np.arange(n) * step
    policies = {
        "static ratio>5% (5m) & rps>0.1, for 10m": None,
        "MWMBR page (14.4x 1h/5m, 6x 6h/30m)": R.GOOGLE_MWMBR,
        "MWMBR page+ticket (+3x 1d/2h, 1x 3d/6h)": R.GOOGLE_MWMBR + R.GOOGLE_MWMBR_TICKET,
        "single window 14.4x 1h (no short window)": (R.BurnWindow(3600, 3600, 14.4),),
    }

    def fire_for(pol, err, tot):
        if pol is None:
            e5, t5 = R.rolling_sum(err, 5), R.rolling_sum(tot, 5)
            ratio = np.where(t5 > 0, e5 / np.maximum(t5, 1), 0)
            cond = ((ratio > 0.05) & (t5 / 300 > 0.1)).astype(float)
            return R.fire_state(cond, R.RuleSpec(step, 600))
        return R.burn_rate_fire(err, tot, step, slo, pol)

    scenarios = [(0.003, 2 * 86400), (0.007, 4 * 3600), (0.02, 4 * 3600),
                 (0.1, 2 * 3600), (1.0, 3600)]
    trials = 20
    rows = []
    fp_lo, fp_hi = int(3 * 86400 / step), onset  # days 3..7: windows full, no fault
    for rps in (0.05, 0.5, 5, 50):
        lam = rps * step
        for pname, pol in policies.items():
            fps = []
            acc = {sc: {"det": [], "spent": [], "reset": []} for sc in scenarios}
            for _ in range(trials):
                tot = RNG.poisson(lam, n).astype(float)
                base_err = RNG.binomial(tot.astype(int), BASE).astype(float)
                fb = fire_for(pol, base_err, tot)
                fps.append(len(S.episodes(t[fp_lo:fp_hi], fb[fp_lo:fp_hi])) * 30 / ((fp_hi - fp_lo) * step / 86400))
                for sc in scenarios:
                    e, dur = sc
                    err = base_err.copy()
                    sl = slice(onset, onset + int(dur / step))
                    err[sl] = RNG.binomial(tot[sl].astype(int), e)
                    fire = fire_for(pol, err, tot)
                    after = np.where(fire[onset:onset + int(dur / step)])[0]
                    if len(after):
                        acc[sc]["det"].append(after[0] * step / 60)
                        acc[sc]["spent"].append(100 * err[onset:onset + after[0] + 1].sum()
                                                / (eps * lam * 30 * 86400 / step))
                        end = onset + int(dur / step)
                        off = np.where(~fire[end:])[0]
                        acc[sc]["reset"].append(off[0] * step / 60 if len(off) else np.nan)
            row = {"rps": rps, "policy": pname, "false_pages_per_30d": round(float(np.mean(fps)), 2),
                   "trials": trials, "faults": []}
            for sc in scenarios:
                e, dur = sc
                an = None
                if pol is not None:
                    cands = [T.burn_window_props(e, slo, w.long_s, w.short_s, w.burn, 30 * 86400, BASE)
                             for w in pol]
                    best = min(cands, key=lambda c: c.detect_s)
                    an = None if np.isinf(best.detect_s) else round(best.detect_s / 60, 1)
                d = acc[sc]
                med = lambda v: None if not v else round(float(np.nanmedian(v)), 1)  # noqa: E731
                row["faults"].append({
                    "error_ratio": e, "burn": round(e / eps, 1), "duration_h": dur / 3600,
                    "p_detect": round(len(d["det"]) / trials, 2),
                    "detect_min_median": med(d["det"]),
                    "analytic_detect_min": an,
                    "analytic_within_fault": None if an is None else an * 60 <= dur,
                    "budget_spent_pct_median": med(d["spent"]),
                    "reset_min_median": med(d["reset"]),
                })
            rows.append(row)
    theory = {
        "budget_per_page_pct": {"14.4x/1h": round(100 * 3600 * 14.4 / (30 * 86400), 2),
                                "6x/6h": round(100 * 6 * 3600 * 6 / (30 * 86400), 2),
                                "3x/1d": round(100 * 86400 * 3 / (30 * 86400), 2),
                                "1x/3d": round(100 * 3 * 86400 / (30 * 86400), 2)},
        "undetected_leak_days_page_only": T.undetected_leak_days(slo, [14.4, 6]),
        "undetected_leak_days_with_ticket": T.undetected_leak_days(slo, [14.4, 6, 3, 1]),
        "min_requests_for_one_error_to_exceed_14.4x_in_5m": round(1 / (14.4 * eps)),
    }
    return {"slo": slo, "rows": rows, "theory": theory}


# ---------------------------------------------------------------- E5 CUSUM ARL

def e5_cusum() -> dict:
    out = []
    for h, k, shift in [(4, 0.5, 0), (5, 0.5, 0), (5, 0.5, 1.0), (5, 0.5, 2.0), (8, 0.5, 0)]:
        runs = []
        for _ in range(300 if shift == 0 else 2000):
            sp = sn = 0.0
            i = 0
            while True:
                i += 1
                z = RNG.normal(shift, 1)
                sp = max(0, sp + z - k)
                sn = max(0, sn - z - k)
                if sp > h or sn > h or i > 200000:
                    break
            runs.append(i)
        out.append({"h": h, "k": k, "shift_sigma": shift,
                    "simulated_arl": round(float(np.mean(runs)), 1),
                    "siegmund_arl": round(T.cusum_arl_two_sided(h, k, shift), 1)})
    return {"rows": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nab", type=Path, required=True)
    ap.add_argument("--smd", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    res = {}
    print("E1 NAB ...", flush=True)
    res["e1_nab"] = e1_nab(a.nab)
    print("E2 SMD ...", flush=True)
    res["e2_smd"] = e2_smd(a.smd)
    print("E3 for ...", flush=True)
    res["e3_for"] = e3_for(load_nab(a.nab))
    print("E4 burn ...", flush=True)
    res["e4_burn"] = e4_burn()
    print("E5 cusum ...", flush=True)
    res["e5_cusum"] = e5_cusum()
    a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    print(json.dumps(res, ensure_ascii=False, indent=1, default=float)[:200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
