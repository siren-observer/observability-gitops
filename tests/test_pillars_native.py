"""Pin the supplier's bounded datapath contract independently of scrape availability."""
from pathlib import Path
import re

import yaml


def test_advanced_fabric_measures_direct_and_windowed_traffic_separately():
    root = Path(__file__).resolve().parents[1]
    with (root / "clusters/re8ch/resources.yaml").open() as stream:
        spec = next(doc["spec"] for doc in yaml.safe_load_all(stream)
                    if doc and doc["kind"] == "VMServiceScrape"
                    and doc["metadata"]["name"] == "advanced-fabric-node-measurements")
    assert spec["namespaceSelector"]["matchNames"] == ["kube-system"]
    assert spec["selector"]["matchLabels"] == {
        "app.kubernetes.io/name": "advanced-fabric-node-exporter"}
    endpoint, = spec["endpoints"]
    keep, = endpoint["metricRelabelConfigs"]
    assert keep["action"] == "keep" and keep["sourceLabels"] == ["__name__"]
    for name in ("measurement_state", "observable", "structural_evidence_coverage",
                 "tracking_ready", "datapath_up", "datapath_observed_timestamp_seconds",
                 "cilium_drop_count_total", "cilium_forward_count_total",
                 "cilium_endpoint_regenerations_total", "cilium_errors_warnings_total",
                 "cilium_endpoint_state", "cilium_controllers_failing", "hubble_drop_total",
                 "hubble_flows_processed_total", "hubble_lost_events_total"):
        assert re.fullmatch(keep["regex"], "advanced_fabric_" + name)
    for name in ("hubble_drop_total", "advanced_fabric_hubble_destination",
                 "advanced_fabric_cilium_unreviewed_total", "cilium_endpoint_state"):
        assert not re.fullmatch(keep["regex"], name)
