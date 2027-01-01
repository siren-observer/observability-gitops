import json
from pathlib import Path
from types import SimpleNamespace
import pytest
import yaml
from test_ssa_release_executor import prepare, executor, NOW, canonical, digest, compile_bundle, rendered
from profile import replay_matrix, replay_provenance, REPOSITORY, WORKFLOW, ENVIRONMENT, AUDIENCE, SIGNER, REPLAY_AUDIENCE

ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('fault',[None,'missing','unhealthy','blocked','digest','reference','inventory','force','rollback','actual-audience'])
def test_replay_requires_exact_healthy_acceptance(tmp_path,monkeypatch,fault):
    c,op,bundle=prepare(tmp_path,sequence=2)
    c['spec']['authorityDomain']='observability-metering'
    c['spec']['provenance'].update(repository=REPOSITORY,workflow=WORKFLOW,environment=ENVIRONMENT,audience=AUDIENCE,signer=SIGNER)
    archive,manifest=compile_bundle(c,rendered());bundle.write_bytes(archive)
    op['contractDigest']=digest(canonical(c))
    op['bundle'].update(reference='oci://ghcr.io/siren-observer/observability-gitops-release/demo',digest=digest(archive),payloadDigest=digest(archive),signer=SIGNER)
    op['github'].update(replay_provenance(c))
    op['previousApprovedDigest']=digest(archive)
    state=dict(releaseId='demo',sequence=1,healthyDigest=digest(archive),appliedDigest=digest(archive),payloadDigest=digest(archive),bundleReference=op['bundle']['reference'],inventoryDigest=op['inventoryDigest'])
    if fault=='missing':state=None;op['sequence']=1
    elif fault=='unhealthy':state['healthyDigest']='sha256:'+'0'*64
    elif fault=='blocked':state['blocked']=True
    elif fault=='digest':op['bundle']['digest']='sha256:'+'0'*64
    elif fault=='reference':op['bundle']['reference']='oci://registry.example/attacker'
    elif fault=='inventory':state['inventoryDigest']='sha256:'+'0'*64
    elif fault=='force':op['forceConflictObjects']=['apps/Deployment/demo/demo']
    elif fault=='rollback':op['action']='rollback'
    elif fault=='actual-audience':monkeypatch.setenv('EXECUTOR_AUDIENCE',AUDIENCE)
    store=SimpleNamespace(result=lambda _:None,state=lambda:state)
    if fault:
        with pytest.raises((executor.Rejected,ValueError)):executor.Executor(now=lambda:NOW).validate(c,op,bundle,store)
    else:assert executor.Executor(now=lambda:NOW).validate(c,op,bundle,store)[0]['releaseId']=='demo'


def test_replay_accepts_accepted_bundle_after_non_inventory_contract_hardening(tmp_path):
    c,op,bundle=prepare(tmp_path,sequence=2)
    c['spec']['authorityDomain']='observability-metering'
    c['spec']['provenance'].update(repository=REPOSITORY,workflow=WORKFLOW,environment=ENVIRONMENT,audience=AUDIENCE,signer=SIGNER)
    archive,_=compile_bundle(c,rendered());bundle.write_bytes(archive)
    accepted_contract_digest=digest(canonical(c))

    # Tightening authorization changes the contract digest but does not change
    # the immutable accepted payload or inventory.
    c['spec']['authorization']['forceConflictObjects']=[]
    op['contractDigest']=digest(canonical(c))
    assert op['contractDigest'] != accepted_contract_digest
    op['bundle'].update(reference='oci://ghcr.io/siren-observer/observability-gitops-release/demo',digest=digest(archive),payloadDigest=digest(archive),signer=SIGNER)
    op['github'].update(replay_provenance(c))
    op['previousApprovedDigest']=digest(archive)
    state=dict(releaseId='demo',sequence=1,healthyDigest=digest(archive),appliedDigest=digest(archive),payloadDigest=digest(archive),bundleReference=op['bundle']['reference'],inventoryDigest=op['inventoryDigest'])
    store=SimpleNamespace(result=lambda _:None,state=lambda:state)

    manifest,_,_=executor.Executor(now=lambda:NOW).validate(c,op,bundle,store)
    assert manifest['contractDigest']==accepted_contract_digest


def test_publisher_remains_bound_to_complete_current_contract(tmp_path):
    c,op,bundle=prepare(tmp_path)
    archive,_=compile_bundle(c,rendered());bundle.write_bytes(archive)
    c['spec']['authorization']['forceConflictObjects']=[]
    op['contractDigest']=digest(canonical(c))
    op['bundle']['payloadDigest']=digest(archive)

    with pytest.raises(executor.Rejected,match='another contract'):
        executor.Executor(now=lambda:NOW).validate(c,op,bundle,SimpleNamespace(result=lambda _:None,state=lambda:None))

def test_matrix_and_workflow_have_no_publishing_inputs(monkeypatch):
    monkeypatch.chdir(ROOT)
    matrix=replay_matrix()
    # The four handoffs are excluded from all accepted-bundle replay.
    prefix = 'observability-chart-birfucate-metering'
    fenced = {prefix + suffix for suffix in ('', '-tenant-infrastructure', '-agent-town-supervisor', '-postgresql-provider')}
    inventory = {p.stem for p in (ROOT/'contracts').glob('observability-*.yaml')}
    assert fenced <= inventory
    assert 'observability-domain-flux-system' not in inventory
    assert len(matrix) == 18
    assert {row['release-id'] for row in matrix} == inventory - fenced
    assert all(p['audience']==REPLAY_AUDIENCE for p in matrix)
    text=(ROOT/'.github/workflows/observability-metering-reconcile.yml').read_text()
    workflow=yaml.safe_load(text)
    triggers=workflow.get('on',workflow.get(True))
    assert set(triggers['workflow_dispatch']['inputs']) == {'delivery_id', 'inject_governance_secrets'}
    assert triggers['schedule']==[{'cron':'17 5 * * *'}]
    assert set(triggers)=={'schedule','workflow_dispatch'}
    assert '--replay-only' in text and 'accepted-bundle' in text
    publisher=yaml.safe_load((ROOT/'.github/workflows/static-release.yml').read_text())
    assert publisher['concurrency']['group']=='observability-metering-static-release-${{ inputs.contract }}'
    assert publisher['jobs']['execute']['concurrency']==workflow['jobs']['reconcile']['concurrency']=={'group':'observability-metering-runtime-write','queue':'max','cancel-in-progress':False}
    assert 'packages: write' not in text
    assert 'gitops artifact push' not in text and 'cosign sign' not in text and 'compile_' not in text
