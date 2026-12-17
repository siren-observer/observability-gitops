"""Hold the reviewed cluster writer fence around one complete workflow transaction."""
import argparse
import json
import os
import subprocess
from pathlib import Path

import yaml
from ssa_executor import Executor
from writer_fence import hold


def run(script, *, contract=None, cluster=None, results=()):
    if contract:
        declared = yaml.safe_load(Path(contract).read_text())['spec']['target']['cluster']
        if cluster and cluster != declared:
            raise ValueError('writer cluster differs from the contract')
        cluster = declared
    if not cluster:
        raise ValueError('writer requires an explicit contract or reviewed cluster')
    protocol = os.environ.get('CLOUD_SSA_WRITER_PROTOCOL', '')
    if protocol not in {'', 'shared-v1'}:
        raise ValueError('unsupported writer protocol')
    if protocol == 'shared-v1' and cluster == 're8ch':
        with hold(Executor().command):
            child_env = os.environ.copy()
            child_env.pop('CLOUD_SSA_WRITER_PROTOCOL', None)
            subprocess.run(['bash', '-euo', 'pipefail', str(script)], check=True, env=child_env)
            for result_path in results:
                path = Path(result_path)
                if path.exists():
                    result = json.loads(path.read_text())
                    if result.get('outcome') not in {'healthy', 'applied', 'rolled-back', 'unchanged'}:
                        raise ValueError('writer result requires audited ownership recovery')
    else:
        # Other cluster APIs retain their existing independent writer protocol.
        subprocess.run(['bash', '-euo', 'pipefail', str(script)], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--contract')
    parser.add_argument('--cluster')
    parser.add_argument('--result', type=Path, action='append', default=[])
    parser.add_argument('script', type=Path)
    args = parser.parse_args()
    run(args.script, contract=args.contract, cluster=args.cluster, results=args.result)
