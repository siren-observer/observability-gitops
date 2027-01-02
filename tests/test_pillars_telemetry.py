"""Pillars' embedded Envoy shares the Cilium pod's network namespace."""
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]


def scrape(path):
    with (ROOT / path / "resources.yaml").open() as f:
        return next(o["spec"] for o in yaml.safe_load_all(f)
                    if o and o["kind"] == "VMPodScrape" and
                    o["metadata"]["name"] == "cilium-envoy-gateway")


def test_discover_embedded_envoy_once_per_agent():
    spec = scrape("clusters/re8ch")
    assert spec == scrape("releases/observability-domain-observability-system")
    assert spec["namespaceSelector"]["matchNames"] == ["kube-system"]
    assert spec["selector"]["matchLabels"] == {"k8s-app": "cilium"}
    endpoint, = spec["podMetricsEndpoints"]
    # The chart publishes this named port exactly once even when its
    # embedded Envoy has no standalone pod or declared metrics port.
    assert endpoint["port"] == "health"
    assert "targetPort" not in endpoint
    assert endpoint["path"] == "/metrics"
    labels = {r["targetLabel"]: r for r in endpoint["relabelConfigs"]}
    address = labels["__address__"]
    assert address["sourceLabels"] == ["__address__"]
    for host in ("192.0.2.1", "[2001:db8::1]"):
        match = re.fullmatch(address["regex"], f"{host}:9879")
        assert address["replacement"].replace("${1}", match[1]) == f"{host}:9964"
    assert labels["endpoint"]["replacement"] == "envoy-metrics"
    assert labels["node"]["sourceLabels"] == ["__meta_kubernetes_pod_node_name"]
    assert labels["service"]["replacement"] == "cilium-envoy-gateway"
    assert labels["signal_domain"]["replacement"] == "network"
    keep, *backend = endpoint["metricRelabelConfigs"]
    assert keep["action"] == "keep" and keep["sourceLabels"] == ["__name__"]
    for metric in ("http_downstream_cx_rx_bytes_total", "tcp_proxy_downstream_cx_rx_bytes_total",
                   "listener_downstream_cx_rx_bytes_total", "http_downstream_rq_total",
                   "server_uptime"):
        assert re.fullmatch(keep["regex"], "envoy_" + metric)
    for metric in ("cluster_upstream_rq_xx", "cluster_upstream_rq_time_bucket", "http_downstream_rq_xx"):
        assert re.fullmatch(keep["regex"], "envoy_" + metric)
    for metric in ("cluster_internal_upstream_rq_xx", "cluster_upstream_cx_length_ms_bucket"):
        assert not re.fullmatch(keep["regex"], "envoy_" + metric)
    cluster = "kube-system/cilium-gateway-re8ch-gateway-canary/advfab-system_advfab-public-api_80"
    found = {r["targetLabel"]: re.fullmatch(r["regex"], cluster)[int(r["replacement"][2])] for r in backend}
    assert found == {"gateway": "re8ch-gateway-canary", "backend_namespace": "advfab-system",
                     "backend_service": "advfab-public-api"}


def test_envoy_filters_raw_stats_before_transfer():
    endpoint, = scrape("clusters/re8ch")["podMetricsEndpoints"]
    assert (endpoint["scrapeTimeout"], endpoint["interval"]) == ("20s", "30s")
    pattern, = endpoint["params"]["filter"]
    for name in ("server.uptime", "server.live", "http.ingress.downstream_rq_total",
                 "http.ingress.downstream_rq_completed", "http.ingress.downstream_rq_5xx",
                 "http.ingress.downstream_cx_rx_bytes_total",
                 "tcp.example.org.downstream_cx_tx_bytes_total",
                 "listener.192.0.2.1_443.downstream_cx_total",
                 "listener.[::1]_443.downstream_cx_active",
                 "cluster.kube-system/cilium-gateway-g/ns_svc_80.upstream_rq_5xx",
                 "cluster.kube-system/cilium-gateway-g/ns_svc_80.upstream_rq_time"):
        assert re.search(pattern, name)
    for name in ("cluster.backend.upstream_rq_time",
                 "cluster.kube-system/cilium-gateway-g/ns_svc_80.internal.upstream_rq_5xx",
                 "listener.192.0.2.1_443.worker_1.downstream_cx_total",
                 "http.ingress.downstream_rq_time", "server.memory_allocated"):
        assert not re.search(pattern, name)
