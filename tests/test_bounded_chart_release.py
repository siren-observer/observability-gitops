from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_helper():
    path = ROOT / "operations/releases/bounded_release.py"
    spec = importlib.util.spec_from_file_location("bounded_release", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bounded_ledger_replaces_only_requested_release():
    helper = load_helper()
    existing = [
        {"release": "unrelated", "objects": 5},
        {"release": "target", "objects": 1},
    ]
    generated = [{"release": "target", "objects": 2}]

    assert helper.merge_bounded_ledger(existing, generated, "target") == [
        existing[0],
        generated[0],
    ]


@pytest.mark.parametrize(
    "existing,generated",
    [
        ([{"release": "target"}], []),
        ([{"release": "target"}], [{"release": "other"}]),
        ([], [{"release": "target"}]),
        ([{"release": "target"}, {"release": "target"}], [{"release": "target"}]),
    ],
)
def test_bounded_ledger_fails_closed_on_ambiguous_inventory(existing, generated):
    helper = load_helper()
    with pytest.raises(ValueError):
        helper.merge_bounded_ledger(existing, generated, "target")


def test_tenant_mcp_mode_selects_only_local_birfucate_release():
    script = (ROOT / "operations/releases/lock_chart_runtimes.py").read_text()

    assert "choices=[tenant_mcp_release,'observability-chart-birfucate-metering-agent-federation']" in script
    assert "['birfucate-metering'] if requested_release" in script
    assert "if requested_release and name!=requested_release:continue" in script
    assert "merge_bounded_ledger(existing,ledger,requested_release)" in script
