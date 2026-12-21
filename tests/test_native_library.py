import base64
import hashlib
import io
import json
import tarfile
import yaml
from grafana.library import ROOT, dashboard_paths, dashboards


def test_chart_inventory():
    objects = list(yaml.safe_load_all((ROOT/'releases/observability-domain-grafana/resources.yaml').read_text()))
    data = next(o['data'] for o in objects if o['metadata']['name']=='re8ch-grafana-dashboard-providers')
    spec = next(o['spec']['template']['spec'] for o in objects if o['kind']=='Deployment' and o['metadata']['name']=='re8ch-grafana')
    script = spec['initContainers'][0]['command'][-1]
    assert hashlib.sha256((data['library.b64']+data['siren-discovery.html']).encode()).hexdigest() in script
    assert 'orgId: 1' in script and '/etc/siren-library' in script
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(data['library.b64']))) as archive:
        boards = list(dashboards())
        assert len(boards) == len(archive.getnames()) == len({b['uid'] for _,b in boards}) == 37
        for folder, board in boards:
            uid = board['uid']
            assert json.load(archive.extractfile(f'{folder}/{uid}.json')) == board
            original = json.loads(next(path for path in dashboard_paths(folder) if path.stem == uid).read_text())
            assert [p['id'] for p in board['panels']] == [p['id'] for p in original['panels']]


def test_pigsty_rules_run_against_same_vm_store():
    from grafana.library import metricsql
    raw = 'sum(pg_up)'
    assert metricsql(raw) == raw
    query = metricsql('sum(pg:ins:xact_commit_rate5m{job="pigsty-pg-re8ch-exporters"})')
    assert query.startswith('WITH (pg:db:xact_commit_rate5m = rate(pg_db_xact_commit[5m]),')
    assert 'pg:ins:xact_commit_rate5m = sum without(datname)' in query
    assert 'label_match(pg:ins:xact_commit_rate5m, "job"' in query
    assert 'label_mismatch(' in metricsql('pg:ins:xact_commit_rate5m{ins!="$primary"}')


def test_exported_namespaces_are_limited_to_kube_state_metrics():
    board = next(b for _, b in dashboards() if b['uid'] == 're8ch-kubernetes')
    expressions = [t['expr'] for panel in board['panels'] for t in panel.get('targets', [])]
    assert all('exported_namespace' in e for e in expressions if 'kube_' in e)
    assert all('exported_namespace' not in e for e in expressions if 'container_' in e)
