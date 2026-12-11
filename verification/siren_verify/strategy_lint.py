"""Static checks on alerting rules that need no data to falsify.

Each check encodes a *proof*, not a style preference: a rule flagged here
either cannot fire, silently stops working under a known condition, or
destroys information the responder needs.  ``coverage.py`` then confirms the
same findings dynamically.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, asdict

from .coverage import load_vmrule_groups

KEYWORDS = {"by", "on", "without", "ignoring", "group_left", "group_right", "and", "or",
            "unless", "bool", "offset", "inf", "nan"}
FUNCS = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*\s*\(")
IDENT = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
META_REQUIRED = {
    "vmalert remoteWrite": r"vmalert_remotewrite_(errors|dropped_rows)_total",
    "vmalert rule evaluation": r"vmalert_(alerting|recording)_rules_errors_total|vmalert_execution_errors_total",
    "alertmanager delivery": r"alertmanager_notifications_failed_total",
    "scrape health (all tiers)": r'\bup(\{(?![^}]*tier="critical")[^}]*\})?\s*(==\s*0|<)',
    "metric absence": r"absent(_over_time)?\(",
}
IDENTITY_LABELS = {"service", "namespace", "node", "instance", "job", "pod", "tier", "app"}


@dataclass
class Finding:
    rule: str
    check: str
    severity: str  # proof | risk
    detail: str


def metrics_in(expr: str) -> set[str]:
    e = re.sub(r"\{[^}]*\}", "", expr)
    e = re.sub(r"\b(by|on|without|ignoring|group_left|group_right)\s*\([^)]*\)", "", e)
    e = re.sub(r"\[[^\]]*\]", "", e)
    e = re.sub(r'"[^"]*"', "", e)
    e = FUNCS.sub("(", e)
    return {m for m in IDENT.findall(e) if m not in KEYWORDS and not re.fullmatch(r"\d.*", m)}


def grouping_labels(expr: str) -> set[str]:
    out = set()
    for g in re.findall(r"\b(?:by|on)\s*\(([^)]*)\)", expr):
        out |= {x.strip() for x in g.split(",") if x.strip()}
    return out


def lint(groups: list[dict]) -> list[Finding]:
    f: list[Finding] = []
    alerts = [(g, r) for g in groups for r in g["rules"] if "alert" in r]
    all_alert_exprs = " ".join(" ".join(r["expr"].split()) for _, r in alerts)
    absent_guarded = set()
    for _, r in alerts:
        for m in re.findall(r"absent(?:_over_time)?\(\s*([a-zA-Z_:][a-zA-Z0-9_:]*)", r["expr"]):
            absent_guarded.add(m)

    for g, r in alerts:
        name = r["alert"]
        expr = " ".join(r["expr"].split())
        labels = r.get("labels", {}) or {}
        interval = g.get("interval", "1m")

        # 1. count(...) < 1 / == 0 can never be true: count() of an empty
        #    vector is an empty vector, not 0.
        if re.search(r"\bcount\b(\s+by\s*\([^)]*\))?\s*\(.*\)\s*(<\s*1|==\s*0|<=\s*0)\s*$", expr):
            f.append(Finding(name, "never-fires", "proof",
                             "count() never returns 0: with no matching series the result is empty, "
                             "so '< 1' / '== 0' is unsatisfiable. Use 'X unless count(...)' or absent()."))

        # 2. Absence blindness: every metric this alert reads can disappear
        #    without any rule noticing.
        ms = metrics_in(expr) - {"vector", "time", "scalar"}
        if ms and not (ms & absent_guarded) and "absent" not in expr and expr != "vector(1)":
            f.append(Finding(name, "absence-blind", "risk",
                             f"reads {sorted(ms)}; if these series vanish (exporter down, relabel change, "
                             "scrape too large) the condition evaluates to empty and the alert stays silent. "
                             "No absent()/absent_over_time() guard exists for them in the ruleset."))

        # 3. Rule labels that overwrite identity labels coming from the series.
        #    Proof when the label provably survives into the result (it is in a
        #    by()/on() list or constrained by a selector); risk otherwise.
        if expr != "vector(1)":
            keys = set(labels) & IDENTITY_LABELS
            selector_keys = set(re.findall(r"[{,]\s*([a-zA-Z_]+)\s*(?:=|!=|=~|!~)", expr))
            aggregated = re.search(r"\b(sum|max|min|avg|count)\b(\s+by\s*\([^)]*\))?\s*\(", expr)
            survives = grouping_labels(expr) if aggregated else (grouping_labels(expr) | selector_keys)
            proven = keys & survives
            if proven:
                f.append(Finding(name, "identity-overwrite", "proof",
                                 f"static labels {sorted(proven)} overwrite values the series provably carries; "
                                 "vmalert moves the original to exported_<label>, so routing and grouping on "
                                 "them see the rule's constant, not the failing object."))
            elif keys - survives and not aggregated:
                f.append(Finding(name, "identity-overwrite", "risk",
                                 f"static labels {sorted(keys)} will overwrite the series' own values if the "
                                 "scraped series carry them (vmalert renames the original to exported_<label>)."))

        # 4. Root-cause masking: gating on Ready==1 removes exactly the nodes
        #    whose problem may be the cause of NotReady.
        if re.search(r'and on \(node\) \(kube_node_status_condition\{condition="Ready",status="true"\} == 1\)', expr):
            f.append(Finding(name, "masks-root-cause", "risk",
                             "suppresses the alert on NotReady nodes; disk-full / swap exhaustion are common "
                             "causes of NotReady, so the cause is hidden and only the symptom pages."))

        # 5. for shorter than two evaluations is one noisy sample.
        if "for" in r and r["for"]:
            from .coverage import parse_duration
            if parse_duration(str(r["for"])) < 2 * parse_duration(str(interval)):
                f.append(Finding(name, "for-too-short", "risk",
                                 f"for={r['for']} < 2 x interval={interval}: one sample decides."))

        # 6. Annotation templates referencing labels the expression drops.
        gl = grouping_labels(expr)
        if re.search(r"\b(sum|max|min|avg|count)\s+by\s*\(", expr) and " or " not in expr:
            for k, v in (r.get("annotations") or {}).items():
                for lab in re.findall(r"\$labels\.([a-zA-Z_]+)", str(v)):
                    if lab not in gl and lab not in labels:
                        f.append(Finding(name, "template-label-missing", "proof",
                                         f"annotation {k} uses $labels.{lab} but the expression aggregates "
                                         f"by {sorted(gl)}; the message renders an empty string."))

    # 7. Meta-monitoring: the alerting system must watch itself.
    for what, pat in META_REQUIRED.items():
        if not re.search(pat, all_alert_exprs):
            f.append(Finding("<ruleset>", "meta-missing", "risk",
                             f"no alert covers '{what}' (pattern {pat}). When this breaks every other "
                             "alert silently stops."))
    return f


def main() -> int:
    """``--baseline FILE`` turns provable findings into a ratchet: CI fails on
    any (rule, check) proof that is not already recorded in the baseline."""
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--baseline", type=Path)
    ap.add_argument("--write-baseline", action="store_true")
    a = ap.parse_args()
    findings = lint(load_vmrule_groups())
    if a.json:
        print(json.dumps([asdict(x) for x in findings], ensure_ascii=False, indent=1))
    else:
        for x in findings:
            print(f"[{x.severity:5s}] {x.check:22s} {x.rule}: {x.detail}")
        print(f"\n{len(findings)} findings, {sum(x.severity == 'proof' for x in findings)} provable")
    if a.baseline:
        proofs = sorted({f"{x.rule}:{x.check}" for x in findings if x.severity == "proof"})
        if a.write_baseline:
            a.baseline.write_text(json.dumps(proofs, indent=1) + "\n")
            return 0
        known = set(json.loads(a.baseline.read_text()))
        new = [p for p in proofs if p not in known]
        fixed = [p for p in known if p not in proofs]
        for p in new:
            print(f"NEW PROVABLE DEFECT: {p}")
        for p in fixed:
            print(f"fixed (remove from baseline): {p}")
        return 1 if new else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
