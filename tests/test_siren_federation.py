import json
from pathlib import Path
import yaml

ROOT = Path(__file__).parents[1]
objects = list(yaml.safe_load_all((ROOT / 'releases/observability-domain-grafana/resources.yaml').read_text()))
data = next(x['data'] for x in objects if x['metadata']['name']=='re8ch-grafana-dashboard-providers')
pod = next(x['spec']['template']['spec'] for x in objects if x['kind']=='Deployment' and x['metadata']['name']=='re8ch-grafana')


def test_native_organization_scope():
    init = next(x for x in pod['initContainers'] if x['name']=='siren-federation')
    assert 'default_transaction_read_only=on' in next(x['value'] for x in init['env'] if x['name']=='PGOPTIONS')
    assert 'orgId: $org' in init['command'][-1]
    sql = data['siren.sql']
    assert 'SELECT DISTINCT o.id' in sql and 'o.id > 1' in sql
    assert 'oauth_generic_oauth' in sql and 'per_subject = 1' in sql and 'per_user = 1' in sql
    assert not any(field in sql for field in ['oauth_access_token','oauth_refresh_token','email','login'])
    assert 'orgId: 1' in data['dashboards.yaml']
    board = json.loads(data['siren.json'])
    assert len(board['panels']) == 8
    for panel in board['panels']:
        assert panel['datasource']['uid'] in sql
        assert panel['targets'][0]['expr']


def test_existing_configmap_volume_keeps_its_type():
    volumes = {v['name']: v for v in pod['volumes']}
    assert volumes['dashboards']['configMap']['name'] == 're8ch-grafana-dashboard-providers'
    assert 'emptyDir' in volumes['generated-providers']
    for c in pod['initContainers'] + pod['containers']:
        assert all(v['name'] in volumes for v in c['volumeMounts'])


def test_provider_projection_matches_deployment():
    import hashlib
    payload = ''.join(data[k] for k in ('siren.sql', 'siren.json', 'dashboards.yaml'))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    init = next(x for x in pod['initContainers'] if x['name']=='siren-federation')
    assert f'expected={digest}' in init['command'][-1]
