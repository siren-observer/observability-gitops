from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE = (
    "ghcr.io/re8ch/harbor-supply-chain-worker@sha256:"
    "173b7cb44f44c1229351f74bfbda6bc11005677c4b7a42ee460f1c62ae944f90"
)
ANNOTATIONS = {
    "delivery.re8ch.com/image-source": "re8ch/service-backend#4229",
    "delivery.re8ch.com/removal-condition": "issue-4213-ready",
    "delivery.re8ch.com/temporary-registry-exception": "issue-4226",
}


def deployments(path):
    return [
        document
        for document in yaml.safe_load_all(path.read_text())
        if document
        and document.get("kind") == "Deployment"
        and document.get("metadata", {}).get("name") == "harbor-supply-chain"
    ]


def test_source_and_generated_release_lock_the_reviewed_worker():
    source = deployments(ROOT / "clusters/re8ch/resources.yaml")
    release = deployments(
        ROOT / "releases/observability-domain-tenant-infrastructure/resources.yaml"
    )

    assert len(source) == len(release) == 1
    for deployment in (source[0], release[0]):
        containers = deployment["spec"]["template"]["spec"]["containers"]
        worker = next(item for item in containers if item["name"] == "worker")
        assert worker["image"] == IMAGE
        assert deployment["metadata"]["annotations"] == ANNOTATIONS
