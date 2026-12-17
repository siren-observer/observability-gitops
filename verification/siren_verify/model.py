"""Extract the observation model (rules, consumers, topology) from GitOps YAML."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import yaml

from . import promql as P


@dataclass
class Rule:
    kind: str  # "record" | "alert"
    name: str
    expr: str
    group: str
    interval: Optional[float]
    for_s: float = 0.0
    source: str = ""
    node: Optional[P.Node] = None
    parse_error: Optional[str] = None


@dataclass
class Query:
    """A consumer query: a dashboard panel target or a Grafana alert query."""

    consumer: str  # "dashboard" | "grafana-alert"
    where: str
    datasource: str  # resolved datasource uid
    expr: str
    no_data_state: Optional[str] = None
    node: Optional[P.Node] = None
    parse_error: Optional[str] = None


@dataclass
class Model:
    rules: list[Rule] = field(default_factory=list)
    queries: list[Query] = field(default_factory=list)
    datasources: dict[str, dict] = field(default_factory=dict)  # uid -> {url,type,default}
    vmalert: list[dict] = field(default_factory=list)  # {name, datasource, remote_write, remote_read}
    scrapes: dict[str, list[float]] = field(default_factory=dict)  # name -> intervals (s)
    scrape_specs: dict[str, dict] = field(default_factory=dict)  # name -> {kind, spec}
    files: list[str] = field(default_factory=list)

    @property
    def recorded(self) -> set[str]:
        return {r.name for r in self.rules if r.kind == "record"}

    @property
    def default_datasource(self) -> Optional[str]:
        for uid, d in self.datasources.items():
            if d.get("default"):
                return uid
        return None

    def datasource_for_url(self, url: str) -> Optional[str]:
        target = _endpoint(url)
        for uid, d in self.datasources.items():
            if _endpoint(d.get("url", "")) == target:
                return uid
        return None


def _endpoint(url: str) -> tuple[str, int]:
    u = urlparse(url)
    host = (u.hostname or "").replace(".svc.cluster.local", ".svc")
    return host, u.port or (443 if u.scheme == "https" else 80)


def _dur(v) -> Optional[float]:
    if v in (None, ""):
        return None
    try:
        return P.parse_duration(str(v))
    except P.ParseError:
        return None


_GRAFANA_VARS = {"$__rate_interval": "5m", "$__interval": "1m", "$__range": "1h",
                  "${__rate_interval}": "5m", "${__interval}": "1m", "${__range}": "1h"}


def _parse(obj) -> None:
    text = obj.expr
    for k, v in _GRAFANA_VARS.items():
        text = text.replace(k, v)
    try:
        obj.node = P.parse(text)
    except P.ParseError as exc:
        obj.parse_error = str(exc)


def _ds_uid(ds) -> Optional[str]:
    if isinstance(ds, dict):
        return ds.get("uid")
    if isinstance(ds, str) and ds and not ds.startswith("$"):
        return ds
    return None


def _walk_panels(panels):
    for p in panels or []:
        yield p
        yield from _walk_panels(p.get("panels"))


def load(paths: list[Path]) -> Model:
    m = Model()
    docs = []
    for path in paths:
        files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
        for f in files:
            try:
                for d in yaml.safe_load_all(f.read_text()):
                    if isinstance(d, dict):
                        docs.append((str(f), d))
                m.files.append(str(f))
            except yaml.YAMLError:
                continue
    dashboards: list[tuple[str, str, dict]] = []
    for src, d in docs:
        kind = d.get("kind")
        meta = d.get("metadata") or {}
        spec = d.get("spec") or {}
        name = meta.get("name", "?")
        if kind in ("VMRule", "PrometheusRule"):
            for g in spec.get("groups") or []:
                for r in g.get("rules") or []:
                    rule = Rule(
                        kind="record" if "record" in r else "alert",
                        name=r.get("record") or r.get("alert"),
                        expr=str(r.get("expr", "")),
                        group=g.get("name", ""),
                        interval=_dur(g.get("interval")),
                        for_s=_dur(r.get("for")) or 0.0,
                        source=f"{src}:{name}",
                    )
                    _parse(rule)
                    m.rules.append(rule)
        elif kind == "VMAlert" and spec:
            m.vmalert.append({
                "name": name,
                "datasource": (spec.get("datasource") or {}).get("url"),
                "remote_write": (spec.get("remoteWrite") or {}).get("url"),
                "remote_read": (spec.get("remoteRead") or {}).get("url"),
                "evaluation_interval": _dur(spec.get("evaluationInterval")),
            })
        elif kind and kind.startswith("VM") and kind.endswith("Scrape"):
            eps = spec.get("endpoints") or spec.get("podMetricsEndpoints") or spec.get("targetEndpoints") or [spec]
            ivs = [_dur(e.get("interval") or e.get("scrapeInterval") or spec.get("interval")) for e in eps]
            m.scrapes[name] = [i for i in ivs if i]
            m.scrape_specs[name] = {"kind": kind, "spec": spec, "source": src}
        elif kind == "ConfigMap":
            for key, val in (d.get("data") or {}).items():
                if key == "datasources.yaml":
                    for ds in (yaml.safe_load(val) or {}).get("datasources") or []:
                        m.datasources[ds.get("uid")] = {
                            "url": ds.get("url", ""), "type": ds.get("type"),
                            "default": bool(ds.get("isDefault")), "name": ds.get("name"),
                        }
                elif key.endswith(".json"):
                    try:
                        j = json.loads(val)
                    except ValueError:
                        continue
                    if isinstance(j, dict) and "panels" in j:
                        dashboards.append((key, name, j))
                elif key.endswith(".yaml") and "groups" in val and "datasourceUid" in val:
                    for g in (yaml.safe_load(val) or {}).get("groups") or []:
                        for r in g.get("rules") or []:
                            for q in r.get("data") or []:
                                expr = (q.get("model") or {}).get("expr")
                                if expr and q.get("datasourceUid") != "__expr__":
                                    qq = Query("grafana-alert", f"{r.get('title')} [{q.get('refId')}]",
                                               q.get("datasourceUid"), expr, r.get("noDataState"))
                                    _parse(qq)
                                    m.queries.append(qq)
    default = m.default_datasource
    for key, cm, dash in dashboards:
        for p in _walk_panels(dash.get("panels")):
            pds = _ds_uid(p.get("datasource"))
            for t in p.get("targets") or []:
                expr = t.get("expr")
                if not expr:
                    continue
                uid = _ds_uid(t.get("datasource")) or pds or default
                dtype = (m.datasources.get(uid) or {}).get("type")
                if dtype and dtype != "prometheus":
                    continue
                q = Query("dashboard", f"{key} › {p.get('title', '?')}", uid or "?", expr)
                _parse(q)
                m.queries.append(q)
    return m
