import datetime as dt
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('customer_status', ROOT / 'operations/customers/render_status.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
TODAY = dt.date(2026, 12, 7)
SHA = 'a' * 40


def receipt(track='installation', outcome='installed', day='2026-12-07'):
    return {'schemaVersion': 1, 'customer': 're8ch', 'track': track, 'outcome': outcome,
            'scope': ['grafana'], 'observedDay': day, 'sourceRevision': SHA, 'evidenceKind': m.TRACKS[track][0]}


def test_no_receipt_does_not_infer_installation_from_customer_registration():
    for track in m.TRACKS:
        badge, details = m.status(None, 're8ch', track, SHA, TODAY)
        assert badge['message'] == details['state'] == 'unknown'
        assert badge['color'] == 'lightgrey'


def test_tracks_are_independent_and_keep_native_scope():
    badge, details = m.status(receipt(), 're8ch', 'installation', SHA, TODAY)
    assert badge['message'] == 'installed · grafana'
    assert badge['color'] == 'brightgreen'
    assert details['scope'] == ['grafana']
    assert m.status(receipt(), 're8ch', 'live-read', SHA, TODAY)[1]['state'] == 'unknown'


def test_republishing_old_success_cannot_refresh_observation():
    badge, details = m.status(receipt(day='2026-12-04'), 're8ch', 'installation', SHA, TODAY)
    assert badge['message'] == 'stale · grafana'
    assert details['observedDay'] == '2026-12-04'
    assert badge['color'] == 'lightgrey'


def test_failed_or_denied_claims_never_become_green():
    for track, outcome in [('reconcile', 'failed'), ('live-read', 'denied'), ('installation', 'not-installed')]:
        badge, details = m.status(receipt(track, outcome), 're8ch', track, SHA, TODAY)
        assert details['state'] == outcome
        assert badge['color'] != 'brightgreen'


def test_unreviewed_fields_other_customer_scope_source_and_future_are_rejected():
    changes = [{'token': 'never-export'}, {'customer': 'atlantic'}, {'scope': ['all-product']},
               {'sourceRevision': 'b' * 40}, {'observedDay': '2026-12-08'}, {'observedDay': 'not-a-date'}]
    for change in changes:
        item = {**receipt(), **change}
        assert m.status(item, 're8ch', 'installation', SHA, TODAY)[1]['state'] == 'unknown'


def test_failure_of_latest_producer_does_not_fall_back_to_older_green():
    run = {'head_branch': 'main', 'head_repository': {'full_name': m.REPOSITORY},
           'path': '.github/workflows/siren-customer-observe.yml', 'status': 'completed', 'conclusion': 'failure'}
    with patch.object(m, 'github', return_value={'workflow_runs': [run]}) as call:
        assert m.latest_receipts('siren-customer-observe.yml', ['re8ch'])[0] == {}
        assert call.call_count == 1


def test_public_output_contains_only_coarse_customer_claims():
    with TemporaryDirectory() as temp:
        m.render(Path(temp), {'re8ch-installation.json': receipt()}, SHA, TODAY, 'native producer')
        data = json.loads((Path(temp) / 'index.json').read_text())
        assert len(data['customers']) == 2
        assert len(data['customers'][0]['tracks']) == 3
        assert {t['state'] for t in data['customers'][1]['tracks']} == {'not-onboarded'}
        assert data['customers'][0]['tracks'][2]['state'] == 'unknown'
        assert len(list(Path(temp).glob('*.json'))) == 7


def test_artifact_redirect_drops_github_authorization_on_cross_origin():
    import urllib.request
    request = urllib.request.Request('https://api.github.com/repos/example/artifact', headers={'Authorization': 'Bearer synthetic'})
    redirect = m.ArtifactRedirect().redirect_request(request, None, 302, 'Found', {}, 'https://artifact-storage.example/signed')
    assert redirect.get_header('Authorization') is None


def test_wrong_repository_or_workflow_cannot_supply_native_customer_evidence():
    base = {'head_branch': 'main', 'head_repository': {'full_name': m.REPOSITORY},
            'path': '.github/workflows/siren-customer-observe.yml', 'status': 'completed', 'conclusion': 'success'}
    for change in [{'head_branch': 'unreviewed'}, {'head_repository': {'full_name': 'other/repo'}},
                   {'path': '.github/workflows/other.yml'}]:
        with patch.object(m, 'github', return_value={'workflow_runs': [{**base, **change}]}):
            assert m.latest_receipts('siren-customer-observe.yml', ['re8ch'])[0] == {}


def test_native_reconcile_requires_matching_complete_inventory_and_keeps_original_day(monkeypatch):
    from operations.customers import observe
    from operations.releases.unified_bundle import canonical, digest

    inventory = ['apps/Deployment/example/component']
    inventory_digest = digest(canonical(inventory))
    release = 'observability-domain-grafana'
    contract = {'metadata': {'name': release}, 'spec': {'target': {'cluster': 're8ch'},
                'inventory': {'digest': inventory_digest}, 'provenance': {'repository': m.REPOSITORY,
                'workflow': observe.WORKFLOW, 'ref': 'refs/heads/main'}}}
    monkeypatch.setattr(observe, 'contract_for', lambda _: contract)
    run = {'run_started_at': '2026-12-03T12:00:00Z', 'updated_at': '2026-12-03T12:01:00Z'}
    result = {'apiVersion': 'delivery.re8ch.com/release-result/v1alpha1',
              'operationId': 'c46457b2-3453-45d2-93e7-47ce5540e555', 'releaseId': release,
              'requestDigest': digest(b'request'), 'approvedDigest': digest(b'bundle'),
              'observedDigest': digest(b'bundle'), 'inventoryDigest': inventory_digest,
              'startedAt': run['run_started_at'], 'finishedAt': '2026-12-03T12:00:30Z',
              'outcome': 'applied', 'health': {'status': 'unknown', 'reason': 'not public'},
              'application': {'status': 'complete', 'attemptedInventory': inventory, 'appliedInventory': inventory}}
    claim = observe.qualify(run, result, SHA, m.REPOSITORY)
    assert claim == receipt('reconcile', 'applied', '2026-12-03')
    assert m.status(claim, 're8ch', 'reconcile', SHA, TODAY)[1]['state'] == 'stale'
    for change in [{'outcome': 'healthy'}, {'observedDigest': digest(b'other')},
                   {'inventoryDigest': digest(b'other')}, {'finishedAt': '2026-12-04T00:00:00Z'},
                   {'application': {**result['application'], 'appliedInventory': []}}]:
        assert observe.qualify(run, {**result, **change}, SHA, m.REPOSITORY) is None
    contract['spec']['target']['cluster'] = 'other'
    assert observe.qualify(run, result, SHA, m.REPOSITORY) is None


def test_latest_native_result_never_reuses_legacy_failed_or_older_runs():
    from operations.customers import observe

    run = {'head_branch': 'main', 'head_repository': {'full_name': m.REPOSITORY}, 'head_sha': SHA,
           'path': observe.WORKFLOW, 'event': 'workflow_dispatch', 'status': 'completed',
           'conclusion': 'success', 'run_attempt': 1, 'id': 42}
    for change in [{'head_sha': 'invalid'}, {'path': '.github/workflows/observability-metering-reconcile.yml'},
                   {'head_repository': {'full_name': 'another/repo'}}, {'conclusion': 'failure'}, {'run_attempt': 2}]:
        with patch.object(m, 'github', return_value={'workflow_runs': [{**run, **change}, run]}) as call:
            assert m.latest_reconcile(SHA, TODAY) is None
            assert call.call_count == 1
    with patch.object(m, 'github', side_effect=[{'workflow_runs': [run]}, {'artifacts': []}]):
        assert m.latest_reconcile(SHA, TODAY) is None


def test_reconcile_receipt_archive_binding_and_no_fallback(monkeypatch, tmp_path):
    import io
    import zipfile

    monkeypatch.setenv('GITHUB_SHA', SHA)
    monkeypatch.setenv('GITHUB_TOKEN', 'synthetic')
    run = {'head_branch': 'main', 'head_repository': {'full_name': m.REPOSITORY}, 'head_sha': SHA,
           'path': m.observe.WORKFLOW, 'event': 'workflow_dispatch', 'status': 'completed',
           'conclusion': 'success', 'run_attempt': 1, 'id': 42}
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, 'w') as archive:
        archive.writestr('static-release-result.json', '{"private": "example", "releaseId": "observability-domain-grafana"}')
    artifact = {'id': 123, 'name': 'static-release-result-42', 'expired': False,
                'workflow_run': {'id': 42, 'head_sha': SHA}, 'digest': m.observe.digest(raw.getvalue())}
    claim = receipt('reconcile', 'applied')
    catalog = json.loads((ROOT / 'customers/customers.json').read_text())
    for valid in [True, False]:
        raw.seek(0)
        if not valid:
            artifact['digest'] = m.observe.digest(b'different')
        with patch.object(m, 'latest_receipts', return_value=({'re8ch-reconcile.json': claim}, 'b' * 40, 'observer')), \
                patch.object(m, 'github', side_effect=[{'workflow_runs': [run]}, {'artifacts': [artifact]}]), \
                patch.object(m.urllib.request, 'build_opener') as opener, \
                patch.object(m.observe, 'qualify', return_value=claim) as qualify:
            opener.return_value.open.return_value.__enter__.return_value = raw
            receipts, revision, reason, reconcile_revision = m.customer_evidence(catalog, TODAY)
            assert qualify.call_count == int(valid)
            assert receipts == ({'re8ch-reconcile.json': claim} if valid else {})
            m.render(tmp_path, receipts, revision, TODAY, reason, reconcile_revision=reconcile_revision)
            summary = json.loads((tmp_path / 'index.json').read_text())
            assert summary['customers'][0]['tracks'][1]['state'] == ('applied' if valid else 'unknown')
            assert 'private' not in json.dumps(summary)


def test_reviewed_native_contracts_are_readable_on_pages_runner():
    for name in m.observe.SCOPES:
        contract = m.observe.contract_for(name)
        assert contract['metadata']['name'] == name
        assert contract['spec']['target']['cluster'] == 're8ch'


def test_unrelated_changes_do_not_refresh_or_invalidate_the_original_receipt():
    release = 'observability-domain-grafana'
    paths = [m.observe.WORKFLOW, '.github/actions', 'operations/releases', 'schemas',
             f'contracts/{release}.yaml', f'releases/{release}']
    tree = [{'path': item, 'sha': SHA} for item in paths]
    original = {'truncated': False, 'tree': tree}
    current = {'truncated': False, 'tree': tree + [{'path': 'README.md', 'sha': 'b' * 40}]}
    with patch.object(m, 'github', side_effect=[original, current]):
        assert m.unchanged_release(SHA, 'c' * 40, release)
    for data in [{'truncated': True, 'tree': tree}, {'truncated': False, 'tree': tree[1:]},
                 {'truncated': False, 'tree': tree[:-1] + [{'path': paths[-1], 'sha': 'd' * 40}]}]:
        with patch.object(m, 'github', side_effect=[original, data]):
            assert not m.unchanged_release(SHA, 'c' * 40, release)


def observe_artifact(files):
    import io
    import zipfile
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, 'w') as archive:
        for name, value in files.items():
            archive.writestr(name, json.dumps(value))
    return raw.getvalue()


def test_each_customer_artifact_may_only_carry_its_own_observed_tracks(monkeypatch):
    monkeypatch.setenv('GITHUB_TOKEN', 'synthetic')
    run = {'id': 7, 'head_sha': SHA, 'head_branch': 'main', 'head_repository': {'full_name': m.REPOSITORY},
           'path': '.github/workflows/siren-customer-observe.yml', 'status': 'completed', 'conclusion': 'success'}
    artifacts = {'artifacts': [{'id': 1, 'name': 'siren-customer-status-re8ch', 'expired': False}]}
    for files, accepted in [({'re8ch-installation.json': receipt()}, True),
                            ({'re8ch-reconcile.json': receipt('reconcile', 'applied')}, False),
                            ({'atlantic-installation.json': receipt()}, False)]:
        raw = observe_artifact(files)
        with patch.object(m, 'github', side_effect=[{'workflow_runs': [run]}, artifacts]), \
                patch.object(m, 'read_artifact', return_value=raw):
            receipts = m.latest_receipts('siren-customer-observe.yml', ['re8ch'])[0]
        assert (receipts == files) is accepted
        assert receipts == {} or accepted


def test_registration_without_producer_is_not_onboarded_never_unknown_or_green():
    customer = {'id': 'example', 'name': 'Example', 'relationship': 'customer'}
    assert m.onboarded_tracks(customer) == set()
    badge, details = m.status(receipt(), 'example', 'installation', SHA, TODAY, onboarded=False)
    assert badge['message'] == 'not onboarded' and badge['color'] == 'lightgrey'
    assert details['state'] == 'not-onboarded'
    assert m.onboarded_tracks({**customer, 'observe': {}}) == {'installation', 'live-read'}


def test_readme_customer_tables_follow_the_registry():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, str(ROOT / 'operations/customers/render_readme.py'), '--check'],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_observe_workflow_matches_customer_registry_and_authentication_contract():
    import yaml
    workflow = yaml.safe_load((ROOT / '.github/workflows/siren-customer-observe.yml').read_text())
    assert workflow['name'] == 'siren-customer-observe'
    job = workflow['jobs']['observe']
    assert job['permissions'] == {'contents': 'read', 'id-token': 'write'}
    assert job['environment'] == '${{ matrix.environment }}'
    upload = next(s for s in job['steps'] if s.get('with', {}).get('name', '').startswith('siren-customer-status-'))
    assert upload['with']['name'] == 'siren-customer-status-${{ matrix.id }}'
    catalog = json.loads((ROOT / 'customers/customers.json').read_text())
    for customer in catalog['customers']:
        if 'observe' in customer:
            assert customer['observe']['apiServer'].startswith('https://')
            assert customer['observe']['audience'].endswith('/siren-customer-report-' + customer['id'])
