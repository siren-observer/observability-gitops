"""Run inside an authorized private customer context, or consume an in-memory snapshot."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode

from . import QUERIES, evaluate

PROXY = "/api/v1/namespaces/observability-system/services/"
READS = {
    "services": ["services", "--all-namespaces", "-o", "json"],
    "slices": ["endpointslices.discovery.k8s.io", "--all-namespaces", "-o", "json"],
    "scrapes": [
        "vmservicescrapes,vmpodscrapes,vmstaticscrapes,vmnodescrapes",
        "-n",
        "observability-system",
        "-l",
        "observability.re8ch.com/managed=true",
        "-o",
        "json",
    ],
    "targets": [
        "--raw",
        PROXY + "http:vmagent-re8ch:8429/proxy/api/v1/targets?state=active",
    ],
}
QUERY = (
    PROXY + "http:vmselect-re8ch-metrics:8481/proxy/select/0/prometheus/api/v1/query?"
)


def fetch(context, argv):
    try:
        raw = subprocess.run(
            ["kubectl", f"--context={context}", "--request-timeout=30s", "get", *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=45,
        )
        return json.loads(raw.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        # A rejected read or a server error may contain private target information.
        return {}


def collect(context):
    snapshot = {key: fetch(context, args) for key, args in READS.items()}
    snapshot["queries"] = {
        name: fetch(context, ["--raw", QUERY + urlencode({"query": expr})])
        for name, expr in QUERIES.items()
    }
    return snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument(
        "--context", help="Explicitly authorized kubectl context. No implicit default."
    )
    inputs.add_argument(
        "--stdin",
        action="store_true",
        help="Read a native JSON snapshot from standard input.",
    )
    parser.add_argument(
        "--policy", type=Path, help="Private customer inventory decisions."
    )
    args = parser.parse_args()
    if not args.stdin and not args.context.strip():
        parser.error("An authorized context is required")
    try:
        snapshot = json.load(sys.stdin) if args.stdin else collect(args.context)
        if args.policy:
            snapshot["policy"] = json.loads(args.policy.read_text())
        report = evaluate(snapshot)
    except (AttributeError, OSError, ValueError, KeyError, TypeError, IndexError):
        report = {"schemaVersion": 1, "coverage": "unknown", "reason": "invalid input"}
    print(json.dumps(report, sort_keys=True))
    return 2 if report["coverage"] == "unknown" else 0


if __name__ == "__main__":
    raise SystemExit(main())
