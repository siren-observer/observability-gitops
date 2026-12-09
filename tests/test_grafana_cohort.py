from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_grafana_is_independent_of_unhealthy_fair_value_workload():
    objects = list(yaml.safe_load_all((ROOT / 'releases/observability-domain-grafana/resources.yaml').read_text()))
    assert len(objects) == 15
    deployments = [obj for obj in objects if obj['kind'] == 'Deployment']
    assert {obj['metadata']['name'] for obj in deployments} == {'re8ch-grafana', 're8ch-grafana-renderer', 're8ch-grafana-postgresql'}
    assert all(obj['metadata']['namespace'] == 'observability-system' for obj in objects)
    assert all('@sha256:' in container['image'] for obj in deployments for container in obj['spec']['template']['spec']['containers'])
    grafana = next(obj for obj in deployments if obj['metadata']['name'] == 're8ch-grafana')
    oauth_env = {item['name']: item for item in grafana['spec']['template']['spec']['containers'][0]['env']}
    client_id = oauth_env['GF_AUTH_GENERIC_OAUTH_CLIENT_ID']
    assert client_id['value'] is None
    assert client_id['valueFrom']['secretKeyRef'] == {
        'name': 'grafana-pg-identity-oauth',
        'key': 'client-id',
    }
    other = list(yaml.safe_load_all((ROOT / 'releases/observability-domain-observability-system/resources.yaml').read_text()))
    identity = lambda obj: (obj['apiVersion'], obj['kind'], obj['metadata']['name'])
    assert not set(map(identity, objects)) & set(map(identity, other))
    assert any(obj['metadata']['name'] == 're8ch-fair-value-controller' for obj in other)
    contract = yaml.safe_load((ROOT / 'contracts/observability-domain-grafana.yaml').read_text())['spec']
    assert contract['lifecycle']['prune'] is False
    assert contract['authorization']['requireExisting'] is True
    assert not any('/PersistentVolumeClaim/' in identity for identity in contract['authorization']['forceConflictObjects'])


def test_grafana_uses_brokered_pg_identity_confidential_client():
    objects = list(yaml.safe_load_all((ROOT / 'releases/observability-domain-grafana/resources.yaml').read_text()))
    deployment = next(obj for obj in objects if obj['kind'] == 'Deployment' and obj['metadata']['name'] == 're8ch-grafana')
    assert deployment['spec']['template']['metadata']['annotations']['credentials.re8ch.com/grafana-openoauth-revision'] == '2026-12-02-issue-157-v1'
    env = {item['name']: item for item in deployment['spec']['template']['spec']['containers'][0]['env']}

    for name, key in (
        ('GF_AUTH_GENERIC_OAUTH_CLIENT_ID', 'client-id'),
        ('GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET', 'client-secret'),
    ):
        assert env[name]['valueFrom']['secretKeyRef'] == {
            'name': 'grafana-pg-identity-oauth',
            'key': key,
        }
    assert env['GF_AUTH_GENERIC_OAUTH_AUTH_URL']['value'] == 'https://db-rw.re8ch.com/auth/v1/oauth/authorize'
    assert env['GF_AUTH_GENERIC_OAUTH_TOKEN_URL']['value'] == 'https://db-rw.re8ch.com/auth/v1/oauth/token'
    assert env['GF_AUTH_GENERIC_OAUTH_API_URL']['value'] == 'https://db-rw.re8ch.com/auth/v1/oauth/userinfo'
    assert env['GF_AUTH_GENERIC_OAUTH_USE_PKCE']['value'] == 'true'
    assert env['GF_AUTH_GENERIC_OAUTH_AUTH_STYLE']['value'] == 'InHeader'
    assert env['GF_AUTH_GENERIC_OAUTH_USE_REFRESH_TOKEN']['value'] == 'true'
    assert env['GF_AUTH_GENERIC_OAUTH_SKIP_ORG_ROLE_SYNC']['value'] == 'true'
    assert 'GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_PATH' not in env
    assert 'GF_AUTH_GENERIC_OAUTH_ORG_MAPPING' not in env


def test_reviewed_identity_admin_is_reconciled_as_grafana_server_admin():
    objects = list(yaml.safe_load_all((ROOT / 'releases/observability-domain-grafana/resources.yaml').read_text()))
    contract = next(obj for obj in objects if obj['kind'] == 'ConfigMap' and obj['metadata']['name'] == 're8ch-grafana-org-contract')
    data = contract['data']
    assert yaml.safe_load(data['orgs.json'])['serverAdmins'] == ['harry@re8ch.com']
    assert '/users/lookup?loginOrEmail=' in data['sync.py']
    assert '/admin/users/%d/permissions' in data['sync.py']
    assert '{"isGrafanaAdmin": True}' in data['sync.py']
