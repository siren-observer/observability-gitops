import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/releases"))
import profile


def test_supervisor_handoff_fences_publish_and_replay():
    name = "observability-chart-birfucate-metering-agent-town-supervisor"
    assert name in profile.WRITE_FENCED
    assert all(entry["release-id"] != name for entry in profile.replay_matrix())
    assert (ROOT / "contracts" / (name + ".yaml")).is_file()
    assert (ROOT / "releases" / name / "resources.yaml").is_file()


def test_manual_publisher_rejects_supervisor_contract():
    result = subprocess.run([sys.executable, str(ROOT / "operations/releases/profile.py"),
        "--contract", "contracts/observability-chart-birfucate-metering-agent-town-supervisor.yaml"],
        cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "handed off to independent product authority" in result.stderr


def test_biziops_metering_handoff_fences_old_writer():
    name = 'observability-chart-birfucate-metering'
    assert name in profile.WRITE_FENCED
    assert all(entry['release-id'] != name for entry in profile.replay_matrix())
    result = subprocess.run([sys.executable, str(ROOT / 'operations/releases/profile.py'),
        '--contract', 'contracts/' + name + '.yaml'], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
