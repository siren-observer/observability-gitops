"""Publish coarse native customer evidence; missing evidence never becomes green."""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile

if __name__ == '__main__':
    import observe
else:
    from operations.customers import observe

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = 'siren-observer/observability-gitops'
TRACKS = {
    'installation': ('native-installation-receipt', {'installed', 'not-installed', 'failed', 'unknown'}, 'installed'),
    'reconcile': ('native-reconcile-receipt', {'applied', 'failed', 'blocked', 'unknown'}, 'applied'),
    'live-read': ('authenticated-functional-read', {'readable', 'failed', 'denied', 'unknown'}, 'readable'),
}
COMPONENTS = {'grafana', 'victoriametrics', 'victorialogs', 'loki', 'alertmanager', 'incidentrelay', 'secretary'}
MAX_AGE_DAYS = 1
# Tracks an opt-in observation producer may claim; reconcile has its own authority.
OBSERVED_TRACKS = ('installation', 'live-read')


class ArtifactRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(request, fp, code, msg, headers, newurl)
        if redirected and urllib.parse.urlsplit(request.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            redirected.remove_header('Authorization')
        return redirected


def validate(receipt, customer, track, source_revision, today):
    if not isinstance(receipt, dict) or set(receipt) != {
        'schemaVersion', 'customer', 'track', 'outcome', 'scope', 'observedDay', 'sourceRevision', 'evidenceKind'
    }:
        raise ValueError('receipt fields differ from public allowlist')
    kind, outcomes, _ = TRACKS[track]
    if receipt['schemaVersion'] != 1 or receipt['customer'] != customer or receipt['track'] != track:
        raise ValueError('receipt identity differs')
    if receipt['evidenceKind'] != kind or receipt['outcome'] not in outcomes:
        raise ValueError('receipt claim differs from track')
    scope = receipt['scope']
    if not isinstance(scope, list) or not scope or len(scope) != len(set(scope)) or not set(scope) <= COMPONENTS:
        raise ValueError('invalid component scope')
    if not re.fullmatch('[0-9a-f]{40}', str(receipt['sourceRevision'])) or receipt['sourceRevision'] != source_revision:
        raise ValueError('receipt source differs from trusted producer')
    observed = dt.date.fromisoformat(receipt['observedDay'])
    if observed.isoformat() != receipt['observedDay'] or observed > today:
        raise ValueError('invalid observation day')
    return receipt


def onboarded_tracks(customer):
    """Tracks with a reviewed producer; registration alone establishes none."""
    tracks = set()
    if 'observe' in customer:
        tracks |= {'installation', 'live-read'}
    if customer.get('reconcile') == 'static-release':
        tracks.add('reconcile')
    return tracks


def status(receipt, customer, track, source_revision, today, onboarded=True):
    label = f'{customer} {track}'
    badge = {'schemaVersion': 1, 'label': label, 'message': 'unknown', 'color': 'lightgrey', 'cacheSeconds': 300}
    details = {'customer': customer, 'track': track, 'state': 'unknown', 'scope': [], 'observedDay': None,
               'reason': 'No qualified native evidence', 'sourceRevision': None}
    if not onboarded:
        badge['message'], details['state'] = 'not onboarded', 'not-onboarded'
        details['reason'] = 'Customer has not opted in to a reviewed producer for this track'
        return badge, details
    if receipt is None:
        return badge, details
    try:
        receipt = validate(receipt, customer, track, source_revision, today)
    except (TypeError, ValueError):
        details['reason'] = 'Latest producer evidence is invalid'
        return badge, details
    age = (today - dt.date.fromisoformat(receipt['observedDay'])).days
    outcome = receipt['outcome']
    stale = age > MAX_AGE_DAYS
    state = 'stale' if stale else outcome
    scope = ', '.join(receipt['scope'])
    badge['message'] = f'{state} · {scope}'
    badge['color'] = 'lightgrey' if stale or outcome == 'unknown' else ('brightgreen' if outcome == TRACKS[track][2] else 'orange' if outcome in {'not-installed', 'blocked', 'denied'} else 'red')
    details.update(state=state, scope=receipt['scope'], observedDay=receipt['observedDay'],
                   reason='Observation expired' if stale else 'Qualified native evidence for the listed component scope only',
                   sourceRevision=receipt['sourceRevision'])
    return badge, details


def github(path):
    headers = {'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN'],
               'X-GitHub-Api-Version': '2022-11-28'}
    request = urllib.request.Request('https://api.github.com/repos/' + REPOSITORY + path, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def read_artifact(artifact):
    url = f"https://api.github.com/repos/{REPOSITORY}/actions/artifacts/{int(artifact['id'])}/zip"
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN']})
    with urllib.request.build_opener(ArtifactRedirect()).open(request, timeout=30) as response:
        raw = response.read(65537)
    if len(raw) > 65536 or ('digest' in artifact and observe.digest(raw) != artifact['digest']):
        raise ValueError('artifact exceeds its bound or digest')
    return raw


def latest_receipts(workflow, customers):
    """Trust only this repository's reviewed main producer; never use older success after failure.

    Each opted-in customer has its own artifact holding only its own observed tracks.
    """
    try:
        runs = github('/actions/workflows/' + urllib.parse.quote(workflow, safe='') + '/runs?branch=main&per_page=1')['workflow_runs']
        if not runs:
            return {}, '', 'No native customer producer run'
        run = runs[0]
        if (run.get('head_branch') != 'main' or run.get('head_repository', {}).get('full_name') != REPOSITORY
                or run.get('path') != '.github/workflows/' + workflow or run.get('status') != 'completed'
                or run.get('conclusion') != 'success'):
            return {}, '', 'Latest native customer producer is incomplete or failed'
        artifacts = github(f"/actions/runs/{run['id']}/artifacts?per_page=100")['artifacts']
        receipts = {}
        for customer in customers:
            matches = [a for a in artifacts if a['name'] == f'siren-customer-status-{customer}' and not a.get('expired')]
            if len(matches) != 1:
                continue
            expected = {f'{customer}-{t}.json' for t in OBSERVED_TRACKS}
            with zipfile.ZipFile(io.BytesIO(read_artifact(matches[0]))) as archive:
                names = archive.namelist()
                if len(names) != len(set(names)) or set(names) - expected:
                    return {}, '', 'Latest native customer evidence contains unreviewed fields'
                for name in names:
                    if archive.getinfo(name).file_size > 8192:
                        return {}, '', 'Latest native customer evidence exceeds its bound'
                    receipts[name] = json.loads(archive.read(name))
        return receipts, run['head_sha'], 'Latest reviewed main native customer producer'
    except (KeyError, ValueError, OSError, urllib.error.HTTPError, zipfile.BadZipFile):
        return {}, '', 'Native customer evidence unavailable'


def unchanged_release(source, current, release):
    if release not in observe.SCOPES:
        return False
    if source == current:
        return True
    paths = {observe.WORKFLOW, '.github/actions', 'operations/releases', 'schemas',
             f'contracts/{release}.yaml', f'releases/{release}'}

    def inputs(sha):
        tree = github(f'/git/trees/{sha}?recursive=1')
        if tree['truncated']:
            return {}
        return {item['path']: item['sha'] for item in tree['tree'] if item['path'] in paths}

    original = inputs(source)
    return set(original) == paths and original == inputs(current)


def latest_reconcile(current, today):
    runs = github('/actions/workflows/static-release.yml/runs?branch=main&per_page=1')['workflow_runs']
    if not runs:
        return None
    run = runs[0]
    revision = run['head_sha']
    if (run['head_branch'] != 'main' or run['head_repository']['full_name'] != REPOSITORY
            or not all(re.fullmatch('[0-9a-f]{40}', sha) for sha in [revision, current])
            or run['path'] != observe.WORKFLOW or run['event'] != 'workflow_dispatch'
            or run['status'] != 'completed' or run['conclusion'] != 'success' or run['run_attempt'] != 1):
        return None
    run_id = run['id']
    artifacts = github(f'/actions/runs/{run_id}/artifacts')['artifacts']
    matches = [a for a in artifacts if a['name'] == f'static-release-result-{run_id}']
    if len(matches) != 1 or matches[0]['expired']:
        return None
    artifact = matches[0]
    if artifact['workflow_run']['id'] != run_id or artifact['workflow_run']['head_sha'] != revision:
        return None
    try:
        raw = read_artifact({**artifact, 'digest': artifact['digest']})
    except ValueError:
        return None
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if archive.namelist() != ['static-release-result.json'] or archive.infolist()[0].file_size > 65536:
            return None
        result = json.loads(archive.read('static-release-result.json'))
        if not unchanged_release(revision, current, result.get('releaseId')):
            return None
        claim = observe.qualify(run, result, revision, REPOSITORY)
        return validate(claim, 're8ch', 'reconcile', revision, today) if claim else None


def customer_evidence(catalog, today):
    observed = [c['id'] for c in catalog['customers'] if 'observe' in c]
    receipts, revision, reason = latest_receipts(catalog['receiptWorkflow'], observed)
    # This track has exactly one authority. Never revive an older claim on failure.
    receipts.pop('re8ch-reconcile.json', None)
    source = os.environ.get('GITHUB_SHA', '')
    try:
        claim = latest_reconcile(source, today)
    except Exception:
        # Never expose exception details from a native witness or signed redirect.
        claim = None
    if claim:
        receipts['re8ch-reconcile.json'] = claim
        reason = 'Scoped native evidence available'
    return receipts, revision, reason, claim['sourceRevision'] if claim else None


def render(output, receipts, source_revision, today, reason, *, reconcile_revision=None):
    catalog = json.loads((ROOT / 'customers/customers.json').read_text())
    output.mkdir(parents=True, exist_ok=True)
    summary = {'schemaVersion': 1, 'product': 'siren', 'evidenceStatus': reason, 'customers': []}
    for customer in catalog['customers']:
        item = {'id': customer['id'], 'name': customer['name'], 'relationship': 'customer', 'tracks': []}
        onboarded = onboarded_tracks(customer)
        for track in TRACKS:
            key = f"{customer['id']}-{track}.json"
            revision = reconcile_revision if key == 're8ch-reconcile.json' and reconcile_revision else source_revision
            badge, details = status(receipts.get(key), customer['id'], track, revision, today, track in onboarded)
            (output / key).write_text(json.dumps(badge, sort_keys=True) + '\n')
            item['tracks'].append(details)
        summary['customers'].append(item)
    (output / 'index.json').write_text(json.dumps(summary, sort_keys=True) + '\n')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--out', type=Path, required=True)
    a = p.parse_args()
    catalog = json.loads((ROOT / 'customers/customers.json').read_text())
    today = dt.datetime.now(dt.timezone.utc).date()
    receipts, revision, reason, reconcile_revision = customer_evidence(catalog, today)
    render(a.out, receipts, revision, today, reason, reconcile_revision=reconcile_revision)


if __name__ == '__main__':
    main()
