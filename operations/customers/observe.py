"""Project a qualified native executor result to the reconcile track only."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = '.github/workflows/static-release.yml'
# Only reviewed native release contracts can establish component scope.
SCOPES = {
    'observability-domain-grafana': {'apps/Deployment': 'grafana'},
    'observability-domain-observability-system': {
        'operator.victoriametrics.com/VMCluster': 'victoriametrics',
        'operator.victoriametrics.com/VLSingle': 'victorialogs',
        'operator.victoriametrics.com/VMAlertmanager': 'alertmanager',
    },
}


def digest(value):
    return 'sha256:' + hashlib.sha256(value).hexdigest()


def contract_for(release):
    # The Pages runner has Ruby's safe YAML parser but installs no Python dependencies.
    raw = (ROOT / 'contracts' / (release + '.yaml')).read_bytes()
    return json.loads(subprocess.check_output(
        ['ruby', '-ryaml', '-rjson', '-e', 'puts JSON.generate(YAML.safe_load(STDIN.read))'],
        input=raw, stderr=subprocess.DEVNULL, timeout=10))


def qualify(run, result, revision, repository):
    release = result['releaseId']
    if release not in SCOPES or result.get('outcome') != 'applied':
        return None
    contract = contract_for(release)
    spec = contract['spec']
    provenance = spec['provenance']
    application = result['application']
    inventory = application['appliedInventory']
    inventory_bytes = (json.dumps(inventory, separators=(',', ':'), ensure_ascii=False) + '\n').encode()
    finished = dt.datetime.fromisoformat(result['finishedAt'])
    if finished.tzinfo is None:
        return None
    finished = finished.astimezone(dt.timezone.utc)
    if (result['apiVersion'] != 'delivery.re8ch.com/release-result/v1alpha1'
            or not re.fullmatch('sha256:[a-f0-9]{64}', result['approvedDigest'])
            or contract['metadata']['name'] != release or spec['target']['cluster'] != 're8ch'
            or provenance['repository'] != repository or provenance['workflow'] != WORKFLOW
            or provenance['ref'] != 'refs/heads/main'
            or result['observedDigest'] != result['approvedDigest'] or 'rollbackDigest' in result
            or application['status'] != 'complete' or inventory != application['attemptedInventory']
            or not inventory or inventory != sorted(set(inventory)) or digest(inventory_bytes) != result['inventoryDigest']
            or result['inventoryDigest'] != spec['inventory']['digest']
            or not dt.datetime.fromisoformat(run['run_started_at']) <= finished <= dt.datetime.fromisoformat(run['updated_at'])):
        return None
    scope = [component for kind, component in SCOPES[release].items()
             if any(item.startswith(kind + '/') for item in inventory)]
    if not scope:
        return None
    return {'schemaVersion': 1, 'customer': 're8ch', 'track': 'reconcile', 'scope': scope,
            'observedDay': finished.date().isoformat(), 'sourceRevision': revision,
            'outcome': 'applied', 'evidenceKind': 'native-reconcile-receipt'}
