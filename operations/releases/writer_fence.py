"""CAS ownership of the pre-existing cluster writer Lease; never steal on timeout.

All overlapping writers must participate before an owner enables protocol v1.
A dead holder requires audited recovery after its runner has been fenced.
"""
import contextlib
import contextvars
import os
import json

NAMESPACE = 'tenant-infrastructure'
NAME = 'bounded-cloud-ssa-writer'
PROTOCOL = 'delivery.re8ch.com/writer-protocol'
HELD = contextvars.ContextVar('cloud_ssa_writer_holder', default=None)
RETAIN = contextvars.ContextVar('cloud_ssa_writer_retain', default=False)


def retain_on_failed_result(result):
    if HELD.get() and result.get('outcome') not in {'healthy', 'applied', 'rolled-back'}:
        RETAIN.set(True)


@contextlib.contextmanager
def hold(command, *, holder=None):
    if HELD.get():
        yield HELD.get()
        return
    if holder is None:
        review = {'apiVersion': 'authentication.k8s.io/v1', 'kind': 'SelfSubjectReview'}
        identity = json.loads(command(['kubectl', 'create', '--raw',
            '/apis/authentication.k8s.io/v1/selfsubjectreviews', '-f', '-'], json.dumps(review)).stdout)
        holder = identity.get('status', {}).get('userInfo', {}).get('username')
        if not holder or not holder.startswith('github-actions:'):
            raise ValueError('writer requires the authenticated GitHub execution identity')
    argv = ['kubectl', '-n', NAMESPACE, 'get', 'lease.coordination.k8s.io', NAME, '-o', 'json']
    original = json.loads(command(argv).stdout)
    if original['metadata'].get('annotations', {}).get(PROTOCOL) != 'shared-v1':
        raise ValueError('cluster writer fence is not enabled by the platform owner')
    if original.get('spec', {}).get('holderIdentity'):
        raise ValueError('cluster writer is occupied; retry without rebuilding the signed digest')
    version = original['metadata']['resourceVersion']
    uid = original['metadata']['uid']
    claim = {'metadata': {'resourceVersion': version, 'uid': uid}, 'spec': {'holderIdentity': holder}}
    command(['kubectl', '-n', NAMESPACE, 'patch', 'lease.coordination.k8s.io', NAME,
             '--type=merge', '-p', json.dumps(claim)])
    context_token = HELD.set(holder)
    retain_token = RETAIN.set(False)
    try:
        yield holder
    except BaseException:
        HELD.reset(context_token)
        RETAIN.reset(retain_token)
        # Mutation/transport outcome may be unknown. Never hand ownership to a peer.
        raise
    else:
        retain = RETAIN.get()
        RETAIN.reset(retain_token)
        HELD.reset(context_token)
        if retain:
            return
        current = json.loads(command(argv).stdout)
        if (current['metadata']['uid'] != uid or current.get('spec', {}).get('holderIdentity') != holder):
            raise ValueError('writer fence ownership changed; audited recovery required')
        release = {'metadata': {'resourceVersion': current['metadata']['resourceVersion'], 'uid': uid},
                   'spec': {'holderIdentity': None}}
        command(['kubectl', '-n', NAMESPACE, 'patch', 'lease.coordination.k8s.io', NAME,
                 '--type=merge', '-p', json.dumps(release)])


@contextlib.contextmanager
def optional_hold(command, *, observe_only=False):
    protocol = os.environ.get('CLOUD_SSA_WRITER_PROTOCOL', '')
    if protocol not in {'', 'shared-v1'}:
        raise ValueError('unsupported cluster writer protocol')
    if protocol and not observe_only:
        with hold(command):
            yield
    else:
        yield
