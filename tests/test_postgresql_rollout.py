import ast
import re
import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
AI_IMAGE = "registry.re8ch.com/image/re8ch-ai-operations@sha256:77cff2d86573d72b80051bc6aa46105f8763a99868e204a2a56a938517476625"
AI_SOURCE_REVISION = "200c747eba7cfb9163fbd4d4aa10a0af20438327"
AI_RELEASE_RUN = "https://github.com/re8ch/service-backend/actions/runs/46981816288"
POSTGRESQL_IMAGE = "registry.re8ch.com/image/re8ch-postgresql-provider@sha256:740dc318d8df8347ad73dffe198f4a33d26806132fed967b019f19b9e7171ab8"
POSTGRESQL_SOURCE_REVISION = "1ad27ccec951717b92f7afb51313286e727a3d23"
POSTGRESQL_RELEASE_RUN = "https://github.com/re8ch/service-backend/actions/runs/46268130589"
POSTGRESQL_RELEASE = "observability-chart-birfucate-metering-postgresql-provider"
FENCED_TENANT_RELEASE = "observability-chart-birfucate-metering-tenant-infrastructure"
AGENT_FEDERATION_RELEASE = "observability-chart-birfucate-metering-agent-federation"
AGENT_TOWN_SUPERVISOR_RELEASE = "observability-chart-birfucate-metering-agent-town-supervisor"


def reviewed_tenant_mcp_image():
    source = (ROOT / "operations/releases/lock_chart_runtimes.py").read_text()
    assignments = [
        node.value.value if isinstance(node.value, ast.Constant) else None
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "tenant_mcp_image"
                for target in node.targets)
    ]
    assert len(assignments) == 1, "expected exactly one reviewed tenant_mcp_image assignment"
    image = assignments[0]
    assert isinstance(image, str) and re.fullmatch(
        r"registry\.re8ch\.com/image/re8ch-tenant-mcp@sha256:[0-9a-f]{64}", image
    ), "reviewed tenant_mcp_image must be one immutable Harbor digest"
    return image


def production_values():
    documents = [item for item in yaml.safe_load_all((ROOT / "clusters/re8ch/resources.yaml").read_text()) if item]
    release = next(item for item in documents if item.get("kind") == "HelmRelease"
                   and item["metadata"]["name"] == "birfucate-metering")
    return release["spec"]["values"]


def test_production_promotes_exact_verified_provider_images():
    platform = production_values()["tenantPlatform"]
    assert platform["image"] == AI_IMAGE
    assert platform["provider"]["image"] == AI_IMAGE
    assert platform["postgresqlProvider"] == {
        "enabled": True,
        "image": POSTGRESQL_IMAGE,
        "primaryHost": "pg-re8ch-primary.pigsty-external.svc.cluster.local",
    }


def test_chart_preserves_postgresql_authority_ownership(tmp_path):
    values = production_values()
    values["tenantPlatform"]["tenantAPI"]["image"] = (
        "ghcr.io/re8ch/service-backend-tenant-mcp@sha256:"
        "ea7c49e57ea831b58ce58ebf47d84d17373ae15e644898687c5a642c6a3dc0f3"
    )
    values_path = tmp_path / "values.yaml"
    values_path.write_text(yaml.safe_dump(values, sort_keys=False))
    rendered = subprocess.check_output([
        "helm", "template", "birfucate-metering",
        str(ROOT / "clusters/re8ch/charts/birfucate-metering"),
        "--namespace", "observability-ai", "--include-crds", "-f", str(values_path),
    ], text=True)
    documents = [item for item in yaml.safe_load_all(rendered) if item]
    instances = {
        (item["spec"]["tenantRef"], item["metadata"]["name"], item["metadata"]["namespace"])
        for item in documents
        if item.get("kind") == "TenantServiceInstance"
        and item.get("spec", {}).get("serviceClass") == "database.postgresql.shared.v1"
        and item["metadata"]["name"] != "mcp-catalog-runtime"
    }
    assert instances == {
        ("re8ch", "pg-re8ch", "re8ch-default"),
        ("admin", "pg-identity", "tenant-infrastructure"),
        ("admin", "pg-billing", "tenant-infrastructure"),
    }
    deployment = next(item for item in documents if item.get("kind") == "Deployment"
                      and item["metadata"]["name"] == "postgresql-provider")
    assert deployment["spec"]["template"]["spec"]["containers"][0]["image"] == POSTGRESQL_IMAGE
    state_role = next(item for item in documents if item.get("kind") == "Role"
                      and item["metadata"]["name"] == "postgresql-provider-re8ch-binding-state")
    assert state_role["metadata"]["namespace"] == "re8ch-default"
    assert state_role["rules"] == [{"apiGroups": [""], "resources": ["secrets"],
                                    "resourceNames": ["re8ch-commerce-db-credentials"], "verbs": ["patch"]}]


def test_locked_renders_retain_postgresql_provider_source_evidence():
    for source in sorted((ROOT / "releases").glob("observability-chart-birfucate-metering*/source.yaml")):
        lock = yaml.safe_load(source.read_text())
        if source.parent.name == AGENT_FEDERATION_RELEASE:
            assert lock["spec"]["imageSourceEvidence"] == [{
                "image": "registry.re8ch.com/image/re8ch-ai-operations@sha256:7a775cd3f6770666e331849198040797e479ed2b46f63aa235d863d67738cf7f",
                "releaseRun": "https://github.com/re8ch/service-backend/actions/runs/47216701697",
                "sourceRepository": "https://github.com/re8ch/service-backend",
                "sourceRevision": "fb6d52bc7d3ef72c9042726f59cfebe157557986",
            }]
            continue
        assert lock["spec"]["imageSourceEvidence"] == [{
            "image": AI_IMAGE,
            "releaseRun": AI_RELEASE_RUN,
            "sourceRepository": "https://github.com/re8ch/service-backend",
            "sourceRevision": AI_SOURCE_REVISION,
        }, {
            "image": POSTGRESQL_IMAGE,
            "releaseRun": POSTGRESQL_RELEASE_RUN,
            "sourceRepository": "https://github.com/re8ch/service-backend",
            "sourceRevision": POSTGRESQL_SOURCE_REVISION,
        }]


def release_objects(name):
    return [item for item in yaml.safe_load_all(
        (ROOT / "releases" / name / "resources.yaml").read_text()) if item]


def object_identity(item):
    api = item["apiVersion"].split("/", 1)[0] if "/" in item["apiVersion"] else "core"
    return f'{api}/{item["kind"]}/{item["metadata"]["namespace"]}/{item["metadata"]["name"]}'


def test_provider_release_has_zero_fenced_agent_runtime_overlap():
    provider_objects = release_objects(POSTGRESQL_RELEASE)
    fenced_objects = release_objects(FENCED_TENANT_RELEASE)
    provider_inventory = {object_identity(item) for item in provider_objects}
    fenced_inventory = {object_identity(item) for item in fenced_objects}

    assert provider_inventory == {
        "apps/Deployment/tenant-infrastructure/postgresql-provider",
    }
    assert provider_inventory.isdisjoint(fenced_inventory)
    deployment = provider_objects[0]
    assert deployment["spec"]["template"]["spec"]["containers"][0]["image"] == POSTGRESQL_IMAGE

    contract = yaml.safe_load((ROOT / "contracts" / f"{POSTGRESQL_RELEASE}.yaml").read_text())
    assert contract["spec"]["target"] == {"cluster": "re8ch", "namespace": "tenant-infrastructure"}
    assert contract["spec"]["authorization"] == {
        "fieldManager": f"re8ch-release/{POSTGRESQL_RELEASE}",
        "resources": ["apps/Deployment"],
        "objectNames": ["postgresql-provider"],
        "allowClusterScoped": False,
        "requireExisting": True,
        "forceConflictObjects": [],
    }


def test_tenant_mcp_release_is_a_bounded_runtime_and_compatibility_route():
    tenant_mcp_objects = release_objects(FENCED_TENANT_RELEASE)
    tenant_mcp_inventory = {object_identity(item) for item in tenant_mcp_objects}

    assert tenant_mcp_inventory == {
        "apps/Deployment/tenant-infrastructure/tenant-api",
        "gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/tenant-plugin-mcp",
    }
    deployment = next(item for item in tenant_mcp_objects if item["kind"] == "Deployment")
    assert deployment["spec"]["template"]["spec"]["containers"][0]["image"] == reviewed_tenant_mcp_image()

    contract = yaml.safe_load((ROOT / "contracts" / f"{FENCED_TENANT_RELEASE}.yaml").read_text())
    assert contract["spec"]["target"] == {"cluster": "re8ch", "namespace": "tenant-infrastructure"}
    assert contract["spec"]["authorization"] == {
        "fieldManager": f"re8ch-release/{FENCED_TENANT_RELEASE}",
        "resources": ["apps/Deployment", "gateway.networking.k8s.io/HTTPRoute"],
        "objectNames": ["tenant-api", "tenant-plugin-mcp"],
        "allowClusterScoped": False,
        "requireExisting": True,
        "forceConflictObjects": [
            "apps/Deployment/tenant-infrastructure/tenant-api",
            "gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/tenant-plugin-mcp",
        ],
    }


def test_agent_federation_release_is_a_bounded_controller_cohort():
    objects = release_objects(AGENT_FEDERATION_RELEASE)
    inventory = {object_identity(item) for item in objects}

    assert inventory == {
        "apps/Deployment/tenant-infrastructure/agent-federation-controller",
        "cilium.io/CiliumNetworkPolicy/tenant-infrastructure/agent-federation-controller",
        "networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-federation-controller",
        "core/Service/tenant-infrastructure/agent-federation-controller",
        "core/ServiceAccount/tenant-infrastructure/agent-federation-controller",
        "gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-federation-github-webhook",
    }
    deployment = next(item for item in objects if item["kind"] == "Deployment")
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "registry.re8ch.com/image/re8ch-ai-operations@sha256:7a775cd3f6770666e331849198040797e479ed2b46f63aa235d863d67738cf7f"
    assert container["command"] == ["python", "/app/agent_federation_controller.py"]
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert env["HTTP_PROXY"] == env["HTTPS_PROXY"] == (
        "http://identity-egress-gitops-headless.egress-fabric.svc.cluster.local:17893"
    )
    assert env["AGENT_FEDERATION_DISPATCH_CONCURRENCY"] == "8"
    assert ".svc.cluster.local" in env["NO_PROXY"]
    policy = next(item for item in objects if item["kind"] == "NetworkPolicy")
    assert policy["apiVersion"] == "networking.k8s.io/v1"
    assert policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    egress = policy["spec"]["egress"]
    assert {
        target["ipBlock"]["cidr"]
        for rule in egress for target in rule["to"] if "ipBlock" in target
    } == {"10.43.0.1/32", "10.43.0.10/32"}
    assert any(
        target.get("namespaceSelector", {}).get("matchLabels", {}).get(
            "kubernetes.io/metadata.name") == "egress-fabric"
        and target.get("podSelector", {}).get("matchLabels", {}).get(
            "app.kubernetes.io/name") == "identity-egress"
        for rule in egress for target in rule["to"]
    )
    assert "0.0.0.0/0" not in yaml.safe_dump(policy)
    gateway_policy = next(item for item in objects if item["kind"] == "CiliumNetworkPolicy")
    assert gateway_policy["spec"]["endpointSelector"] == {
        "matchLabels": {"app": "agent-federation-controller"},
    }
    assert gateway_policy["spec"]["ingress"] == [{
        "fromEntities": ["ingress"],
        "toPorts": [{"ports": [{"port": "8080", "protocol": "TCP"}]}],
    }]

    contract = yaml.safe_load((ROOT / "contracts" / f"{AGENT_FEDERATION_RELEASE}.yaml").read_text())
    assert contract["spec"]["target"] == {"cluster": "re8ch", "namespace": "tenant-infrastructure"}
    assert contract["spec"]["authorization"]["requireExisting"] is False
    assert contract["spec"]["authorization"]["allowClusterScoped"] is False
    assert contract["spec"]["authorization"]["objectNames"] == [
        "agent-federation-controller", "agent-federation-github-webhook",
    ]
    assert contract["spec"]["authorization"]["forceConflictObjects"] == [
        "apps/Deployment/tenant-infrastructure/agent-federation-controller",
        "cilium.io/CiliumNetworkPolicy/tenant-infrastructure/agent-federation-controller",
        "gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-federation-github-webhook",
    ]


def test_agent_town_supervisor_release_is_an_independent_bounded_cohort():
    objects = release_objects(AGENT_TOWN_SUPERVISOR_RELEASE)
    inventory = {object_identity(item) for item in objects}

    assert inventory == {
        "apps/Deployment/tenant-infrastructure/agent-town-supervisor",
        "networking.k8s.io/NetworkPolicy/tenant-infrastructure/agent-town-supervisor",
    }
    deployment = next(item for item in objects if item["kind"] == "Deployment")
    pod_spec = deployment["spec"]["template"]["spec"]
    container = pod_spec["containers"][0]
    assert pod_spec["automountServiceAccountToken"] is False
    assert container["image"] == AI_IMAGE
    assert container["command"] == ["python", "/app/agent_town_supervisor.py"]
    policy = next(item for item in objects if item["kind"] == "NetworkPolicy")
    assert policy["apiVersion"] == "networking.k8s.io/v1"
    assert policy["spec"]["policyTypes"] == ["Egress"]
    assert len(policy["spec"]["egress"]) == 2
    assert "ipBlock" not in yaml.safe_dump(policy)

    contract = yaml.safe_load((ROOT / "contracts" / f"{AGENT_TOWN_SUPERVISOR_RELEASE}.yaml").read_text())
    assert contract["spec"]["target"] == {"cluster": "re8ch", "namespace": "tenant-infrastructure"}
    assert contract["spec"]["authorization"] == {
        "fieldManager": f"re8ch-release/{AGENT_TOWN_SUPERVISOR_RELEASE}",
        "resources": ["apps/Deployment", "networking.k8s.io/NetworkPolicy"],
        "objectNames": ["agent-town-supervisor"],
        "allowClusterScoped": False,
        "requireExisting": True,
        "forceConflictObjects": [],
    }
