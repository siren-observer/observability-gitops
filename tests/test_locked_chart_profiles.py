from pathlib import Path
import json
import sys
import shutil
import subprocess

import pytest
import yaml

from operations.releases.install_profile import LOCK, compile_profile
from operations.releases.unified_bundle import canonical, digest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import profile
from compile_chart_access import outputs

def test_chart_runtime_contains_no_secret_rbac_or_cluster_authority():
    files=outputs()
    access=list(yaml.safe_load_all(files[ROOT/'operations/releases/chart-access.yaml']))
    for d in access:
        for rule in d.get('rules',[]):
            assert 'rbac.authorization.k8s.io' not in rule['apiGroups']
            assert 'secrets' not in rule['resources']
            assert not {'bind','escalate','impersonate','delete'} & set(rule['verbs'])
    releases=json.loads(files[ROOT/'operations/releases/chart-releases.json'])
    assert len(releases)==11
    assert sum(r['objects'] for r in releases)==34

    replay_releases={item['release-id'] for item in profile.replay_matrix()}
    assert replay_releases.isdisjoint(RETIRED)
    retired_roles = {
        obj['metadata']['name']: obj['rules'] for obj in access
        if obj['kind'] == 'Role' and obj['metadata']['name'] in RETIRED
    }
    assert retired_roles.keys() == RETIRED
    for rules in retired_roles.values():
        assert rules and all(rule['verbs'] == ['get'] for rule in rules)
    assert 'observability-chart-birfucate-metering-agent-federation' in replay_releases

def test_changed_chart_values_require_new_locked_render(tmp_path,monkeypatch):
    name='observability-chart-incidentrelay'
    (tmp_path/'contracts').mkdir()
    shutil.copy(ROOT/'contracts'/f'{name}.yaml',tmp_path/'contracts'/f'{name}.yaml')
    shutil.copytree(ROOT/'releases'/name,tmp_path/'releases'/name)
    monkeypatch.setattr(profile,'ROOT',tmp_path)
    monkeypatch.setattr(profile,'CONTRACT_ROOT',tmp_path/'contracts')
    values=tmp_path/'releases'/name/'values.yaml'
    values.write_text(values.read_text()+'\nunreviewedChange: true\n')
    with pytest.raises(ValueError,match='values digest mismatch'):
        profile.validate_contract(tmp_path/'contracts'/f'{name}.yaml')

def test_admin_adoption_list_is_reviewed_and_locked_without_core_namespaces():
    values=yaml.safe_load((ROOT/'releases/observability-chart-birfucate-metering/values.yaml').read_text())
    admin=next(item for item in values['tenantPlatform']['tenants'] if item['name']=='admin')
    adopted=set(admin['namespacePolicy']['adoptedNamespaces'])
    assert {'tenant-infrastructure','toolhive-system','observability-system','rook-ceph','flux-system'} <= adopted
    assert not {'default','kube-system','kube-public','kube-node-lease'} & adopted
    assert admin['namespacePolicy']['maxNamespaces'] == 100


def test_broker_forward_promotion_isolated_and_exact_takeover():
    name='observability-chart-birfucate-metering-agent-federation'
    image='registry.re8ch.com/image/re8ch-ai-operations@sha256:57fda628aa4d1902e55b18b053d4d53f1cbf93d2d5bb5eee640d50ccb0484f62'
    source=list(yaml.safe_load_all((ROOT/'clusters/re8ch/resources.yaml').read_text()))
    values=next(d for d in source if d and d['kind']=='HelmRelease' and d['metadata']['name']=='birfucate-metering')['spec']['values']['tenantPlatform']
    assert values['agentFederation']['image']==image
    assert values['image']==values['provider']['image']
    assert values['image']!=image
    release=ROOT/'releases'/name
    docs=list(yaml.safe_load_all((release/'resources.yaml').read_text()))
    deployment=next(d for d in docs if d['kind']=='Deployment')
    assert deployment['metadata']['name']=='agent-federation-controller'
    container=deployment['spec']['template']['spec']['containers'][0]
    assert container['image']==image
    env={e['name']:e for e in container['env']}
    assert env['ALIGNMENT_DISPATCH']['value'] == 'enabled'
    assert env['AGENT_FEDERATION_DISPATCH_CONCURRENCY']['value'] == '8'
    assert env['GITHUB_COLLABORATION_WEBHOOK_SECRET']['valueFrom']['secretKeyRef']['optional'] is True
    route=next(d for d in docs if d['kind']=='HTTPRoute')
    assert '/hooks/github-app' in json.dumps(route)
    assert '/hooks/agent-federation/push' in json.dumps(route)
    sync=deployment['spec']['template']['spec']['containers'][1]
    assert sync['name']=='push-subscriptions' and sync['image']==image
    assert 'GITHUB_GOVERNANCE_PRIVATE_KEY' not in env
    assert 'GITHUB_DELIVERY_PRIVATE_KEY' not in json.dumps(sync)
    for org in ('pillars-infra', 'strata-silica'):
        path = f'/alignment/{org}/mcp'
        rule, = [r for r in route['spec']['rules'] if r['matches'] == [{'path': {'type': 'Exact', 'value': '/agents' + path}}]]
        assert rule['filters'][0]['urlRewrite']['path'] == {'type': 'ReplaceFullPath', 'replaceFullPath': path}
        assert rule['backendRefs'] == [{'name': 'agent-federation-controller', 'port': 80}]
    evidence=yaml.safe_load((release/'source.yaml').read_text())['spec']['imageSourceEvidence']
    assert evidence==[{'image':image,'releaseRun':'https://github.com/re8ch/service-backend/actions/runs/51990116360','sourceRepository':'https://github.com/re8ch/service-backend','sourceRevision':'800eafc0a76ee99ecf0d8b0bdb360c9f99596fab'}]
    contract=yaml.safe_load((ROOT/'contracts'/f'{name}.yaml').read_text())
    assert set(contract['spec']['authorization']['forceConflictObjects'])=={
        'apps/Deployment/tenant-infrastructure/agent-federation-controller',
        'cilium.io/CiliumNetworkPolicy/tenant-infrastructure/agent-federation-controller',
        'gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-federation-github-webhook'}
    assert all(d['metadata']['name'] in {'agent-federation-controller','agent-federation-github-webhook'} for d in docs)
    other=ROOT/'releases/observability-chart-birfucate-metering-tenant-infrastructure/resources.yaml'
    assert image not in other.read_text()
    profile.validate_contract(ROOT/'contracts'/f'{name}.yaml')


RETIRED = {
    'observability-chart-birfucate-metering',
    'observability-chart-birfucate-metering-tenant-infrastructure',
    'observability-chart-birfucate-metering-agent-town-supervisor',
    'observability-chart-birfucate-metering-postgresql-provider',
}


@pytest.mark.parametrize('retired', sorted(RETIRED))
def test_handed_off_releases_are_excluded_and_direct_publication_rejects(retired):
    assert profile.WRITE_FENCED == RETIRED
    actual={item['release-id'] for item in profile.replay_matrix()}
    expected={path.stem for path in (ROOT/'contracts').glob('observability-*.yaml')} - profile.WRITE_FENCED
    assert actual==expected
    result=subprocess.run([sys.executable,str(ROOT/'operations/releases/profile.py'),
                           '--contract',str(ROOT/'contracts'/f'{retired}.yaml')],
                          capture_output=True,text=True)
    assert result.returncode!=0 and 'handed off to independent product authority' in result.stderr
    assert result.stdout==''


def test_provider_lock_matches_reviewed_release_inputs():
    pins = json.loads(LOCK.read_text())
    for component, suffix in {
        "victoria-metrics-operator": "chart-victoria-metrics-operator",
        "opentelemetry-operator": "chart-re8ch-opentelemetry-operator",
        "kube-state-metrics": "kube-state-metrics",
        "incidentrelay": "chart-incidentrelay",
    }.items():
        contract = ROOT / f"contracts/observability-{suffix}.yaml"
        source = yaml.safe_load(contract.read_text())["spec"]["source"]
        assert pins[component] == source["chartOCI"]
        assert source["revision"] == "helm-oci@" + pins[component].split("@")[1]
    resources = ROOT / "releases/observability-domain-grafana/resources.yaml"
    images = {
        container["image"]
        for obj in yaml.safe_load_all(resources.read_text())
        if obj and obj["kind"] == "Deployment"
        for container in obj["spec"]["template"]["spec"]["containers"]
    }
    for component in ("grafana", "grafana-image-renderer", "postgres"):
        assert pins[component] in images


@pytest.mark.parametrize("name", ["full-stack", "integration"])
def test_portable_plan_excludes_customer_bindings(name):
    catalog = json.loads((ROOT / "customers/customers.json").read_text())
    customers = {entry["id"] for entry in catalog["customers"]}
    assert {"re8ch", "atlantic"} <= customers
    encoded = subprocess.check_output(
        [sys.executable, "-m", "operations.releases.install_profile", "--profile", name],
        cwd=ROOT,
    )
    result = json.loads(encoded)
    assert encoded == canonical(compile_profile(name, json.loads(LOCK.read_text())))
    assert all(customer.lower() not in encoded.decode().lower() for customer in customers)
    plan = result["plan"]
    assert result["planDigest"] == digest(canonical(plan))
    assert plan["profile"] == name
    if name == "integration":
        assert plan["providerInputs"] == {}
        assert plan["requiredCustomerResources"] == {}
        assert plan["requiredExternalInterfaces"] == plan["verifyInterfaces"]
    else:
        assert plan["providerInputs"] == json.loads(LOCK.read_text())
        assert plan["requiredExternalInterfaces"] == ["secretary"]
        resources = ROOT / "releases/observability-domain-observability-system/resources.yaml"
        kinds = {obj["kind"] for obj in yaml.safe_load_all(resources.read_text()) if obj}
        required = plan["requiredCustomerResources"]
        assert set(required) == {"metrics", "logs", "traces", "alerting", "collection"}
        assert all(group and set(group) <= kinds for group in required.values())


def test_install_profile_rejects_unreviewed_scope_and_mutable_inputs():
    pins = json.loads(LOCK.read_text())
    with pytest.raises(ValueError, match="unsupported"):
        compile_profile("custom", pins)
    with pytest.raises(ValueError, match="inventory"):
        compile_profile("full-stack", {**pins, "target": "unexpected"})
    with pytest.raises(ValueError, match="inventory"):
        compile_profile("full-stack", {})
    for ref in ("docker.io/grafana/grafana:latest", pins["postgres"], pins["grafana"][:-1]):
        with pytest.raises(ValueError, match="immutable"):
            compile_profile("full-stack", {**pins, "grafana": ref})
