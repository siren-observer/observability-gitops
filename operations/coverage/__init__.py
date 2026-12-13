"""One bounded comparison of advertised endpoints, scrape contracts, and stored metrics."""

from collections import Counter, defaultdict
from datetime import datetime
from math import isfinite
import re
import time

LABELS = ("job", "instance", "namespace", "service", "endpoint")
SIGNALS = {
    "pg_db": "pg_db_numbackends",
    "pgbouncer": "pgbouncer_up",
    "pgbackrest": "pgbackrest_.*",
    "haproxy": "haproxy_backend_active_servers",
    "patroni": "patroni_postgres_running",
    "advanced_fabric_tracking": "advanced_fabric_tracking_ready",
    "advanced_fabric_dns": "advanced_fabric_dns_ready",
    "re8ch_dns": "re8ch_dns_peer_query_success",
    "re8ch_toolchain": "re8ch_toolchain_http_requests_total",
    "cilium": "cilium_.*",
    "hubble": "hubble_flows_processed_total|hubble_drop_total",
    "envoy": "envoy_.*",
    "alertmanager": "alertmanager_build_info",
    "blackbox": "blackbox_exporter_build_info",
}
GROUP = ",".join(LABELS)
QUERIES = {
    "up": f"max by ({GROUP}) (up)",
    "latest": f"max by ({GROUP}) (timestamp(up))",
    "samples": (
        f"max by ({GROUP}) (timestamp(scrape_samples_post_metric_relabeling) "
        "and (scrape_samples_post_metric_relabeling > 0))"
    ),
    "signals": (
        f'max by ({GROUP},signal) (label_replace(timestamp({{__name__=~"{"|".join(SIGNALS.values())}"}}) '
        f'keep_metric_names, "signal", "$1", "__name__", "({"|".join(SIGNALS)})_.*"))'
    ),
}
MAX_AGE = 300
POOLS = {
    "VMServiceScrape": ("serviceScrape", "endpoints"),
    "VMPodScrape": ("podScrape", "podMetricsEndpoints"),
    "VMNodeScrape": ("nodeScrape", None),
    "VMStaticScrape": ("staticScrape", "targetEndpoints"),
}


def identity(labels):
    return tuple(labels.get(k, "") for k in LABELS)


def signal(service, endpoint):
    if service.startswith("pigsty-"):
        role = endpoint.removeprefix("metrics-")
        return {"pg": "pg_db"}.get(role, role if role in SIGNALS else "other")
    if service in (
        "among-clusters-hub",
        "among-clusters-credential-broker",
    ) or service.startswith("toolchain-among-"):
        return "re8ch_toolchain"
    return {
        "advanced-fabric-node-exporter": "advanced_fabric_tracking",
        "advanced-fabric-dns": "advanced_fabric_dns",
        "control-dns-reachability": "re8ch_dns",
        "hubble": "hubble",
        "hubble-metrics": "hubble",
        "cilium-agent": "cilium",
        "cilium-operator": "cilium",
        "cilium-envoy-gateway": "envoy",
    }.get(service, "other")


def vectors(queries):
    data = {}
    for name in QUERIES:
        answer = queries.get(name, {})
        if (
            answer.get("status") != "success"
            or answer.get("isPartial")
            or answer.get("warnings")
        ):
            continue
        try:
            data[name] = {
                (identity(x["metric"]), x["metric"].get("signal", "")): float(
                    x["value"][1]
                )
                for x in answer["data"]["result"]
            }
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return data


def target_state(target, ident, role, data, now):
    def fresh(timestamp):
        return isfinite(timestamp) and -30 <= now - timestamp <= MAX_AGE

    key = (ident, "")
    if target:
        try:
            stamp = datetime.fromisoformat(target["lastScrape"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return "unknown"
            if not fresh(stamp.timestamp()):
                return "stale"
        except (KeyError, ValueError):
            return "unknown"
        if target.get("health") == "down":
            return "down"
        if target.get("health") != "up":
            return "unknown"
    if not {"latest", "up"} <= data.keys():
        return "unknown"
    if key not in data["latest"] or key not in data["up"]:
        return "missing"
    if not fresh(data["latest"][key]):
        return "stale"
    if data["up"][key] != 1:
        return "down" if data["up"][key] == 0 else "unknown"
    source, label = ("samples", "") if role == "other" else ("signals", role)
    if source not in data:
        return "unknown"
    ts = data[source].get((ident, label))
    if ts is None:
        return "missing"
    return "observed" if fresh(ts) else "stale"


def candidates(services, slices, required):
    """No connections to advertised addresses. They are only private join keys."""
    addresses = defaultdict(set)
    for item in slices:
        meta = item["metadata"]
        service = meta.get("labels", {}).get("kubernetes.io/service-name")
        for port in item.get("ports") or []:
            if not port.get("port"):
                continue
            key = (meta["namespace"], service, port.get("name") or "")
            for endpoint in item.get("endpoints") or []:
                for host in endpoint["addresses"]:
                    addresses[key].add(
                        f"[{host}]:{port['port']}"
                        if ":" in host
                        else f"{host}:{port['port']}"
                    )
    for item in services:
        meta = item["metadata"]
        annotations = meta.get("annotations", {})
        ports = item["spec"].get("ports") or []
        name = meta["name"]
        for port in ports:
            endpoint = port.get("name", "")
            key = (meta["namespace"], name, endpoint)
            explicit = (
                annotations.get("prometheus.io/scrape") == "true"
                or meta.get("labels", {}).get("observability.re8ch.com/scrape")
                == "true"
            )
            advertised = explicit and (
                len(ports) == 1
                or annotations.get("prometheus.io/port") == str(port["port"])
            )
            if (
                f"{key[0]}/{name}:{endpoint}" in required
                or advertised
                or re.search(r"(^|-)(metrics|prometheus|exporter)(-|$)", endpoint)
                or (
                    "exporter" in name
                    and (len(ports) == 1 or name.startswith("pigsty-"))
                )
            ):
                yield key, addresses[key]


def declarations(scrapes):
    for item in scrapes:
        kind, field = POOLS[item["kind"]]
        meta = item["metadata"]
        base = f"{kind}/{meta['namespace']}/{meta['name']}"
        if field is None:
            yield base
        else:
            for i in range(len(item["spec"][field])):
                yield f"{base}/{i}"


def evaluate(snapshot, now=None):
    now = time.time() if now is None else now
    policy = snapshot.get("policy", {})
    if not isinstance(policy, dict) or not set(policy) <= {
        "required",
        "retired",
        "unverified",
    }:
        raise ValueError("invalid policy")
    for name, entries in policy.items():
        pattern = r"[a-z0-9.-]+/[a-z0-9.-]+" + (
            r":[a-z0-9.-]+" if name == "required" else ""
        )
        if not isinstance(entries, list) or any(
            not re.fullmatch(pattern, entry) for entry in entries
        ):
            raise ValueError("invalid entry")
    excluded = set(policy.get("retired", [])) | set(policy.get("unverified", []))
    if set(policy.get("retired", [])) & set(policy.get("unverified", [])) or any(
        port.split(":")[0] in excluded for port in policy.get("required", [])
    ):
        raise ValueError("conflicting policy")
    data = vectors(snapshot.get("queries", {}))
    active = (
        snapshot.get("targets", {}).get("data", {}).get("activeTargets")
        if snapshot.get("targets", {}).get("status") == "success"
        else None
    )
    reads = {name: name in data for name in QUERIES}
    reads.update(
        {
            k: isinstance(snapshot.get(k, {}).get("items"), list)
            and not snapshot[k].get("metadata", {}).get("continue")
            for k in ("services", "slices", "scrapes")
        }
    )
    reads["targets"] = isinstance(active, list)
    targets, contracts, inventory = Counter(), Counter(), Counter()
    providers = defaultdict(Counter)
    by_port = defaultdict(dict)
    pools = set()
    entries = (
        active
        if reads["targets"]
        else [{"labels": dict(zip(LABELS, ident))} for ident, _ in data.get("up", {})]
    )
    for target in entries:
        labels = target["labels"]
        discovered = target.get("discoveredLabels", {})
        namespace = discovered.get("__meta_kubernetes_namespace") or labels.get(
            "namespace", ""
        )
        name = (
            discovered.get("__meta_kubernetes_service_name")
            or labels.get("service")
            or labels["job"].split("/")[-1]
        )
        port = (
            discovered.get("__meta_kubernetes_endpoint_port_name")
            or discovered.get("__meta_kubernetes_endpointslice_port_name")
            or labels.get("endpoint", "")
        )
        host = discovered.get("__address__") or labels.get("instance")
        role = signal(name, port)
        if role == "other":
            role = signal(labels.get("job", "").split("/")[-1], port)
        state = target_state(
            target if reads["targets"] else None, identity(labels), role, data, now
        )
        if f"{namespace}/{name}" in excluded:
            state = "unexpectedActive"
        targets[state] += 1
        if role != "other":
            providers[role][state] += 1
        pools.add(target.get("scrapePool"))
        group = by_port[(namespace, name, port)]
        if group.get(host) != state and host in group:
            group[host] = "unknown"
        else:
            group[host] = state

    if reads["scrapes"]:
        for pool in declarations(snapshot["scrapes"]["items"]):
            state = (
                "active"
                if pool in pools
                else "missing"
                if reads["targets"]
                else "unknown"
            )
            contracts[state] += 1
            role = signal(pool.split("/")[2], "")
            if role != "other" and state != "active":
                providers[role][state] += 1

    required = set(policy.get("required", []))
    if reads["services"] and reads["slices"]:
        for key, hosts in candidates(
            snapshot["services"]["items"], snapshot["slices"]["items"], required
        ):
            ns, name, port = key
            ref = f"{ns}/{name}"
            required.discard(f"{ref}:{port}")
            for host in hosts or [None]:
                if ref in policy.get("retired", []):
                    inventory["retired"] += 1
                elif ref in policy.get("unverified", []):
                    inventory["unverified"] += 1
                elif not host:
                    inventory["noEndpoints"] += 1
                else:
                    state = by_port[key].get(host)
                    if not state:
                        state = "missing" if reads["targets"] else "unknown"
                        role = signal(name, port)
                        if role != "other":
                            providers[role][state] += 1
                    inventory[state] += 1
        if required:
            inventory["requiredAbsent"] = len(required)
    degraded = (
        not targets
        or not contracts
        or not inventory
        or any(
            state not in {"active", "observed", "retired", "unverified"}
            for group in (targets, contracts, inventory)
            for state in group
        )
    )
    return {
        "schemaVersion": 1,
        "coverage": "unknown"
        if not all(reads.values())
        else "degraded"
        if degraded
        else "healthy",
        "reads": reads,
        "targets": targets,
        "contracts": contracts,
        "inventory": inventory,
        "providers": dict(providers),
    }
