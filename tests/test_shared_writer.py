import contextlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class SharedWriterTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        @contextlib.contextmanager
        def hold(command):
            self.events.append('claim')
            try:
                yield
            except BaseException:
                self.events.append('retain')
                raise
            else:
                self.events.append('release')
        modules = {'writer_fence': SimpleNamespace(hold=hold), 'ssa_executor': SimpleNamespace(Executor=lambda: SimpleNamespace(command=lambda: None))}
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location('shared_writer_fixture', ROOT / 'operations/releases/shared_writer.py')
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)

    def test_fence_encloses_complete_transaction(self):
        for cluster, protocol, expected in [('re8ch','shared-v1',['claim','release']), ('other','shared-v1',[]), ('re8ch','',[])]:
            with self.subTest(cluster=cluster,protocol=protocol), tempfile.TemporaryDirectory() as directory:
                self.events.clear()
                script = Path(directory) / 'transaction.sh'
                marker = Path(directory) / 'state'
                script.write_text('printf hydrated > "' + str(marker) + '"\nprintf applied >> "' + str(marker) + '"\nprintf persisted >> "' + str(marker) + '"\n')
                with patch.dict(os.environ, {'CLOUD_SSA_WRITER_PROTOCOL': protocol}):
                    self.module.run(script, cluster=cluster)
                self.assertEqual(marker.read_text(),'hydratedappliedpersisted')
                self.assertEqual(self.events, expected)

    def test_failed_transaction_retains_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'failed.sh'
            script.write_text('exit 23\n')
            with patch.dict(os.environ, {'CLOUD_SSA_WRITER_PROTOCOL':'shared-v1'}):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.module.run(script, cluster='re8ch')
            self.assertEqual(self.events,['claim','retain'])

    def test_contract_cluster_mismatch_fails_before_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            contract = Path(directory) / 'contract.yaml'
            contract.write_text('spec:\n  target:\n    cluster: other\n')
            with self.assertRaisesRegex(ValueError,'differs'):
                self.module.run(Path(directory)/'never.sh',contract=contract,cluster='re8ch')
            self.assertEqual(self.events,[])

    def test_mutation_steps_use_shared_transaction_wrapper(self):
        import yaml
        for path in (ROOT/'.github/workflows').glob('*.yml'):
            workflow = yaml.safe_load(path.read_text())
            for job in workflow.get('jobs',{}).values():
                for step in job.get('steps',[]):
                    script=step.get('run','')
                    if 'ssa_executor.py' in script or ('kubectl apply' in script and '--dry-run=server' not in script):
                        self.assertIn('shared_writer.py',script,(path,step.get('name')))
                        self.assertLess(script.index('RE8CH_WRITER_BODY'), script.index('ssa_executor.py' if 'ssa_executor.py' in script else 'kubectl apply'))


    def test_zero_exit_failed_result_retains_ownership(self):
        import json
        for outcome in ['degraded', 'failed', 'unknown', None]:
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                self.events.clear()
                script = Path(directory) / 'success.sh'
                script.write_text('exit 0\n')
                result = Path(directory) / 'result.json'
                result.write_text(json.dumps({'outcome': outcome}))
                with patch.dict(os.environ, {'CLOUD_SSA_WRITER_PROTOCOL':'shared-v1'}):
                    with self.assertRaisesRegex(ValueError,'ownership recovery'):
                        self.module.run(script, cluster='re8ch', results=[result])
                self.assertEqual(self.events,['claim','retain'])

    def test_verified_result_releases_ownership(self):
        import json
        for outcome in ['healthy', 'applied', 'rolled-back', 'unchanged']:
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                self.events.clear()
                script = Path(directory) / 'success.sh'
                script.write_text('exit 0\n')
                result = Path(directory) / 'result.json'
                result.write_text(json.dumps({'outcome': outcome}))
                with patch.dict(os.environ, {'CLOUD_SSA_WRITER_PROTOCOL':'shared-v1'}):
                    self.module.run(script, cluster='re8ch', results=[result])
                self.assertEqual(self.events,['claim','release'])


if __name__ == '__main__':
    unittest.main()
