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
        assert data['customers'][1]['tracks'][0]['state'] == 'unknown'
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
