"""Project a qualified native executor result to the reconcile track only."""
import datetime as dt
import io
import json
import os
from pathlib import Path
import urllib.request
import zipfile

import yaml

from operations.customers.render_status import ArtifactRedirect, REPOSITORY, ROOT, TRACKS, github, validate
from operations.releases.unified_bundle import canonical, digest, validate_schema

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


def qualify(run, result, revision, today):
    release = result['releaseId']
    if release not in SCOPES or result.get('outcome') != 'applied':
        return None
    validate_schema(result, 'release-operation-result.schema.json')
    contract = yaml.safe_load((ROOT / 'contracts' / (release + '.yaml')).read_text())
    spec = contract['spec']
    provenance = spec['provenance']
    application = result['application']
    inventory = application['appliedInventory']
    finished = dt.datetime.fromisoformat(result['finishedAt']).astimezone(dt.timezone.utc)
    if (contract['metadata']['name'] != release or spec['target']['cluster'] != 're8ch'
            or provenance['repository'] != REPOSITORY or provenance['workflow'] != WORKFLOW
            or provenance['ref'] != 'refs/heads/main'
            or result['observedDigest'] != result['approvedDigest'] or 'rollbackDigest' in result
            or application['status'] != 'complete' or inventory != application['attemptedInventory']
            or not inventory or digest(canonical(inventory)) != result['inventoryDigest']
            or result['inventoryDigest'] != spec['inventory']['digest']
            or not dt.datetime.fromisoformat(run['run_started_at']) <= finished <= dt.datetime.fromisoformat(run['updated_at'])):
        return None
    scope = [component for kind, component in SCOPES[release].items()
             if any(item.startswith(kind + '/') for item in inventory)]
    if not scope:
        return None
    return validate({'schemaVersion': 1, 'customer': 're8ch', 'track': 'reconcile', 'scope': scope,
                     'observedDay': finished.date().isoformat(), 'sourceRevision': revision,
                     'outcome': 'applied', 'evidenceKind': TRACKS['reconcile'][0]},
                    're8ch', 'reconcile', revision, today)


def latest(revision, today):
    runs = github('/actions/workflows/static-release.yml/runs?branch=main&per_page=1')['workflow_runs']
    if not runs:
        return None
    run = runs[0]
    if (run['head_branch'] != 'main' or run['head_repository']['full_name'] != REPOSITORY
            or run['head_sha'] != revision or run['path'] != WORKFLOW or run['event'] != 'workflow_dispatch'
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
    url = f"https://api.github.com/repos/{REPOSITORY}/actions/artifacts/{int(artifact['id'])}/zip"
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + os.environ['GITHUB_TOKEN']})
    with urllib.request.build_opener(ArtifactRedirect()).open(request, timeout=30) as response:
        raw = response.read(65537)
    if len(raw) > 65536 or digest(raw) != artifact['digest']:
        return None
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if archive.namelist() != ['static-release-result.json'] or archive.infolist()[0].file_size > 65536:
            return None
        return qualify(run, json.loads(archive.read('static-release-result.json')), revision, today)


if __name__ == '__main__':
    try:
        claim = latest(os.environ['GITHUB_SHA'], dt.datetime.now(dt.timezone.utc).date())
        if claim:
            directory = Path(os.environ['RUNNER_TEMP']) / 'customer-status'
            directory.mkdir()
            (directory / 're8ch-reconcile.json').write_text(json.dumps(claim) + '\n')
        else:
            print('No qualified native reconcile receipt. Customer tracks remain unknown.')
    except Exception:
        # Schema and HTTP exceptions can contain private evidence.
        raise SystemExit('Unable to validate the latest native receipt.') from None
