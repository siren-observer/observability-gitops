from ipaddress import ip_address
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
IMAGE = (
    "registry.re8ch.com/image/re8ch-harbor-supply-chain@sha256:"
    "0c7795d9c8ac6ef6ea9a2b73babcf0f235cee2be3d0ccf9dbf2b8be89becb8a1"
)
REVOKE_URL = (
    "http://runtime-source-broker.tenant-infrastructure.svc.cluster.local:19451"
    "/internal/source-credentials/revoke"
)


def deployments(path):
    return [
        document
        for document in yaml.safe_load_all(path.read_text())
        if document
        and document.get("kind") == "Deployment"
        and document.get("metadata", {}).get("name") == "harbor-supply-chain"
    ]


def test_source_and_generated_release_use_reviewed_worker_and_egress():
    source = deployments(ROOT / "clusters/re8ch/resources.yaml")
    release = deployments(
        ROOT / "releases/observability-domain-tenant-infrastructure/resources.yaml"
    )

    assert len(source) == len(release) == 1
    for deployment in (source[0], release[0]):
        containers = deployment["spec"]["template"]["spec"]["containers"]
        worker = next(item for item in containers if item["name"] == "worker")
        buildkit = next(item for item in containers if item["name"] == "buildkit")
        assert worker["image"] == IMAGE
        for container in (worker, buildkit):
            proxy = {item["name"]: item.get("value") for item in container["env"]}
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                assert proxy[name] == "http://mihomos-byoc-egress.egress-fabric.svc.cluster.local:17891"
            assert proxy["NO_PROXY"] == proxy["no_proxy"] == "$(KUBERNETES_SERVICE_HOST),localhost,127.0.0.1,.svc,.cluster.local"
        env = {item["name"]: item.get("value") for item in worker["env"]}
        # Source grants and their revocation move together; Harbor credentials stay.
        assert env["SOURCE_CREDENTIAL_NAMESPACE"] == "runtime-source-custody"
        assert env["SOURCE_CREDENTIAL_REVOKE_URL"] == REVOKE_URL
        assert env["CREDENTIAL_NAMESPACE"] == "credential-broker"
        assert (
            env["SOURCE_CREDENTIAL_REVOKE_TOKEN_FILE"]
            == "/var/run/secrets/re8ch-source-cleanup/token"
        )
        worker_mounts = {item["name"]: item for item in worker["volumeMounts"]}
        assert worker_mounts["source-cleanup-identity"] == {
            "name": "source-cleanup-identity",
            "mountPath": "/var/run/secrets/re8ch-source-cleanup",
            "readOnly": True,
        }
        assert "api-access" in worker_mounts
        assert all(
            item["name"] != "source-cleanup-identity"
            for item in buildkit["volumeMounts"]
        )
        volumes = {
            item["name"]: item
            for item in deployment["spec"]["template"]["spec"]["volumes"]
        }
        assert worker["securityContext"]["readOnlyRootFilesystem"] is True
        assert volumes["tmp"]["emptyDir"]["sizeLimit"] == "4Gi"
        assert {m["mountPath"] for m in worker["volumeMounts"]
                if m["name"] == "tmp" and not m.get("readOnly")} == {"/tmp", "/var/tmp"}
        # Cleanup runs after a build, so the cap leaves room for a 10GB build in 20Gi.
        assert "--oci-worker-gc-keepstorage=2000,0,6000" in buildkit["args"]
        assert volumes["cache"]["emptyDir"]["sizeLimit"] == "20Gi"
        assert "api-access" in volumes
        assert env["WORKLOAD_INPUT_STORAGE_URL"] == (
            "https://workload-inputs-reader.re8ch.com/v1/workload-inputs/read"
        )
        aliases = deployment["spec"]["template"]["spec"]["hostAliases"]
        assert aliases == source[0]["spec"]["template"]["spec"]["hostAliases"]
        assert len(aliases) == 1
        assert aliases[0]["hostnames"] == ["workload-inputs-reader.re8ch.com"]
        address = ip_address(aliases[0]["ip"])
        assert address.is_private and not address.is_loopback and not address.is_link_local
        decision = "https://auth.re8ch.com/auth/v1/workload-input-decision"
        assert env["WORKLOAD_INPUT_DECISION_URL"] == decision
        assert worker_mounts["build-input-identity"] == {
            "name": "build-input-identity", "mountPath": "/var/run/secrets/workload-inputs", "readOnly": True,
        }
        assert all(m["name"] != "build-input-identity" for m in buildkit["volumeMounts"])
        assert volumes["build-input-identity"]["projected"] == {
            "defaultMode": 288,
            "sources": [
                {"serviceAccountToken": {"path": "token", "expirationSeconds": 600, "audience": decision}},
                {"configMap": {"name": "workload-input-storage-trust", "optional": True,
                               "items": [{"key": "ca.crt", "path": "storage-ca.crt"}]}},
            ],
        }
        assert volumes["source-cleanup-identity"] == {
            "name": "source-cleanup-identity",
            "projected": {
                "defaultMode": 288,
                "sources": [
                    {
                        "serviceAccountToken": {
                            "audience": "re8ch-source-cleanup",
                            "expirationSeconds": 600,
                            "path": "token",
                        }
                    }
                ],
            },
        }
        annotations = deployment["metadata"].get("annotations", {})
        assert "delivery.re8ch.com/image-source" not in annotations
        assert "delivery.re8ch.com/removal-condition" not in annotations
        assert "delivery.re8ch.com/temporary-registry-exception" not in annotations
