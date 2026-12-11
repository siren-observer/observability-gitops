"""Command line: ``python -m verification.siren_verify <command>``.

Commands
  lint         static checks over GitOps YAML (no network)          [CI gate]
  live-plan    print the probe queries the live judge needs (JSON)
  live-judge   judge a captured answer snapshot                     [agent / ops-lens]
  live-run     plan + query stores over HTTP + judge                 [in-cluster]
  conformance  truth vs VictoriaMetrics vs Prometheus vs models      [needs engines]
  properties   metamorphic / algebraic properties                    [no network]
  scenarios    intent tests of production rules via vmalert-tool / promtool
  report       run every layer that is available and write JSON + Markdown
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from . import conformance, lint, live, model, properties, scenarios

DEFAULT_SOURCES = ["clusters/re8ch"]


def _model(paths: list[str]) -> model.Model:
    return model.load([Path(p) for p in (paths or DEFAULT_SOURCES)])


def _key(f: lint.Finding) -> str:
    return f"{f.check}|{f.where}"


def cmd_lint(a) -> int:
    m = _model(a.paths)
    findings = lint.run(m)
    baseline = set()
    if a.baseline and Path(a.baseline).exists():
        baseline = set(json.loads(Path(a.baseline).read_text()).get("accepted", []))
    if a.write_baseline:
        keys = sorted(_key(f) for f in findings if f.severity == "error")
        Path(a.write_baseline).write_text(json.dumps({
            "comment": "Known error-level findings accepted while their fixes land. Remove entries as they are "
                       "fixed; a new error-level finding fails CI.", "accepted": keys}, indent=2) + "\n")
    new_errors = [f for f in findings if f.severity == "error" and _key(f) not in baseline]
    fixed = sorted(baseline - {_key(f) for f in findings})
    if a.json:
        print(json.dumps({"findings": [f.as_dict() for f in findings], "new_errors": [_key(f) for f in new_errors],
                          "baseline_entries_now_fixed": fixed}, indent=2, ensure_ascii=False))
    else:
        print(f"{len(m.rules)} rules, {len(m.queries)} consumer queries, {len(findings)} findings")
        for f in findings:
            mark = "NEW " if f in new_errors else ""
            print(f"{mark}{f.severity:5s} {f.check:34s} {f.where}\n      {f.message}")
        if fixed:
            print("\nBaseline entries no longer reproduced (remove them):")
            for k in fixed:
                print("  ", k)
    return 1 if new_errors and not a.no_fail else 0


def cmd_live_plan(a) -> int:
    m = _model(a.paths)
    qs = live.plan(m)
    print(json.dumps({"queries": [q.__dict__ for q in qs], "batched": live.batch(qs)}, indent=2))
    return 0


def _print_live(findings, facts, as_json):
    if as_json:
        print(json.dumps({"findings": [f.as_dict() for f in findings], "facts": facts}, indent=2, ensure_ascii=False))
        return
    for f in findings:
        print(f"{f.severity:5s} {f.check:34s} {f.where}\n      {f.message}")


def cmd_live_judge(a) -> int:
    m = _model(a.paths)
    snap = json.loads(Path(a.snapshot).read_text())
    findings, facts = live.judge(m, snap.get("answers", snap))
    _print_live(findings, facts, a.json)
    return 0


def cmd_live_run(a) -> int:
    m = _model(a.paths)
    urls = dict(kv.split("=", 1) for kv in a.url)
    answers = live.collect(live.plan(m), live.http_runner(urls))
    if a.save:
        Path(a.save).write_text(json.dumps({"answers": answers}, indent=1))
    findings, facts = live.judge(m, answers)
    _print_live(findings, facts, a.json)
    return 0


def cmd_conformance(a) -> int:
    rep = conformance.run(a.vm_url, a.promtool or shutil.which("promtool"), a.n)
    print(json.dumps(rep, indent=2))
    return 0


def cmd_properties(a) -> int:
    print(json.dumps(properties.run(a.scale), indent=2, ensure_ascii=False, default=str))
    return 0


def cmd_scenarios(a) -> int:
    srcs = [Path(p) for p in (a.paths or DEFAULT_SOURCES)]
    res = scenarios.run(model.load(srcs), srcs, a.vmalert_tool or shutil.which("vmalert-tool"),
                        a.promtool or shutil.which("promtool"))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_report(a) -> int:
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    srcs = [Path(p) for p in (a.paths or DEFAULT_SOURCES)]
    m = model.load(srcs)
    rep: dict = {"lint": [f.as_dict() for f in lint.run(m)]}
    if a.snapshot:
        snap = json.loads(Path(a.snapshot).read_text())
        f, facts = live.judge(m, snap.get("answers", snap))
        rep["live"] = {"findings": [x.as_dict() for x in f], "facts": facts, "captured_at": snap.get("captured_at")}
    rep["properties"] = properties.run(a.scale)
    if a.vm_url or a.promtool:
        rep["conformance"] = conformance.run(a.vm_url, a.promtool, a.n)
    if a.vmalert_tool or a.promtool:
        rep["scenarios"] = scenarios.run(m, srcs, a.vmalert_tool, a.promtool)
    (out / "report.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
    print(f"wrote {out / 'report.json'}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="siren_verify", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("lint")
    s.add_argument("paths", nargs="*")
    s.add_argument("--json", action="store_true")
    s.add_argument("--baseline")
    s.add_argument("--write-baseline")
    s.add_argument("--no-fail", action="store_true")
    s.set_defaults(fn=cmd_lint)

    s = sub.add_parser("live-plan")
    s.add_argument("paths", nargs="*")
    s.set_defaults(fn=cmd_live_plan)

    s = sub.add_parser("live-judge")
    s.add_argument("paths", nargs="*")
    s.add_argument("--snapshot", required=True)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_live_judge)

    s = sub.add_parser("live-run")
    s.add_argument("paths", nargs="*")
    s.add_argument("--url", action="append", required=True, help="datasource_uid=http://host:port[/prefix]")
    s.add_argument("--save")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_live_run)

    s = sub.add_parser("conformance")
    s.add_argument("--vm-url")
    s.add_argument("--promtool")
    s.add_argument("-n", type=int, default=25)
    s.set_defaults(fn=cmd_conformance)

    s = sub.add_parser("properties")
    s.add_argument("--scale", type=float, default=0.2)
    s.set_defaults(fn=cmd_properties)

    s = sub.add_parser("scenarios")
    s.add_argument("paths", nargs="*")
    s.add_argument("--vmalert-tool")
    s.add_argument("--promtool")
    s.set_defaults(fn=cmd_scenarios)

    s = sub.add_parser("report")
    s.add_argument("paths", nargs="*")
    s.add_argument("--out", required=True)
    s.add_argument("--snapshot")
    s.add_argument("--vm-url")
    s.add_argument("--promtool")
    s.add_argument("--vmalert-tool")
    s.add_argument("--scale", type=float, default=0.2)
    s.add_argument("-n", type=int, default=25)
    s.set_defaults(fn=cmd_report)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
