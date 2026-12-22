import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('customer_collect', ROOT / 'operations/customers/collect.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
DIGEST = 'sha256:' + 'a' * 64


def state(release):
    inventory = [f'{kind}/{c.NAMESPACE}/{name}' for r, kind, _, name in c.INSTALLATION.values() if r == release]
    return {'releaseId': release, 'blocked': False, 'appliedDigest': 'x', 'acceptedDigest': 'x',
            'inventoryDigest': DIGEST, 'inventory': inventory}


def operational(kind):
    if kind == 'apps/Deployment':
        return {'metadata': {'generation': 2}, 'status': {'observedGeneration': 2, 'availableReplicas': 1,
                'conditions': [{'type': 'Available', 'status': 'True'}]}}
    return {'metadata': {'generation': 5}, 'status': {'updateStatus': 'operational', 'observedGeneration': 5}}


def fake_reader(states, objects):
    kinds = {resource: kind for _, kind, resource, _ in c.INSTALLATION.values()}

    def read(*args):
        if args[1] == 'configmap':
            release = args[2].removeprefix('ssa-state-')
            if release not in states:
                raise LookupError()
            import json
            return {'data': {'accepted-state.json': json.dumps(states[release])}}
        value = objects.get(args[1], operational(kinds[args[1]]))
        if isinstance(value, Exception):
            raise value
        return value
    return read


def releases():
    return {r: state(r) for r, *_ in c.INSTALLATION.values()}


def test_installation_requires_native_accepted_state_and_operational_objects():
    assert c.installation(fake_reader(releases(), {}), lambda _: DIGEST) == 'installed'


def test_installation_never_greens_on_drift_missing_or_unready():
    blocked = releases()
    blocked['observability-domain-grafana']['blocked'] = True
    assert c.installation(fake_reader(blocked, {}), lambda _: DIGEST) == 'not-installed'
    assert c.installation(fake_reader(releases(), {}), lambda _: 'sha256:' + 'b' * 64) == 'not-installed'
    assert c.installation(fake_reader({}, {}), lambda _: DIGEST) == 'not-installed'
    unready = {'vmclusters.operator.victoriametrics.com': {'metadata': {'generation': 6},
               'status': {'updateStatus': 'operational', 'observedGeneration': 5}}}
    assert c.installation(fake_reader(releases(), unready), lambda _: DIGEST) == 'failed'
    denied = {'vlsingles.operator.victoriametrics.com': c.Denied()}
    assert c.installation(fake_reader(releases(), denied), lambda _: DIGEST) == 'unknown'


def test_live_read_requires_existing_data_and_reports_denial():
    good = {'victoriametrics': {'status': 'success', 'data': {'result': [{'value': [1, '69']}]}},
            'victorialogs': {'status': 'success', 'data': {'result': [{'value': [1, '475314']}]}},
            'alertmanager': [{'name': 'receiver'}]}
    by_service = {c.LIVE_READ[k][0]: v for k, v in good.items()}
    assert c.live_read(lambda s, p, q: by_service[s]) == 'readable'
    empty = {**by_service, c.LIVE_READ['victorialogs'][0]: {'status': 'success', 'data': {'result': [{'value': [1, '0']}]}}}
    assert c.live_read(lambda s, p, q: empty[s]) == 'failed'

    def denied(s, p, q):
        raise c.Denied()
    assert c.live_read(denied) == 'denied'

    def broken(s, p, q):
        raise RuntimeError()
    assert c.live_read(broken) == 'failed'


def test_claims_are_coarse_and_match_the_public_allowlist():
    claim = c.claim('re8ch', 'live-read', 'readable', c.LIVE_READ, 'a' * 40, '2026-12-14')
    assert set(claim) == {'schemaVersion', 'customer', 'track', 'outcome', 'scope', 'observedDay',
                          'sourceRevision', 'evidenceKind'}
    assert claim['scope'] == ['alertmanager', 'victorialogs', 'victoriametrics']


def test_contract_inventory_digests_resolve_for_observed_releases():
    for release in {r for r, *_ in c.INSTALLATION.values()}:
        assert c.contract_digest(release).startswith('sha256:')


def test_private_preferences_readback_is_current_scoped_and_redacted():
    import datetime as dt
    import pytest
    from operations.releases.unified_bundle import canonical, digest

    receipt = {'apiVersion': 'delivery.re8ch.com/cluster-receipt/v1alpha1',
               'cluster': {'ref': 'private-cluster'},
               'result': {'outcome': 'healthy', 'health': {'status': 'healthy'},
                          'finishedAt': '2026-01-01T00:00:00Z'},
               'artifact': {'appliedDigest': DIGEST, 'observedDigest': DIGEST}}
    receipt['receiptId'] = digest(canonical(receipt))
    scope = {'receipt_id': receipt['receiptId'], 'revision': 'c' * 40, 'environment': 'production',
             'domain': 'identity-access', 'component': 'identity-preferences',
             'scenario': 'identity.preferences', 'run': '11111111-2222-4333-8444-555555555555'}
    status = {'accepted_head': scope['revision'], 'pending': False, 'outcome': 'accepted',
              'accepted_at': '2026-01-01T00:01:00Z', 'fingerprint': 'd' * 64,
              'current_fingerprint': 'd' * 64}

    def observe(current=receipt, **changes):
        return c.preferences_runtime(scope, receipt, lambda: (current, {**status, **changes}))

    before = dt.datetime.now(dt.timezone.utc)
    item, = observe()
    assert before <= dt.datetime.fromisoformat(item.pop('at')) <= dt.datetime.now(dt.timezone.utc)
    assert item == {'kind': 'runtime', 'scope': scope, 'passed': True}
    assert observe(current_fingerprint='b' * 64)[0]['passed'] is False
    assert not observe(current={**receipt, 'cluster': {'ref': 'other'}})
    assert not observe(pending=True)
    assert not observe(outcome='rollback')
    assert not observe(accepted_head='f' * 40)
    for invalid in ({'raw_state': {}}, {'fingerprint': ''}, {'accepted_at': '2999-01-01T00:00:00Z'}):
        with pytest.raises(ValueError):
            observe(**invalid)
    for invalid in ({'domain': 'storage'}, {'run': ''}, {'receipt_id': DIGEST}, {'secret': 'forbidden'}):
        with pytest.raises(ValueError):
            c.preferences_runtime({**scope, **invalid}, receipt, lambda: pytest.fail('unexpected read'))
    with pytest.raises(ValueError):
        c.preferences_runtime(scope, {**receipt, 'cluster': {}}, lambda: pytest.fail('unexpected read'))
