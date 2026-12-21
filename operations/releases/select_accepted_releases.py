#!/usr/bin/env python3
"""Select healthy accepted releases using only exact state ConfigMap GETs.

This snapshot reduces empty jobs; execution must re-read and authorize its state.
"""
import argparse
import concurrent.futures
import json
from pathlib import Path
import subprocess
import tempfile
import time
import jsonschema
from unified_bundle import validate_schema

from kube_transport import transient_failure
from operation_materialize import InventoryDrift, accepted_bundle, state_configmap_name
from profile import ROOT, replay_matrix


def read_failure_reason(result):
    message = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    for marker, reason in (
        ('certificate signed by unknown authority', 'state-read-untrusted-ca'),
        ('forbidden', 'state-read-forbidden'),
        ('unauthorized', 'state-read-unauthorized'),
        ('server has asked for the client to provide credentials', 'state-read-unauthorized'),
        ('unable to load root certificates', 'state-read-invalid-ca'),
        ('certificate is valid for', 'state-read-tls-name-mismatch'),
        ('connection refused', 'state-read-connection-refused'),
        ('i/o timeout', 'state-read-timeout'),
        ('context deadline exceeded', 'state-read-timeout'),
    ):
        if marker in message:
            return reason
    return 'state-read-failed'


def read_state(argv, runner, sleeper):
    for attempt in range(3):
        try:
            result=runner(argv,capture_output=True,text=True,timeout=10)
        except subprocess.TimeoutExpired:
            if attempt == 2:raise
        else:
            if not result.returncode or not transient_failure(result.stdout,result.stderr) or attempt == 2:
                return result
        sleeper(2 ** attempt)
    raise AssertionError('bounded state read exhausted without a result')


def select(matrix, root=ROOT, runner=subprocess.run, sleeper=time.sleep):
    selected, skipped, invalid = [], [], []
    with tempfile.TemporaryDirectory(prefix='accepted-selector-') as directory:
        def inspect(entry):
            release=entry['release-id']
            path=Path(directory)/(release+'.json')
            try:
                result=read_state(['kubectl','get','configmap',state_configmap_name(release),'--namespace',entry['namespace'],
                                  '--ignore-not-found','-o','json'],runner,sleeper)
                if result.returncode:
                    return 'invalid',release,read_failure_reason(result),entry
                if not result.stdout.strip():
                    return 'skipped',release,'no-accepted-state',entry
                cm=json.loads(result.stdout)
                if not isinstance(cm,dict):raise ValueError('invalid state envelope')
                raw=cm.get('data',{}).get('accepted-state.json')
                if not raw:
                    return 'skipped',release,'no-accepted-state',entry
                state=json.loads(raw)
                validate_schema(state,"release-accepted-state.schema.json")
                if state.get('blocked') or state.get('suspended'):
                    return 'skipped',release,'blocked-or-suspended',entry
                if not state.get('acceptedDigest',state.get('healthyDigest')) or state.get('acceptedDigest',state.get('healthyDigest'))!=state.get('appliedDigest'):
                    return 'skipped',release,'not-healthy-accepted',entry
                path.write_text(json.dumps(cm))
                accepted_bundle(path,root/entry['contract'])
                return 'selected',release,'',entry
            except InventoryDrift:
                return 'skipped',release,'degraded: inventory changed, reviewed publication required',entry
            except subprocess.TimeoutExpired:
                return 'invalid',release,'state-read-timeout',entry
            except (ValueError,KeyError,TypeError,jsonschema.ValidationError):
                return 'invalid',release,'invalid-or-changed-acceptance',entry
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4,max(1,len(matrix)))) as pool:
            results=list(pool.map(inspect,matrix))
        for kind,release,reason,entry in results:
            if kind=='selected':selected.append(entry)
            elif kind=='skipped':skipped.append((release,reason))
            else:invalid.append((release,reason))
    return selected,skipped,invalid


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--github-output',type=Path,required=True)
    parser.add_argument('--summary',type=Path,required=True)
    parser.add_argument('--selection-report',type=Path)
    args=parser.parse_args()
    selected,skipped,invalid=select(replay_matrix())
    if args.selection_report:
        args.selection_report.write_text(json.dumps({
            'customer': 're8ch',
            'eligible': [entry['release-id'] for entry in selected],
            'excluded': dict(skipped + invalid),
        }, sort_keys=True))
    with args.github_output.open('a') as output:
        output.write('matrix='+json.dumps({'include':selected},separators=(',',':'))+'\n')
        output.write('has-accepted='+('true' if selected else 'false')+'\n')
        output.write(f'invalid={len(invalid)}\n')
    with args.summary.open('a') as summary:
        summary.write(f'Accepted observability-metering selection: {len(selected)} eligible, {len(skipped)} skipped, {len(invalid)} invalid.\n\n')
        summary.write('| Re8ch release | Replay eligibility |\n| --- | --- |\n')
        for entry in selected:
            summary.write(f"| `{entry['release-id']}` | eligible |\n")
        for release,reason in skipped+invalid:
            summary.write(f'| `{release}` | {reason} |\n')
            if reason.startswith('degraded:'):
                print(f'::warning title=Re8ch inventory drift::{release} {reason}')
    for release,reason in invalid:
        print(f'::warning title=Observability metering acceptance selection::{release}: {reason}')


if __name__=='__main__':
    main()
