"""The strands view: shapes only, no names or values, and a small load on the metric store."""
import json
import math

import pytest

from test_ops_lens_siren import load

NOW = 1797859200.0 + 30


def lens_with(cluster):
    mod = load()
    mod.HANDLE_KEY = "test-key"
    calls = []

    def query(expr, start, end, step, ds="raw"):
        assert mod._REQ.filters is None
        calls.append((start, end))
        minutes = range(int(start) - int(start) % 60, int(end) + 1, 60)
        return [{"labels": labels, "points": [(float(m), v) for m in minutes if (v := f((m - NOW) / 60)) is not None]}
                for labels, f in cluster]

    mod.prom_range = query
    clock = {"now": NOW}
    mod.STRANDS._clock = lambda: clock["now"]
    mod._REQ.filters = ["a caller's own filter"]
    return mod, calls, clock


def wave(m, size=1.0):
    return 10 * size + size * math.sin(m)


CLUSTER = [
    ({"strand": "=cpu"}, lambda m: wave(m, 3)),
    ({"strand": "=logs"}, lambda m: wave(m, 40)),
    ({"strand": "=netpol"}, wave),
    ({"strand": "=restarts"}, lambda m: 1.0),
    ({"strand": "cpu", "namespace": "kube-system"}, lambda m: 321.75 if -31 <= m <= -30 else wave(m, 20)),
    ({"strand": "cpu", "namespace": "quiet"}, wave),
    ({"strand": "restarts", "exported_namespace": "rook-ceph"}, lambda m: 18.0 if -30 <= m <= -29 else None),
    ({"strand": "logs", "pod": "vlagent-abcde", "type": "kubernetes_logs"}, wave),
    ({"strand": "away", "node": "steady-host"}, lambda m: 0.0 if -32 <= m <= -31 else None),
    ({"strand": "away", "node": "always-off"}, lambda m: 0.0),
    ({"strand": "away", "node": "flapping"}, lambda m: 0.0 if int(m) % 7 == 0 else None),
]


def test_no_name_and_no_value_leaves_for_anyone():
    mod, _, _ = lens_with(CLUSTER)
    doc = mod.strands_view("24h")
    text = json.dumps(doc)
    for real in ("kube-system", "quiet", "rook-ceph", "vlagent", "steady-host", "always-off", "flapping", "321.75", "namespace"):
        assert real not in text
    assert doc["evidenceClass"] == "live-anonymized"
    assert all(set(s) == {"metric", "labels", "shape"} for s in doc["series"])
    assert all(v is None or (isinstance(v, int) and -127 <= v <= 127) for s in doc["series"] for v in s["shape"])
    # a strand cannot be matched to the same namespace in another view
    assert mod.subject_handle("namespace", "kube-system", doc["handleEpoch"]) not in text
    handles = [s["labels"]["subject"] for s in doc["series"] if s["metric"] == "cpu" and s["labels"]["kind"] == "strand"]
    assert len(handles) == 2 and handles == sorted(handles)


def test_a_jump_shows_and_only_a_steady_machine_counts_as_a_drop():
    mod, _, _ = lens_with(CLUSTER)
    doc = mod.strands_view("24h")
    assert [d["machines"] for d in doc["drops"]] == [1]
    at = (doc["drops"][0]["at"] - doc["window"]["start"]) // 60
    jumped = [s for s in doc["series"] if s["labels"]["kind"] == "strand" and any(abs(v or 0) > 46 for v in s["shape"][at:at + 6])]
    assert sorted(s["metric"] for s in jumped) == ["cpu", "restarts"]
    assert not any(abs(v or 0) > 46 for s in jumped for v in s["shape"][:at - 5])


def test_history_is_read_once_and_then_only_the_newest_minutes():
    mod, calls, clock = lens_with(CLUSTER)
    first = mod.strands_view("24h")
    assert len(calls) == 1 and len(first["series"][0]["shape"]) == 180
    mod.strands_view("1h")
    assert len(calls) == 1
    for _ in range(12):
        clock["now"] += 30
        doc = mod.strands_view("24h")
    assert len(doc["series"][0]["shape"]) == 1440
    before = len(calls)
    clock["now"] += 30
    short = mod.strands_view("1h")
    assert len(calls) == before + 1 and calls[-1][1] - calls[-1][0] <= 8 * 60
    assert len(short["series"][0]["shape"]) == 60 and short["window"]["end"] - short["window"]["start"] == 59 * 60
    assert max(e - s for s, e in calls) <= 180 * 60


def test_a_gap_in_monitoring_is_a_gap_and_a_failure_keeps_the_last_answer():
    blind = [(l, (lambda f: lambda m: None if -50 <= m <= -40 else f(m))(f)) for l, f in CLUSTER]
    mod, _, clock = lens_with(blind)
    doc = mod.strands_view("24h")
    assert all(sum(v is None for v in s["shape"]) >= 10 for s in doc["series"])

    def broken(*a, **k):
        raise mod.ToolError("down")
    mod.prom_range = broken
    clock["now"] += 60
    assert mod.strands_view("24h")["window"] == doc["window"]
    fresh = load()
    fresh.HANDLE_KEY = "k"

    def down(*a, **k):
        raise fresh.ToolError("down")
    fresh.prom_range = down
    with pytest.raises(fresh.ToolError):
        fresh.strands_view("24h")


def test_fails_closed_without_a_key_and_rejects_other_ranges():
    mod, _, _ = lens_with(CLUSTER)
    with pytest.raises(ValueError):
        mod.strands_view("7d")
    mod.HANDLE_KEY = ""
    with pytest.raises(mod.ToolError):
        mod.strands_view("24h")


def test_the_release_ships_this_code():
    import pathlib
    import yaml
    root = pathlib.Path(__file__).resolve().parents[1]
    code, = [d["data"] for d in yaml.safe_load_all((root / "releases/observability-domain-observability-system/resources.yaml").read_text())
             if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "ops-lens-code"]
    for name in ("ops_lens.py", "siren_plugin.py", "siren_strands.py"):
        assert code[name] == (root / "clusters/re8ch/ops-lens" / name).read_text()
