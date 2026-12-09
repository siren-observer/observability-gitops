from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return [item for item in yaml.safe_load_all(path.read_text()) if item]


def test_tenant_metric_collectors_attach_authenticated_tenant_label():
    source = load(ROOT / "clusters/re8ch/resources.yaml")
    release = load(ROOT / "releases/observability-domain-observability-system/resources.yaml")

    for objects in (source, release):
        agents = {
            item["metadata"]["name"]: item
            for item in objects
            if item["kind"] == "VMAgent"
            and item["metadata"].get("namespace") == "observability-system"
        }
        assert set(agents) == {"opencost", "re8ch"}
        assert all(agent["spec"]["externalLabels"]["tenant"] == "re8ch" for agent in agents.values())
