"""Emit a portable Siren installation input, without resolving customer bindings."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .unified_bundle import canonical, digest

LOCK = Path(__file__).resolve().parents[2] / "profiles/providers.lock.json"
PROFILES = ("full-stack", "integration")
CHARTS = {"victoria-metrics-operator", "opentelemetry-operator", "kube-state-metrics", "incidentrelay"}
IMAGES = {"grafana", "grafana-image-renderer", "postgres"}
TELEMETRY = {
    "collection": ["OpenTelemetryCollector"],
    "metrics": ["VMAgent", "VMCluster"],
    "logs": ["VLAgent", "VLSingle"],
    "traces": ["VTCluster"],
    "alerting": ["VMRule", "VMAlert", "VMAlertmanager"],
}
INTERFACES = ("grafana", "metrics", "logs", "traces", "alerting", "incidentrelay", "secretary")


def compile_profile(name: str, pins: dict[str, str]) -> dict:
    if name not in PROFILES:
        raise ValueError("unsupported Siren installation profile")
    if not isinstance(pins, dict) or pins.keys() != CHARTS | IMAGES:
        raise ValueError("unexpected provider inventory")
    for component, ref in pins.items():
        registry = "oci://ghcr.io" if component in CHARTS else "docker.io"
        pattern = rf"{re.escape(registry)}/[a-z0-9./_-]+/{component}@sha256:[0-9a-f]{{64}}"
        if not isinstance(ref, str) or not re.fullmatch(pattern, ref):
            raise ValueError(f"invalid immutable reference for {component}")

    managed = name == "full-stack"
    plan = {
        "schemaVersion": 1,
        "product": "siren",
        "profile": name,
        "providerInputs": dict(pins) if managed else {},
        "requiredCustomerResources": TELEMETRY if managed else {},
        "requiredExternalInterfaces": ["secretary"] if managed else list(INTERFACES),
        "verifyInterfaces": list(INTERFACES),
    }
    return {"plan": plan, "planDigest": digest(canonical(plan))}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=PROFILES)
    args = parser.parse_args()
    result = compile_profile(args.profile, json.loads(LOCK.read_text()))
    sys.stdout.buffer.write(canonical(result))


if __name__ == "__main__":
    main()
