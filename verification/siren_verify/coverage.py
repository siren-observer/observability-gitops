"""Dynamic coverage: inject each catalogued fault and see which alerts fire.

For every failure mode with a ``test`` block we build one vmalert-tool unit
test that evaluates *every* alerting rule at every checkpoint between onset
and horizon with ``exp_alerts: []``.  vmalert-tool reports each (alert, time)
where something fired as a mismatch, so its failure output *is* the firing
timeline.  This turns "does rule X work" into "what does the ruleset do when
fault Y happens": detection latency of the intended alert, plus any
collateral alerts (noise, duplicate pages, symptom-not-cause).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
VMRULE_SOURCE = ROOT / "clusters/re8ch/resources.yaml"
CATALOG = ROOT / "verification/catalog/failure_modes.yaml"
PROPOSED = ROOT / "verification/catalog/proposed_rules.yaml"


def load_vmrule_groups(path: Path = VMRULE_SOURCE) -> list[dict]:
    groups = []
    for doc in yaml.safe_load_all(path.read_text()):
        if doc and doc.get("kind") == "VMRule":
            groups.extend(doc["spec"]["groups"])
    return groups


def parse_duration(s: str) -> int:
    """'1h5m0s' / '90m' / '30s' -> seconds."""
    total = 0
    for num, unit in re.findall(r"(\d+)([hms])", s):
        total += int(num) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total


def fmt(sec: int) -> str:
    return f"{sec // 60}m" if sec % 60 == 0 else f"{sec}s"


def _series(test: dict) -> list[dict]:
    out = []
    for s in test.get("series", []):
        if "values_repeat" in s:
            r = s["values_repeat"]
            vals = (r["prefix"] + " " + " ".join([r["pattern"]] * r["times"])).strip()
        else:
            vals = s["values"]
        out.append({"series": s["series"], "values": vals})
    gen = test.get("series_generated")
    if gen:
        for i in range(gen["count"]):
            out.append({"series": gen["series"].replace("{i}", str(i)), "values": gen["values"]})
    return out


@dataclass
class ModeResult:
    id: str
    title: str
    status: str
    expect_alert: str | None
    proposed_alert: str | None
    onset_s: int
    deadline_s: int
    first_fire_s: dict = field(default_factory=dict)  # alertname -> seconds after onset
    detected_current: bool = False
    latency_current_s: float | None = None
    detected_proposed: bool = False
    latency_proposed_s: float | None = None
    collateral: list = field(default_factory=list)
    forbidden_fired: list = field(default_factory=list)
    verdict: str = ""


def run_mode(mode: dict, rule_groups: list[dict], tool: str, defaults: dict,
             workdir: Path) -> dict[str, int]:
    """Return {alertname: first firing time (s, absolute)} for one fault."""
    test = mode["test"]
    interval = parse_duration(test.get("interval", defaults["interval"]))
    horizon = parse_duration(test.get("horizon", defaults["horizon"]))
    onset = parse_duration(test["onset"])
    names = sorted({r["alert"] for g in rule_groups for r in g["rules"] if "alert" in r})
    rules_file = workdir / "rules.yaml"
    rules_file.write_text(yaml.safe_dump({"groups": rule_groups}, sort_keys=False))
    checkpoints = list(range(onset, horizon + 1, interval))
    t = {
        "rule_files": [str(rules_file)],
        "evaluation_interval": fmt(interval),
        "tests": [{
            "interval": fmt(interval),
            "input_series": _series(test) + ([] if mode.get("isolated") else
                                              list(defaults.get("background_series", []))),
            "alert_rule_test": [
                {"eval_time": fmt(c), "alertname": n, "exp_alerts": []}
                for c in checkpoints for n in names
            ],
        }],
    }
    tf = workdir / f"{mode['id']}.test.yaml"
    tf.write_text(yaml.safe_dump(t, sort_keys=False))
    p = subprocess.run([tool, "unittest", "--files", str(tf), "--disableAlertgroupLabel"],
                       capture_output=True, text=True, timeout=600)
    out = p.stdout + p.stderr
    if "failed to run unit test" in out and "alertname:" not in out:
        raise RuntimeError(f"{mode['id']}: vmalert-tool error\n{out[-2000:]}")
    fired: dict[str, int] = {}
    for m in re.finditer(r"alertname: (\S+), time: (\S+),\s*exp:\[\],\s*got:\[\s*0:", out):
        name, ts = m.group(1), parse_duration(m.group(2))
        fired[name] = min(fired.get(name, ts), ts)
    return fired


def evaluate(tool: str, catalog: Path = CATALOG, proposed: Path = PROPOSED,
             vmrule: Path = VMRULE_SOURCE) -> list[ModeResult]:
    cat = yaml.safe_load(catalog.read_text())
    defaults = cat["defaults"]
    current = load_vmrule_groups(vmrule)
    extra = yaml.safe_load(proposed.read_text())["groups"]
    results = []
    with tempfile.TemporaryDirectory() as d:
        wd = Path(d)
        for mode in cat["modes"]:
            r = ModeResult(mode["id"], mode["title"], mode["status"], mode.get("expect_alert"),
                           mode.get("proposed_alert"),
                           parse_duration(mode.get("test", {}).get("onset", "0m")),
                           parse_duration(mode.get("deadline", "0m")))
            if "test" not in mode:
                r.verdict = "untestable_in_ruleset" if mode["status"] == "external" else "no_signal"
                results.append(r)
                continue
            fired_all = run_mode(mode, current + extra, tool, defaults, wd)
            proposed_names = {x["alert"] for g in extra for x in g["rules"] if "alert" in x}
            fired_cur = {k: v for k, v in fired_all.items() if k not in proposed_names}
            r.first_fire_s = {k: v - r.onset_s for k, v in sorted(fired_all.items(), key=lambda kv: kv[1])}
            exp = r.expect_alert
            if exp and exp in fired_cur and fired_cur[exp] - r.onset_s <= r.deadline_s:
                r.detected_current, r.latency_current_s = True, fired_cur[exp] - r.onset_s
            pa = r.proposed_alert or exp
            if pa and pa in fired_all and fired_all[pa] - r.onset_s <= r.deadline_s:
                r.detected_proposed, r.latency_proposed_s = True, fired_all[pa] - r.onset_s
            r.collateral = [k for k in fired_cur if k not in (exp, "Re8chAlertingWatchdog")]
            r.forbidden_fired = [k for k in mode.get("forbid_alerts", []) if k in fired_cur]
            if mode["status"] == "covered":
                r.verdict = "ok" if r.detected_current and not r.forbidden_fired else "REGRESSION"
            elif mode["status"] == "known_gap":
                r.verdict = "UNEXPECTED_PASS" if r.detected_current else "gap_confirmed"
            results.append(r)
    return results


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tool", default=os.environ.get("VMALERT_TOOL", "vmalert-tool"))
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    res = evaluate(a.tool)
    bad = [r for r in res if r.verdict in ("REGRESSION", "UNEXPECTED_PASS")]
    for r in res:
        lc = "-" if r.latency_current_s is None else f"{r.latency_current_s/60:.0f}m"
        lp = "-" if r.latency_proposed_s is None else f"{r.latency_proposed_s/60:.0f}m"
        print(f"{r.verdict:22s} {r.id:32s} current={lc:5s} proposed={lp:5s} collateral={','.join(r.collateral) or '-'}"
              + (f" FORBIDDEN={','.join(r.forbidden_fired)}" if r.forbidden_fired else ""))
    if a.json:
        a.json.write_text(json.dumps([asdict(r) for r in res], ensure_ascii=False, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
