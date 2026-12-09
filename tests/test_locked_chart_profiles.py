from pathlib import Path
import json
import sys
import shutil
import pytest
import yaml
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
    assert 'observability-chart-birfucate-metering-postgresql-provider' in replay_releases
    assert 'observability-chart-birfucate-metering-tenant-infrastructure' not in replay_releases
    assert 'observability-chart-birfucate-metering-agent-federation' in replay_releases
    assert 'observability-chart-birfucate-metering-agent-town-supervisor' not in replay_releases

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

def test_broker_forward_promotion_isolated_and_exact_takeover():
    name='observability-chart-birfucate-metering-agent-federation'
    image='registry.re8ch.com/image/re8ch-ai-operations@sha256:142f560db3c00fc991744134f070dd74d4b8c95e826992e8b41613676c23b67c'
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
    assert env['AGENT_FEDERATION_DISPATCH_CONCURRENCY']['value'] == '16'
    assert env['GITHUB_COLLABORATION_WEBHOOK_SECRET']['valueFrom']['secretKeyRef']['optional'] is True
    route=next(d for d in docs if d['kind']=='HTTPRoute')
    assert '/hooks/github-app' in json.dumps(route)
    evidence=yaml.safe_load((release/'source.yaml').read_text())['spec']['imageSourceEvidence']
    assert evidence==[{'image':image,'releaseRun':'https://github.com/re8ch/service-backend/actions/runs/47825391253','sourceRepository':'https://github.com/re8ch/service-backend','sourceRevision':'e254e827cea401122e767ad7d781bf85583f843a'}]
    contract=yaml.safe_load((ROOT/'contracts'/f'{name}.yaml').read_text())
    assert set(contract['spec']['authorization']['forceConflictObjects'])=={
        'apps/Deployment/tenant-infrastructure/agent-federation-controller',
        'cilium.io/CiliumNetworkPolicy/tenant-infrastructure/agent-federation-controller',
        'gateway.networking.k8s.io/HTTPRoute/tenant-infrastructure/agent-federation-github-webhook'}
    assert all(d['metadata']['name'] in {'agent-federation-controller','agent-federation-github-webhook'} for d in docs)
    other=ROOT/'releases/observability-chart-birfucate-metering-tenant-infrastructure/resources.yaml'
    assert image not in other.read_text()
    profile.validate_contract(ROOT/'contracts'/f'{name}.yaml')


@pytest.mark.parametrize('retired', ['observability-chart-birfucate-metering-tenant-infrastructure', 'observability-chart-birfucate-metering-agent-town-supervisor'])
def test_handed_off_releases_are_excluded_and_direct_publication_rejects(retired):
    assert profile.WRITE_FENCED=={'observability-chart-birfucate-metering-tenant-infrastructure', 'observability-chart-birfucate-metering-agent-town-supervisor'}
    actual={item['release-id'] for item in profile.replay_matrix()}
    expected={path.stem for path in (ROOT/'contracts').glob('observability-*.yaml')} - profile.WRITE_FENCED
    assert actual==expected
    import subprocess
    result=subprocess.run([sys.executable,str(ROOT/'operations/releases/profile.py'),
                           '--contract',str(ROOT/'contracts'/f'{retired}.yaml')],
                          capture_output=True,text=True)
    assert result.returncode!=0 and 'handed off to agent-runtime exact authority' in result.stderr
    assert result.stdout==''
