import importlib.util
import sys
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import compile_domain as compiler

def obj(kind='ConfigMap',api='v1',namespace='demo',name='demo',**extra):
    d={'apiVersion':api,'kind':kind,'metadata':{'name':name}}
    if namespace:d['metadata']['namespace']=namespace
    d.update(extra)
    return d

@pytest.mark.parametrize('item,reason',[
    (obj('Role','rbac.authorization.k8s.io/v1'),'platform-owned-rbac'),
    (obj('RoleBinding','rbac.authorization.k8s.io/v1'),'platform-owned-rbac'),
    (obj('Job','batch/v1'),'one-shot-job-platform-owned'),
    (obj('Secret',data={'token':'not-a-real-credential'}),'secret-provisioning'),
    (obj(data={'config':'ENC[AES256_GCM,data:opaque]'}),'restricted-cloud-decryption'),
    (obj('HelmRelease','helm.toolkit.fluxcd.io/v2'),'helm-render'),
    (obj('Namespace',namespace=None),'cluster-scoped-bootstrap'),
    (obj('Deployment','apps/v1',spec={'template':{'spec':{'containers':[{'name':'app','image':'repo/app:latest'}]}}}),'image-digest-required'),
    (obj('Unregistered','unregistered.example/v1'),'custom-resource-access-required'),
])
def test_unpublishable_objects_are_visible_deferred_work(item,reason):
    assert compiler.classify(item,set())==reason

def test_existing_release_remains_single_writer():
    item=obj();ident=compiler.object_identity(item)
    assert compiler.classify(item,{ident})=='existing-release-contract'
    assert compiler.classify(item,set()) is None

def test_selectorless_service_endpoints_are_publishable():
    endpoints=obj('Endpoints', subsets=[{'addresses':[{'ip':'192.0.2.1'}], 'ports':[{'port':9630}]}])
    assert compiler.classify(endpoints,set()) is None
    assert compiler.PLURALS['Endpoints']=='endpoints'

def test_long_namespace_names_do_not_collide():
    names=[compiler.release_name('a'*56+suffix) for suffix in ['-first','-other']]
    assert len(set(names))==2
    assert all(len(name)<=63 for name in names)


def test_runtime_profiles_cannot_write_rbac_or_escalate():
    import yaml
    access=list(yaml.safe_load_all((ROOT/'operations/releases/domain-access.yaml').read_text()))
    for role in access:
        if role['kind']!='Role':continue
        for rule in role['rules']:
            assert 'rbac.authorization.k8s.io' not in rule['apiGroups']
            assert not {'bind','escalate','impersonate'} & set(rule['verbs'])


def test_siren_readiness_and_customer_alerts_are_separate():
    import yaml
    from observe_runtime import runtime_checks
    release = 'observability-domain-observability-system'
    objects = list(yaml.safe_load_all((ROOT/'releases'/release/'resources.yaml').read_text()))
    contract = yaml.safe_load((ROOT/'contracts'/f'{release}.yaml').read_text())
    checks = runtime_checks(objects, contract)
    assert {c['kind'] for c in checks} == {'VMCluster', 'VLSingle', 'VTCluster', 'VMAlertmanager', 'VMAlert', 'VMAgent'}
    assert all(c['jsonPointer'] == '/status/updateStatus' and c['equals'] == 'operational' for c in checks)
    groups = next(o['spec']['groups'] for o in objects if o['kind'] == 'VMRule')
    alerts = {r['alert']: r for g in groups for r in g['rules'] if 'alert' in r}
    assert alerts['Re8chNodeInventoryNotReady']['labels']['severity'] == 'info'
    assert alerts['SirenCoreNodeNotReady']['labels']['severity'] == 'warning'
    # A failed node is degraded, never an error; lost output is the error.
    assert alerts['SirenNodeTookServicesDown']['labels']['severity'] == 'warning'
    for name in ('SirenClusterOutputLow', 'SirenServiceDown', 'SirenServicesDownTogether'):
        assert alerts[name]['labels']['severity'] == 'critical'
    assert 'unless' in alerts['SirenUnmatchedMetricsService']['expr']
    for name in ('SirenPigstyTargetMissing', 'SirenNetworkTargetMissing'):
        assert 'absent_over_time' in alerts[name]['expr']
        assert alerts[name]['labels']['signal_domain'] == 'coverage'


def test_telemetry_takeover_excludes_all_unrelated_objects():
    import yaml
    spec = yaml.safe_load((ROOT/'contracts/observability-domain-observability-system.yaml').read_text())['spec']
    assert spec['authorization']['requireExisting'] is True
    assert spec['lifecycle']['prune'] is False
    assert spec['authorization']['forceConflictObjects'] == [
        'core/ConfigMap/observability-system/re8ch-notification-receiver-catalog',
        'operator.victoriametrics.com/VMAlert/observability-system/re8ch',
        'operator.victoriametrics.com/VMAlertmanager/observability-system/re8ch-alertmanager',
        'operator.victoriametrics.com/VMPodScrape/observability-system/cilium-agent',
        'operator.victoriametrics.com/VMPodScrape/observability-system/cilium-envoy-gateway',
        'operator.victoriametrics.com/VMServiceScrape/observability-system/application-standard',
        'operator.victoriametrics.com/VMServiceScrape/observability-system/opencost-exporter',
        'operator.victoriametrics.com/VMServiceScrape/observability-system/opencost-kube-state-metrics',
        'operator.victoriametrics.com/VMServiceScrape/observability-system/victoria-logs',
    ]


def test_recording_stage_excludes_other_resources():
    path = ROOT / 'contracts/observability-domain-observability-system.yaml'
    stages = compiler.yaml.safe_load(compiler.compile_outputs()[path])['spec']['lifecycle']['stages']
    assert stages[0] == {'name': 'custom-resources', 'kinds': ['VMRule']}
    assert 'VMRule' not in stages[1]['kinds']


def test_partial_stages_preserve_full_inventory():
    import subprocess
    import yaml
    from unified_bundle import compile_bundle, COLLECTION_INVENTORY, GATEWAY_INVENTORY, GRAFANA_INVENTORY, SIREN_RELEASE, SIREN_INVENTORY
    contract = yaml.safe_load((ROOT / 'contracts' / (SIREN_RELEASE + '.yaml')).read_text())
    rendered = subprocess.check_output(['kubectl', 'kustomize', str(ROOT / 'releases' / SIREN_RELEASE)])
    _, manifest = compile_bundle(contract, rendered)
    assert manifest['stages'][-4:] == [
        {'name': 'gateway', 'inventory': list(GATEWAY_INVENTORY)},
        {'name': 'collection', 'inventory': list(COLLECTION_INVENTORY)},
        {'name': 'grafana', 'inventory': list(GRAFANA_INVENTORY)},
        {'name': 'siren', 'inventory': list(SIREN_INVENTORY)},
    ]
    assert sorted(ref for stage in manifest['stages'] for ref in stage['inventory']) == manifest['inventory']


def test_log_collector_and_alert_state_configuration():
    import yaml
    path = ROOT / 'releases/observability-domain-observability-system/resources.yaml'
    objects = {(d['kind'], d['metadata']['name']): d['spec'] for d in yaml.safe_load_all(path.read_text())
               if d['kind'] in {'VLAgent', 'VMAlert'}}
    assert {t['key'] for t in objects['VLAgent', 're8ch']['tolerations']} == {
        'node-role.kubernetes.io/control-plane', 'storage.re8ch.com/coordinator',
        'scheduling.re8ch.com/capacity-window'}
    alert = objects['VMAlert', 're8ch']
    assert alert['remoteRead']['url'] == alert['remoteWrite']['url']


def test_cilium_scrape_covers_agent_and_hubble_listeners():
    import yaml
    path = ROOT / 'releases/observability-domain-observability-system/resources.yaml'
    scrape, = [d for d in yaml.safe_load_all(path.read_text())
               if d['kind'] == 'VMPodScrape' and d['metadata']['name'] == 'cilium-agent']
    found = {}
    for endpoint in scrape['spec']['podMetricsEndpoints']:
        labels = {r['targetLabel']: r['replacement'] for r in endpoint['relabelConfigs'] if 'replacement' in r}
        found[labels['service']] = (labels['__address__'], labels.get('job'))
    # Alerts read up{service="cilium-agent"} and up{job="hubble-metrics"}.
    assert found == {'cilium-agent': ('${1}:9962', None), 'hubble': ('${1}:9965', 'hubble-metrics')}

def test_record_only_routing():
    import yaml
    path = ROOT / 'releases/observability-domain-observability-system/resources.yaml'
    objects = list(yaml.safe_load_all(path.read_text()))
    manager = next(d['spec'] for d in objects if d['kind'] == 'VMAlertmanager')
    assert manager['configSecret'] == ''
    config = yaml.safe_load(manager['configRawYaml'])
    guard, info, urgent, action = config['route']['routes']
    assert guard['receiver'] == info['receiver'] == 'secretary-record-only'
    assert info['matchers'] == ['severity="info"']
    assert urgent['receiver'] == 'incidentrelay-critical'
    assert config['route']['receiver'] == 'secretary-record-only'
    assert action['receiver'] == 'incidentrelay-warning'
    assert 'SirenP0ServiceDown' in urgent['matchers'][0]
    assert 'SirenErrorBudgetBurnFast' in action['matchers'][0]
    assert 'alertname' not in action['group_by']
    for r in config['receivers']:
        hooks = r['webhook_configs']
        assert 'secretary-alertmanager-intake.' in hooks[0]['url']
        assert all(h['send_resolved'] for h in hooks)
        if r['name'] == info['receiver']:
            assert len(hooks) == 1
        else:
            assert 'incidentrelay.' in hooks[1]['url']
    rules = {r['alert']:r for d in objects if d['kind']=='VMRule' for g in d['spec']['groups'] for r in g['rules'] if 'alert' in r}
    for name in ('Re8chNodeInventoryNotReady','SirenNodeAnomaly','SirenNodeAnomalySevere','SirenNotReadyNodeFilesystemCritical'):
        assert name in guard['matchers'][0]
        assert rules[name]['labels']['severity'] == 'info'
    assert 'SirenNodeTookServicesDown' not in guard['matchers'][0]
