"""Reduce real read-only customer cluster observations to coarse public claims.

The public CLI runs only inside siren-customer-observe.yml with the dedicated reporting
identity. Raw objects and query output never leave memory; only the allowlisted
render_status receipt fields are written.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
import subprocess
import urllib.parse
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = 'observability-system'
# component -> (release contract, inventory kind, API resource, object name)
INSTALLATION = {
    'grafana': ('observability-domain-grafana', 'apps/Deployment', 'deployments.apps', 're8ch-grafana'),
    'victoriametrics': ('observability-domain-observability-system', 'operator.victoriametrics.com/VMCluster',
                        'vmclusters.operator.victoriametrics.com', 're8ch-metrics'),
    'victorialogs': ('observability-domain-observability-system', 'operator.victoriametrics.com/VLSingle',
                     'vlsingles.operator.victoriametrics.com', 're8ch-logs'),
    'alertmanager': ('observability-domain-observability-system', 'operator.victoriametrics.com/VMAlertmanager',
                     'vmalertmanagers.operator.victoriametrics.com', 're8ch-alertmanager'),
}
# component -> (service proxy name, path, query). Each read must return existing data.
LIVE_READ = {
    'victoriametrics': ('http:vmselect-re8ch-metrics:8481', '/select/0/prometheus/api/v1/query',
                        {'query': 'count(up == 1)'}),
    'victorialogs': ('http:vlsingle-re8ch-logs:9428', '/select/logsql/stats_query',
                     {'query': '_time:1h | stats count() rows'}),
    'alertmanager': ('http:vmalertmanager-re8ch-alertmanager:9093', '/api/v2/receivers', {}),
}


class Denied(Exception):
    pass


def kubectl(*args):
    result = subprocess.run(['kubectl', *args], capture_output=True, text=True, timeout=30, check=False)
    if result.returncode == 0:
        return json.loads(result.stdout)
    message = result.stderr.lower()
    if 'forbidden' in message or 'unauthorized' in message:
        raise Denied()
    if 'notfound' in message.replace(' ', '') or 'not found' in message:
        raise LookupError()
    raise RuntimeError('kubectl read failed')


def contract_digest(release):
    raw = (ROOT / 'contracts' / f'{release}.yaml').read_text()
    marker = '  inventory:\n'
    tail = raw[raw.index(marker) + len(marker):]
    for line in tail.splitlines():
        if line.strip().startswith('digest:'):
            return line.split(':', 1)[1].strip()
        if line and not line.startswith('    '):
            break
    raise ValueError('contract has no inventory digest')


def accepted_state(release, read=kubectl):
    configmap = read('get', 'configmap', 'ssa-state-' + release, '-n', NAMESPACE, '-o', 'json')
    return json.loads(configmap['data']['accepted-state.json'])


def ready(obj, kind):
    meta, status = obj.get('metadata', {}), obj.get('status', {})
    if kind == 'apps/Deployment':
        conditions = {c.get('type'): c.get('status') for c in status.get('conditions', [])}
        return (status.get('observedGeneration') == meta.get('generation')
                and (status.get('availableReplicas') or 0) >= 1 and conditions.get('Available') == 'True')
    return status.get('updateStatus') == 'operational' and status.get('observedGeneration', meta.get('generation')) == meta.get('generation')


def installation(read=kubectl, digest=contract_digest):
    """installed only when the native accepted state and the live object both qualify."""
    states, outcome = {}, 'installed'
    for component, (release, kind, resource, name) in INSTALLATION.items():
        try:
            if release not in states:
                states[release] = accepted_state(release, read)
            state = states[release]
            if (state.get('releaseId') != release or state.get('blocked') is not False
                    or state.get('appliedDigest') != state.get('acceptedDigest')
                    or state.get('inventoryDigest') != digest(release)
                    or f'{kind}/{NAMESPACE}/{name}' not in state.get('inventory', [])):
                return 'not-installed'
            if not ready(read('get', resource, name, '-n', NAMESPACE, '-o', 'json'), kind):
                outcome = 'failed'
        except Denied:
            return 'unknown'
        except LookupError:
            return 'not-installed'
    return outcome


def proxy(service, path, query):
    url = f'/api/v1/namespaces/{NAMESPACE}/services/{service}/proxy{path}'
    if query:
        url += '?' + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    return kubectl('get', '--raw', url)


def has_data(component, body):
    if component == 'alertmanager':
        return isinstance(body, list) and len(body) > 0
    result = body.get('data', {}).get('result', []) if body.get('status') == 'success' else []
    return len(result) == 1 and float(result[0]['value'][1]) > 0


def live_read(read=proxy):
    outcome = 'readable'
    for component, (service, path, query) in LIVE_READ.items():
        try:
            if not has_data(component, read(service, path, query)):
                outcome = 'failed'
        except Denied:
            return 'denied'
        except (LookupError, RuntimeError, ValueError, KeyError, TypeError, IndexError):
            outcome = 'failed'
    return outcome


def preferences_runtime(scope, receipt, read_current):
    """Private customer-local readback. Never send these observations to Pages.

    The caller authenticates the cluster, validates the receipt schema and pins
    the product build separately. read_current returns a fresh receipt and
    subscriber.py status under that same binding, never the full subscriber state.
    """
    fields = {'domain', 'receipt_id', 'component', 'revision', 'environment', 'scenario', 'run'}
    if (not isinstance(scope, dict) or scope.keys() != fields
            or not all(isinstance(v, str) for v in scope.values())
            or scope['domain'] != 'identity-access' or scope['component'] != 'identity-preferences'
            or scope['scenario'] != 'identity.preferences'
            or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,62}', scope['environment'])
            or not re.fullmatch('[a-f0-9]{40}', scope['revision'])
            or str(UUID(scope['run'])) != scope['run'] or not UUID(scope['run']).int):
        raise ValueError('invalid preferences scope')
    body = {k: v for k, v in receipt.items() if k != 'receiptId'}
    canonical = (json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode()
    if (receipt.get('apiVersion') != 'delivery.re8ch.com/cluster-receipt/v1alpha1'
            or receipt.get('receiptId') != scope['receipt_id']
            or scope['receipt_id'] != 'sha256:' + hashlib.sha256(canonical).hexdigest()):
        raise ValueError('unexpected deployment receipt')
    result, artifact = receipt['result'], receipt['artifact']
    if (result['outcome'] not in {'applied', 'healthy'} or result['health']['status'] != 'healthy'
            or not re.fullmatch('sha256:[a-f0-9]{64}', artifact['appliedDigest'])
            or artifact['observedDigest'] != artifact['appliedDigest']):
        return []

    current, status = read_current()
    now = dt.datetime.now(dt.timezone.utc)
    if current != receipt or status is None:
        return []
    if status.keys() != {'accepted_head', 'outcome', 'pending', 'fingerprint',
                         'current_fingerprint', 'accepted_at'}:
        raise ValueError('expected minimal subscriber status')
    if (status['outcome'] != 'accepted' or status['pending'] is not False
            or status['accepted_head'] != scope['revision']):
        return []
    for key in ('fingerprint', 'current_fingerprint'):
        if not isinstance(status[key], str) or not re.fullmatch('[a-f0-9]{64}', status[key]):
            raise ValueError('invalid subscriber fingerprint')
    for timestamp in (result['finishedAt'], status['accepted_at']):
        if timestamp is not None:
            instant = dt.datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
            if instant.utcoffset() is None or instant > now:
                raise ValueError('invalid observation chronology')
    return [{'scope': dict(scope), 'kind': 'runtime', 'at': now.isoformat(),
             'passed': status['fingerprint'] == status['current_fingerprint']}]


def claim(customer, track, outcome, scope, revision, day):
    kinds = {'installation': 'native-installation-receipt', 'live-read': 'authenticated-functional-read'}
    return {'schemaVersion': 1, 'customer': customer, 'track': track, 'outcome': outcome,
            'scope': sorted(scope), 'observedDay': day, 'sourceRevision': revision, 'evidenceKind': kinds[track]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--customer', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    day = dt.datetime.now(dt.timezone.utc).date().isoformat()
    args.out.mkdir(parents=True, exist_ok=True)
    for track, outcome, scope in [('installation', installation(), INSTALLATION),
                                  ('live-read', live_read(), LIVE_READ)]:
        (args.out / f'{args.customer}-{track}.json').write_text(
            json.dumps(claim(args.customer, track, outcome, scope, args.revision, day), sort_keys=True) + '\n')
        print(f'{track}: {outcome}')


if __name__ == '__main__':
    main()
