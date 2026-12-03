import contextlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def wrapper(monkeypatch):
    events = []
    @contextlib.contextmanager
    def hold(command):
        events.append('claim')
        try:
            yield
        except BaseException:
            events.append('retain')
            raise
        else:
            events.append('release')
    monkeypatch.setitem(sys.modules, 'writer_fence', SimpleNamespace(hold=hold))
    monkeypatch.setitem(sys.modules, 'ssa_executor', SimpleNamespace(Executor=lambda: SimpleNamespace(command=lambda: None)))
    spec = importlib.util.spec_from_file_location('shared_writer_fixture', ROOT / 'operations/releases/shared_writer.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, events


@pytest.mark.parametrize('cluster,protocol,expected', [('re8ch','shared-v1',['claim','release']), ('other','shared-v1',[]), ('re8ch','',[])])
def test_fence_encloses_complete_transaction(wrapper, tmp_path, monkeypatch, cluster, protocol, expected):
    module, events = wrapper
    script = tmp_path / 'transaction.sh'
    marker = tmp_path / 'state'
    script.write_text('printf hydrated > "' + str(marker) + '"\nprintf applied >> "' + str(marker) + '"\nprintf persisted >> "' + str(marker) + '"\n')
    monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL', protocol)
    module.run(script, cluster=cluster)
    assert marker.read_text() == 'hydratedappliedpersisted'
    assert events == expected


def test_failed_transaction_retains_ownership(wrapper, tmp_path, monkeypatch):
    module, events = wrapper
    script = tmp_path / 'failed.sh'
    script.write_text('exit 23\n')
    monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL','shared-v1')
    with pytest.raises(Exception):
        module.run(script, cluster='re8ch')
    assert events == ['claim','retain']


def test_contract_cluster_mismatch_fails_before_fence(wrapper, tmp_path):
    module, events = wrapper
    contract = tmp_path / 'contract.yaml'
    contract.write_text('spec:\n  target:\n    cluster: other\n')
    with pytest.raises(ValueError, match='differs'):
        module.run(tmp_path/'never.sh', contract=contract, cluster='re8ch')
    assert events == []


def test_mutation_steps_use_shared_transaction_wrapper():
    import yaml
    for path in (ROOT / '.github/workflows').glob('*.yml'):
        workflow = yaml.safe_load(path.read_text())
        for job in workflow.get('jobs', {}).values():
            for step in job.get('steps', []):
                script = step.get('run','')
                if ('ssa_executor.py' in script or ('kubectl apply' in script and '--dry-run=server' not in script)):
                    assert 'shared_writer.py' in script, (path,step.get('name'))
                    assert script.index('RE8CH_WRITER_BODY') < script.index('ssa_executor.py' if 'ssa_executor.py' in script else 'kubectl apply')
