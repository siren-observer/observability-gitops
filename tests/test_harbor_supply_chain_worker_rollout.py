from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE = (
    "registry.re8ch.com/image/re8ch-harbor-supply-chain@sha256:"
    "73c704456496e5f94a087223544f31b28530d0b7992aabc38081455e96d9ed48"
)


def deployments(path):
    return [
        document
        for document in yaml.safe_load_all(path.read_text())
        if document
        and document.get("kind") == "Deployment"
        and document.get("metadata", {}).get("name") == "harbor-supply-chain"
    ]


def test_source_and_generated_release_restore_last_ready_worker():
    source = deployments(ROOT / "clusters/re8ch/resources.yaml")
    release = deployments(
        ROOT / "releases/observability-domain-tenant-infrastructure/resources.yaml"
    )

    assert len(source) == len(release) == 1
    for deployment in (source[0], release[0]):
        containers = deployment["spec"]["template"]["spec"]["containers"]
        worker = next(item for item in containers if item["name"] == "worker")
        assert worker["image"] == IMAGE
        annotations = deployment["metadata"].get("annotations", {})
        assert "delivery.re8ch.com/image-source" not in annotations
        assert "delivery.re8ch.com/removal-condition" not in annotations
        assert "delivery.re8ch.com/temporary-registry-exception" not in annotations
