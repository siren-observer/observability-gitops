"""Coverage signals do not authorize writes or decide product delivery."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import sys

import pytest

from operations.coverage import evaluate
from operations.coverage.__main__ import collect, main

NOW = 1800000000
NAME = "pigsty-private-exporters"
SOURCE = f"private/{NAME}"
ENDPOINT = "metrics-pg"


@pytest.fixture
def sample():
    labels = {
        "job": NAME,
        "namespace": "private",
        "endpoint": ENDPOINT,
        "instance": "198.51.100.7:9111",
        "service": NAME,
    }
    stamp = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
    target = {
        "labels": labels,
        "health": "up",
        "lastScrape": stamp,
        "scrapePool": "serviceScrape/customer/metrics/0",
        "lastError": "sensitive witness",
    }

    def vector(value, **extra):
        return {
            "status": "success",
            "data": {
                "result": [
                    {"metric": dict(labels, **extra), "value": [NOW, str(value)]}
                ]
            },
        }

    return {
        "services": {
            "items": [
                {
                    "metadata": {"namespace": "private", "name": NAME},
                    "spec": {"ports": [{"port": 9111, "name": ENDPOINT}]},
                }
            ]
        },
        "slices": {
            "items": [
                {
                    "metadata": {
                        "namespace": "private",
                        "labels": {"kubernetes.io/service-name": NAME},
                    },
                    "ports": [{"port": 9111, "name": ENDPOINT}],
                    "endpoints": [{"addresses": ["198.51.100.7"]}],
                }
            ]
        },
        "scrapes": {
            "items": [
                {
                    "kind": "VMServiceScrape",
                    "metadata": {"namespace": "customer", "name": "metrics"},
                    "spec": {"endpoints": [{"port": ENDPOINT}]},
                }
            ]
        },
        "targets": {"status": "success", "data": {"activeTargets": [target]}},
        "queries": {
            "up": vector(1),
            "samples": vector(NOW),
            "latest": vector(NOW),
            "signals": vector(NOW, signal="pg_db"),
        },
        "policy": {"required": [f"{SOURCE}:{ENDPOINT}"]},
    }


def test_evidence_is_scoped_and_sanitized(sample):
    report = evaluate(sample, NOW)
    assert report["coverage"] == "healthy"
    assert report["providers"] == {"pg_db": {"observed": 1}}
    assert report["inventory"] == {"observed": 1}
    assert report["contracts"] == {"active": 1}
    for raw in ("private", "sensitive", "198.51.100.7", "customer", "9111"):
        assert raw not in json.dumps(report)


def test_advertised_port_detected_independently_of_managed_scrapes(sample):
    extra = deepcopy(sample["services"]["items"][0])
    extra["metadata"]["name"] = "unexpected"
    extra["spec"]["ports"][0]["name"] = "http-metrics"
    sample["services"]["items"].append(extra)
    sample["slices"]["items"][0]["endpoints"].append({"addresses": ["198.51.100.8"]})
    result = evaluate(sample, NOW)
    assert result["inventory"] == {"observed": 1, "missing": 1, "noEndpoints": 1}
    assert result["coverage"] == "degraded"


def test_different_role_on_same_host_does_not_fill_coverage(sample):
    sample["queries"]["signals"]["data"]["result"][0]["metric"]["signal"] = "pgbouncer"
    assert evaluate(sample, NOW)["inventory"] == {"missing": 1}


def test_capacity_and_availability_are_not_coverage(sample):
    sample["queries"]["up"]["data"]["result"][0]["value"][1] = "0"
    assert evaluate(sample, NOW)["targets"] == {"down": 1}
    assert evaluate(sample, NOW + 301)["targets"] == {"stale": 1}


def test_failed_agent_keeps_observed_storage_but_no_authority(sample):
    del sample["targets"]
    report = evaluate(sample, NOW)
    assert report["coverage"] == "unknown"
    assert report["contracts"] == {"unknown": 1}
    assert report["inventory"] == {"observed": 1}


def test_partial_queries_cannot_approve_coverage(sample):
    sample["queries"]["signals"]["isPartial"] = True
    report = evaluate(sample, NOW)
    assert report["coverage"] == "unknown"
    assert report["providers"]["pg_db"] == {"unknown": 1}


def test_required_port_absent_and_silent_pool(sample):
    sample["services"]["items"] = []
    sample["scrapes"]["items"][0]["spec"]["endpoints"].append({"port": "other"})
    report = evaluate(sample, NOW)
    assert report["inventory"] == {"requiredAbsent": 1}
    assert report["contracts"] == {"active": 1, "missing": 1}


def test_retirement_is_explicit_and_never_suppresses_active_targets(sample):
    sample["policy"] = {"retired": [SOURCE]}
    report = evaluate(sample, NOW)
    assert report["inventory"] == {"retired": 1}
    assert report["targets"] == {"unexpectedActive": 1}
    sample["policy"]["required"] = [f"{SOURCE}:{ENDPOINT}"]
    with pytest.raises(ValueError):
        evaluate(sample, NOW)


def test_agent_metadata_compensates_for_service_relabeling(sample):
    t = sample["targets"]["data"]["activeTargets"][0]
    t["discoveredLabels"] = {
        "__meta_kubernetes_service_name": NAME,
        "__address__": t["labels"]["instance"],
    }
    del t["labels"]["service"]
    for item in sample["queries"].values():
        del item["data"]["result"][0]["metric"]["service"]
    assert evaluate(sample, NOW)["coverage"] == "healthy"


def test_cli_fails_closed_without_emitting_native_data(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check", "--stdin"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("raw secret data"))
    assert main() == 2
    result = capsys.readouterr()
    assert json.loads(result.out)["coverage"] == "unknown"
    assert "secret" not in result.out + result.err


def test_only_fixed_reads_and_no_nested_requests(monkeypatch):
    calls = []

    def denied(args, **kwargs):
        calls.append(args)
        raise OSError("private response")

    monkeypatch.setattr("subprocess.run", denied)
    result = evaluate(collect("approved"))
    assert result["coverage"] == "unknown"
    assert not any(result["reads"].values())
    assert len(calls) == 8
    assert all(
        c[:4] == ["kubectl", "--context=approved", "--request-timeout=30s", "get"]
        for c in calls
    )
    assert "private" not in json.dumps(result)


def test_generic_post_relabel_payload_must_be_fresh(sample):
    target = sample["targets"]["data"]["activeTargets"][0]
    target["labels"]["service"] = "ordinary"
    target["labels"]["job"] = "ordinary"
    for vector in sample["queries"].values():
        metric = vector["data"]["result"][0]["metric"]
        metric.update(service="ordinary", job="ordinary")
    assert evaluate(sample, NOW)["targets"] == {"observed": 1}
    sample["queries"]["samples"]["data"]["result"][0]["value"][1] = str(NOW - 301)
    assert evaluate(sample, NOW)["targets"] == {"stale": 1}


def test_pre_relabel_address_and_stored_instance_are_distinct(sample):
    target = sample["targets"]["data"]["activeTargets"][0]
    target["discoveredLabels"] = {"__address__": target["labels"]["instance"]}
    target["labels"]["instance"] = "203.0.113.19:9111"
    for vector in sample["queries"].values():
        vector["data"]["result"][0]["metric"]["instance"] = target["labels"]["instance"]
    assert evaluate(sample, NOW)["inventory"] == {"observed": 1}


def test_truncated_inventory_is_unknown(sample):
    sample["slices"]["metadata"] = {"continue": "private-page-token"}
    assert evaluate(sample, NOW)["coverage"] == "unknown"
