"""Regenerate the README customer tables from customers/customers.json.

`--check` fails when a README drifts from the registry, so registering a
customer is one reviewed catalog entry plus this script's output.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import urllib.parse

ROOT = Path(__file__).resolve().parents[2]
TRACKS = ('installation', 'reconcile', 'live-read')
HEADERS = {
    'README.md': '| Customer | Native installation | Native reconcile | Live data read |',
    'README.zh-CN.md': '| 客户 | 原生安装 | 原生协调（reconcile） | 实时数据读取 |',
}
START, END = '<!-- customers:start -->', '<!-- customers:end -->'


def table(catalog, header):
    base = catalog['publicStatusBase']
    rows = [header, '| --- | --- | --- | --- |']
    for customer in catalog['customers']:
        cells = []
        for track in TRACKS:
            endpoint = urllib.parse.quote(f"{base}/{customer['id']}-{track}.json", safe='')
            cells.append(f"[![{customer['name']} {track}](https://img.shields.io/endpoint?url={endpoint})]"
                         f"({base}/index.json)")
        rows.append(f"| **{customer['name']}** | " + ' | '.join(cells) + ' |')
    return '\n'.join(rows)


def render(text, catalog, header):
    head, rest = text.split(START, 1)
    _, tail = rest.split(END, 1)
    return f'{head}{START}\n{table(catalog, header)}\n{END}{tail}'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    catalog = json.loads((ROOT / 'customers/customers.json').read_text())
    drift = []
    for name, header in HEADERS.items():
        path = ROOT / name
        current = path.read_text()
        expected = render(current, catalog, header)
        if current != expected:
            drift.append(name)
            if not args.check:
                path.write_text(expected)
    if args.check and drift:
        sys.exit('customer table drifts from customers/customers.json: ' + ', '.join(drift))


if __name__ == '__main__':
    main()
