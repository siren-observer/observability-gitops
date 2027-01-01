"""Siren queries and targets must agree with the customer exporter contract."""
import json
import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
SOURCE = list(yaml.safe_load_all((ROOT / 'clusters/re8ch/resources.yaml').read_text()))


def resource(kind, name):
    [item] = [obj for obj in SOURCE if obj['kind'] == kind and obj['metadata']['name'] == name]
    return item


def test_only_patroni_uses_the_migrated_listener():
    service = resource('Service', 'pigsty-pg-re8ch-exporters')
    scrape = resource('VMServiceScrape', 'pigsty-postgresql')['spec']
    labels = scrape['selector']['matchLabels']
    assert labels == {'app.kubernetes.io/name': service['metadata']['name']}
    assert scrape['namespaceSelector']['matchNames'] == [service['metadata']['namespace']]
    endpoints = {item['port']: item for item in scrape['endpoints']}
    assert set(endpoints) == {p['name'] for p in service['spec']['ports']}
    assert [key for key, ep in endpoints.items() if 'relabelConfigs' in ep] == ['metrics-patroni']
    [rule] = endpoints['metrics-patroni']['relabelConfigs']
    assert rule['sourceLabels'] == [rule['targetLabel']] == ['__address__']
    [subset] = resource('Endpoints', service['metadata']['name'])['subsets']
    [address] = subset['addresses']
    [port] = [p['port'] for p in subset['ports'] if p['name'] == 'metrics-patroni']
    assert re.fullmatch(rule['regex'], f"{address['ip']}:{port}")
    assert not re.fullmatch(rule['regex'], f"192.0.2.1:{port}")
    listener, listener_port = rule['replacement'].split(':')
    assert listener != address['ip'] and int(listener_port) == port


def test_replica_only_lag_and_current_exporter_metrics():
    groups = resource('VMRule', 're8ch-observability')['spec']['groups']
    rules = {rule.get('alert'): rule['expr'] for group in groups for rule in group['rules']}
    assert 'pg_up == 0' in rules['Re8chPostgreSQLExporterDown']
    assert 'unless on (job, instance) pg_up' in rules['Re8chPostgreSQLExporterDown']
    assert 'increase(pg_exporter_scrape_error_count[' in rules['Re8chPostgreSQLScrapeErrors']
    assert 'pg_lag > 300 and on (job, instance) pg_is_in_recovery == 1' in rules['Re8chPostgreSQLReplicationLag']
    dashboards = resource('ConfigMap', 're8ch-observability-dashboards')['data']
    panels = json.loads(dashboards['re8ch-stateful.json'])['panels']
    lag_queries = [target['expr'] for p in panels if 'Replication lag' in p['title'] for target in p['targets']]
    assert 'unless on (job, instance) patroni_postgres_running' in rules['Re8chPatroniPostgresUnavailable']
    assert any('patroni_primary * on (job, instance) patroni_postgres_running' in t['expr']
               for p in panels for t in p['targets'])
    assert len(lag_queries) == 1
    assert all('pg_lag and on (job, instance) pg_is_in_recovery == 1' in q for q in lag_queries)


def test_backup_age_alert_uses_the_newest_backup_of_any_type():
    groups = resource('VMRule', 're8ch-observability')['spec']['groups']
    rules = {rule.get('alert'): rule for group in groups for rule in group['rules']}
    stale = rules['Re8chPostgreSQLBackupStale']
    metric = 'pgbackrest_backup_since_last_completion_seconds{job="pigsty-pg-re8ch-exporters"}'
    assert stale['expr'] == f'min by (stanza) ({metric}) > {26 * 3600}'
    assert stale['labels']['severity'] == 'critical'
    assert rules['Re8chPostgreSQLBackupUnobserved']['expr'] == f'absent({metric})'
