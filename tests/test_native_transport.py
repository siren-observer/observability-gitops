from pathlib import Path

import yaml


def test_native_transport_for_release_reconcile_and_rollback():
    root = Path(__file__).resolve().parents[1]
    paths = root / ".github/workflows"
    for path in paths.glob("*.yml"):
        text = path.read_text()
        assert "fluxcd/flux2/action" not in text
        assert "flux pull artifact" not in text
        assert "flux push artifact" not in text
        for job in yaml.safe_load(text)["jobs"].values():
            installed = False
            for step in job.get("steps", []):
                if step.get("uses") == "./.github/actions/setup-gitops-cli":
                    installed = True
                if "gitops artifact " in step.get("run", ""):
                    assert installed, path.name
    executor = (root / "operations/releases/ssa_executor.py").read_text()
    assert '"flux", "pull", "artifact"' not in executor
