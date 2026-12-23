"""Theory vs simulator agreement and rule-semantics invariants.

These tests are cheap (no vmalert-tool, no datasets) and pin the properties
the methodology document relies on.
"""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from siren_verify import strategy_lint as L  # noqa: E402
from siren_verify import rules as R  # noqa: E402
from siren_verify import scoring as S  # noqa: E402
from siren_verify import theory as T  # noqa: E402


def test_for_clause_fires_after_for_and_resets_on_gap():
    spec = R.RuleSpec(interval=60, for_=300)
    cond = np.array([1] * 6 + [0] + [1] * 6, dtype=float)
    fired = R.fire_state(cond, spec)
    assert fired.tolist() == [False] * 5 + [True] + [False] * 6 + [True]


def test_absent_data_never_fires_and_resets_pending():
    spec = R.RuleSpec(interval=60, for_=120)
    v = np.array([0, 0, np.nan, 0, 0, 0], dtype=float)
    fired = R.fire_state(R.threshold(v, "!=", 1), spec)
    assert fired.tolist() == [False, False, False, False, False, True]
    assert not R.fire_state(R.threshold(np.full(10, np.nan), "!=", 1), spec).any()


def test_flapping_never_satisfies_for():
    # muaya-ecs pattern: 4 min NotReady, 2 min Ready, forever.
    v = np.array(([0] * 4 + [1] * 2) * 50, dtype=float)
    assert not R.fire_state(R.threshold(v, "!=", 1), R.RuleSpec(60, 300)).any()


@pytest.mark.parametrize("e", [0.02, 0.1, 1.0])
def test_burn_rate_detection_matches_closed_form(e):
    slo, step = 0.999, 60.0
    n = 3 * 86400 // 60
    onset = 2 * 86400 // 60
    total = np.full(n, 1000.0)
    errors = np.zeros(n)
    errors[onset:] = e * 1000
    fire = R.burn_rate_fire(errors, total, step, slo, R.GOOGLE_MWMBR)
    sim = (np.argmax(fire[onset:])) * step
    an = min(T.burn_window_props(e, slo, w.long_s, w.short_s, w.burn).detect_s for w in R.GOOGLE_MWMBR)
    assert abs(sim - an) <= step


def test_budget_spent_at_detection_is_severity_independent():
    spent = [T.burn_window_props(e, 0.999, 3600, 300, 14.4).budget_spent_at_detect
             for e in (0.02, 0.05, 0.2, 1.0)]
    assert max(spent) - min(spent) < 1e-12
    assert spent[0] == pytest.approx(3600 * 14.4 / (30 * 86400))


def test_cusum_arl_formula_is_symmetric_and_monotone():
    assert T.cusum_arl_two_sided(5, 0.5) > T.cusum_arl_two_sided(4, 0.5)
    assert T.cusum_arl_two_sided(5, 0.5, 1.0) < T.cusum_arl_two_sided(5, 0.5, 0.0)


def test_iid_for_formula():
    # 3 consecutive exceedances at p=0.1 with 1-minute evaluation.
    assert T.false_alerts_per_day_iid(0.1, 60, 120) == pytest.approx(1440 * 0.9 * 1e-3)
    assert T.expected_evals_to_run(0.5, 2) == pytest.approx(6.0)


def test_nab_scoring_bounds():
    t = np.arange(1000, dtype=float)
    w = [S.Incident(400, 500)]
    perfect = np.zeros(1000, bool)
    perfect[400] = True
    prof = S.NAB_PROFILES["standard"]
    raw = S.nab_raw(t, perfect, w, prof)
    assert S.nab_normalised([raw], [1], prof) == pytest.approx(100.0)
    assert S.nab_normalised([S.nab_raw(t, np.zeros(1000, bool), w, prof)], [1], prof) == 0.0


def test_event_score_latency_and_false_alerts():
    t = np.arange(0, 6000, 60, dtype=float)
    fire = np.zeros(len(t), bool)
    fire[10:12] = True  # false
    fire[52:60] = True  # true, 2 steps after onset
    ev = S.event_score(t, fire, [S.Incident(3000, 4000)])
    assert (ev.detected, ev.false_alerts, ev.latencies_s) == (1, 1, [120.0])


def test_lint_proves_count_lt_one_never_fires():
    groups = [{"name": "g", "interval": "30s", "rules": [
        {"alert": "A", "expr": 'count by (node) (up{service="x"} == 1) < 1', "for": "5m"}]}]
    assert any(f.check == "never-fires" for f in L.lint(groups))


def test_lint_flags_missing_meta_monitoring():
    groups = [{"name": "g", "rules": [{"alert": "A", "expr": "x > 1"}]}]
    meta = {f.detail.split("'")[1] for f in L.lint(groups) if f.check == "meta-missing"}
    assert {"vmalert remoteWrite", "vmalert rule evaluation", "metric absence"} <= meta


def test_chain_probability():
    assert T.chain_probability({"detect": 0.99, "deliver": 414 / 1341}) == pytest.approx(0.99 * 414 / 1341)
    assert math.isinf(T.burn_window_props(0.005, 0.999, 3600, 300, 14.4).detect_s)


def test_http_5xx_alerts_read_a_guarded_counter():
    """The 5xx alerts were vacuous for weeks because their metric never existed.
    Whatever counter they read must also have an absence alert."""
    from siren_verify.coverage import load_vmrule_groups
    from siren_verify.strategy_lint import metrics_in
    alerts = {r["alert"]: r["expr"] for g in load_vmrule_groups() for r in g["rules"] if "alert" in r}
    for name in ("Re8chApplicationHighErrorRatio", "SirenErrorBudgetBurnFast"):
        for metric in metrics_in(alerts[name]):
            assert any(f"absent_over_time({metric}[" in e for e in alerts.values()), (name, metric)


def test_service_health_rules_match_their_generator():
    from verification import service_health
    text = service_health.SOURCE.read_text()
    assert service_health.apply(text) == text, "run: python -m verification.service_health --write"


def test_service_health_queries_fit_the_datasource_limit():
    from verification import service_health
    # VictoriaMetrics rejects queries over 16 KiB (-search.maxQueryLen).
    assert all(len(r["expr"]) < 16384 for r in service_health.group()["rules"])
