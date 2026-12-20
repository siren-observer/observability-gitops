"""Render original dashboard files for Grafana file provisioning, with Re8ch datasource names."""
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {'Pigsty': ROOT/'upstream/pigsty/files/grafana/pgsql', 'Re8ch': ROOT/'upstream/re8ch'}


def adapt(value):
    if isinstance(value, list):
        return [adapt(x) for x in value]
    if isinstance(value, dict):
        obj = {k: adapt(v) for k, v in value.items()}
        if obj.get('uid') in ('$dsn', '${dsn}') and obj.get('type') == 'prometheus':
            obj.update(type='postgres', uid='${dsn}')
        if obj.get('uid') in ('ds-vlogs', 're8ch-loki'):
            obj.update(type='victoriametrics-logs-datasource', uid='re8ch-vlogs')
        if obj.get('name') == 'job' and obj.get('query') == 'pgsql':
            obj.update(query='pigsty-pg-re8ch-exporters',current={'text':'pigsty-pg-re8ch-exporters','value':'pigsty-pg-re8ch-exporters'})
        return obj
    if isinstance(value, str):
        return re.sub(r'\bpg_in_recovery\b','pg_is_in_recovery',value).replace('job="pgsql"', 'job="pigsty-pg-re8ch-exporters"')
    return value


def nuclio_logs(board):
    # Preserve the original panels and adapt LogQL filters to LogsQL.
    for var in board['templating']['list']:
        if var['type'] == 'query':
            var.update(type='textbox', query='.*', multi=False, includeAll=False,
                       current={'text':'.*','value':'.*'})
            var.pop('datasource', None)
    for panel in board['panels']:
        for target in panel['targets']:
            selector, filters = target['expr'].split('}', 1)
            expr = 'k8s.namespace.name:~"nuclio|^nuclio-.*"'
            fields = {'namespace':'k8s.namespace.name','function':'k8s.pod.name',
                      'layer':'layer','pod':'k8s.pod.name','node':'k8s.node.name'}
            for field, val in re.findall(r'(\w+)=~"([^"]+)"', selector):
                expr += f' {fields[field]}:~"{val}"'
            for op, val in re.findall(r'([|!]~) "([^"]+)"', filters):
                expr += (' NOT ' if op == '!~' else ' ') + '_msg:~' + json.dumps(val)
            target.update(expr=expr, queryType='instant')


def dashboards():
    for folder, root in SOURCES.items():
        for path in sorted(root.glob('*.json')):
            board = adapt(json.loads(path.read_text()))
            board['id'] = None
            if board['uid'] == 're8ch-nuclio-logs':
                nuclio_logs(board)
            if board['uid'] == 're8ch-kubernetes':
                board['tags'] = sorted(set(board.get('tags', [])) | {'Kubernetes', 'Harbor', 'Nuclio'})
            yield folder, board


def packed():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for folder, board in dashboards():
            uid = board['uid']
            if not re.fullmatch('[-a-zA-Z0-9_]+', uid):
                raise ValueError(uid)
            body = json.dumps(board, ensure_ascii=False, separators=(',',':')).encode()
            entry = tarfile.TarInfo(f'{folder}/{uid}.json')
            entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))
    return base64.b64encode(gzip.compress(output.getvalue(), mtime=0)).decode()


if __name__ == '__main__':
    data = packed()
    bridge = (ROOT/'grafana/siren-discovery.html').read_text()
    digest = hashlib.sha256((data+bridge).encode()).hexdigest()
    patch = ROOT/'clusters/re8ch/grafana-library.patch.yaml'
    patch.write_text('''apiVersion: v1
kind: ConfigMap
metadata:
  name: re8ch-grafana-dashboard-providers
  namespace: observability-system
data:
  library.b64: ''' + data + '\n  siren-discovery.html: |\n' + ''.join('    '+x+'\n' for x in bridge.splitlines()))
    path = ROOT/'clusters/re8ch/resources.yaml'
    path.write_text(re.sub('libraryDigest=[a-f0-9]+', 'libraryDigest='+digest, path.read_text()))
