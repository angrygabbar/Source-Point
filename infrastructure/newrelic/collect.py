"""Sample SourcePoint operational metrics on the Mac mini."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic, time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


HOST = "sourcepoint-mac-mini"
SOURCE = "https://sourcepoint.in"
PREFIX = "sourcepoint.ops."
VICTORIA_METRICS_IMPORT = "http://127.0.0.1:8428/api/v1/import/prometheus"
GIB = 1024 ** 3
APPLICATIONS = {
    "core": "SourcePoint Core",
    "finance": "SourcePoint Finance",
    "commerce": "SourcePoint Ecommerce",
    "stock": "Stock AI",
    "wealth": "Wealth Manager",
    "coinback": "CoinBack",
    "institute": "Institute Management",
    "assets": "Asset Management",
}
PROBES = (
    ("core", "Public health", SOURCE + "/health", (200,)),
    ("core", "Internal health", "http://127.0.0.1:5000/health", (200,)),
    ("finance", "Public health", "https://finance.sourcepoint.in/health", (200,)),
    ("finance", "Internal health", "http://127.0.0.1:5081/health", (200,)),
    ("commerce", "Customer storefront", SOURCE + "/commerce/customer/", (200,)),
    ("commerce", "Seller sign-in", SOURCE + "/commerce/seller/", (200, 302)),
    ("commerce", "Operations sign-in", SOURCE + "/commerce/ops/", (200, 302)),
    ("commerce", "Identity discovery", SOURCE + "/commerce-auth/realms/sourcepoint/.well-known/openid-configuration", (200,)),
    ("stock", "Public gateway", SOURCE + "/stock-ai/", (200, 302)),
    ("wealth", "Public gateway", SOURCE + "/wealth-manager/", (200, 302)),
    ("coinback", "Public gateway", SOURCE + "/coinback/", (200, 302)),
    ("institute", "Public gateway", SOURCE + "/institute/", (200, 302)),
    ("assets", "Public gateway", SOURCE + "/asset-management", (302,)),
    ("assets", "API readiness", "http://127.0.0.1:5010/ready", (200,)),
)
INTERNAL_PROBES = (
    ("commerce", "API readiness", "http://commerce-api-gateway:8081/actuator/health/readiness"),
    ("stock", "API health", "http://stockai:5001/health"),
    ("wealth", "API health", "http://wealth-manager-api:8080/api/actuator/health"),
    ("wealth", "Frontend health", "http://wealth-manager-frontend:8080/health"),
    ("coinback", "API readiness", "http://coinback-api:8000/ready"),
    ("institute", "API health", "http://institute-backend:8000/health"),
    ("institute", "Frontend login", "http://institute-frontend:3000/institute/login"),
)
PRIVATE_PROBE_SCRIPT = """
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, build_opener

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None

def check(url):
    start = monotonic()
    try:
        with build_opener(NoRedirect()).open(url, timeout=4) as response:
            return response.status, round((monotonic() - start) * 1000, 1)
    except HTTPError as error:
        error.close()
        return error.code, round((monotonic() - start) * 1000, 1)
    except (URLError, TimeoutError):
        return 0, None

with ThreadPoolExecutor(max_workers=8) as pool:
    print(json.dumps(list(pool.map(check, json.loads(sys.argv[1])))))
"""
PROJECTS = {
    "sourcepoint-finance": "finance", "sourcepoint-commerce": "commerce",
    "sourcepoint-institute": "institute", "sourcepoint-asset-management": "assets",
}
EXPECTED = {
    "sourcepoint_app": ("core", "web"), "sourcepoint_db_dev": ("core", "postgres"),
    "sourcepoint_redis": ("core", "redis"), "sourcepoint_scheduler": ("core", "scheduler"),
    "sourcepoint_stockai": ("stock", "application"), "sourcepoint_stockai_db": ("stock", "postgres"),
    "sourcepoint_wealth_manager_api": ("wealth", "api"), "sourcepoint_wealth_manager_frontend": ("wealth", "frontend"),
    "sourcepoint_coinback_api": ("coinback", "api"), "sourcepoint_coinback_frontend": ("coinback", "frontend"),
    "sourcepoint_coinback_scanner": ("coinback", "scanner"),
    "sourcepoint-finance-finance-1": ("finance", "finance"),
    "sourcepoint-finance-finance-db-1": ("finance", "finance-db"),
    "sourcepoint-commerce-commerce-api-gateway-1": ("commerce", "api-gateway"),
    "sourcepoint-commerce-commerce-kafka-1": ("commerce", "kafka"),
    "sourcepoint-commerce-commerce-clamav-1": ("commerce", "clamav"),
    "sourcepoint-commerce-commerce-postgres-1": ("commerce", "postgres"),
    "sourcepoint-commerce-commerce-keycloak-runtime-1": ("commerce", "keycloak-runtime"),
    "sourcepoint-institute-backend-1": ("institute", "backend"),
    "sourcepoint-institute-worker-1": ("institute", "worker"),
    "sourcepoint-institute-frontend-1": ("institute", "frontend"),
    "sourcepoint-institute-postgres-1": ("institute", "postgres"),
    "sourcepoint-institute-redis-1": ("institute", "redis"),
    "sourcepoint-institute-minio-1": ("institute", "minio"),
    "sourcepoint-institute-backup-1": ("institute", "backup"),
    "sourcepoint-asset-management-asset-api-1": ("assets", "asset-api"),
    "sourcepoint-asset-management-asset-worker-1": ("assets", "asset-worker"),
    "sourcepoint-asset-management-asset-db-1": ("assets", "asset-db"),
}
IGNORED_SERVICES = {"commerce-keycloak", "asset-migrate", "institute-migrate", "migrate"}
INSPECT = "{{json .Name}}|{{json .Config.Labels}}|{{json .State.Status}}|{{if .State.Health}}{{json .State.Health.Status}}{{else}}\"\"{{end}}|{{.RestartCount}}|{{.State.OOMKilled}}"
SAFE_LABEL = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,100}$", re.I)
SIZE = {"B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": GIB, "TiB": 1 << 40}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def command(*args):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=12).stdout.strip()


def gauge(metrics, name, value, **labels):
    metrics.append({"name": PREFIX + name, "type": "gauge", "value": value,
                    "attributes": {"sourcepointHost": HOST, **labels}})


def probes(entry):
    app, label, url, allowed = entry
    started = monotonic()
    headers = {"User-Agent": "SourcePointHealth/1.0"}
    if url.startswith("http://127.0.0.1:5000/"):
        headers["X-Forwarded-Proto"] = "https"
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=5) as response:
            code = response.status
    except HTTPError as error:
        code = error.code
        error.close()
    except (URLError, TimeoutError):
        code = 0
    duration_ms = round((monotonic() - started) * 1000, 1) if code else None
    return probe_metrics(app, label, code, duration_ms, allowed)


def probe_metrics(app, label, code, duration_ms, allowed):
    metrics = []
    labels = {"application": APPLICATIONS[app], "probe": label}
    gauge(metrics, "probe.http_status", code, **labels)
    gauge(metrics, "probe.available", int(code in allowed), **labels)
    if duration_ms is not None:
        gauge(metrics, "probe.duration_ms", duration_ms, **labels)
    return metrics


def internal_probes():
    try:
        results = json.loads(command("docker", "exec", "sourcepoint_app", "python", "-c", PRIVATE_PROBE_SCRIPT,
                                     json.dumps([url for _, _, url in INTERNAL_PROBES])))
    except (OSError, ValueError, subprocess.SubprocessError):
        results = [(0, None)] * len(INTERNAL_PROBES)
    metrics = []
    for (app, label, _), (code, duration_ms) in zip(INTERNAL_PROBES, results):
        metrics.extend(probe_metrics(app, label, code, duration_ms, (200,)))
    return metrics


def targets():
    ids = command("docker", "ps", "-aq").splitlines()
    if not ids:
        return {}
    result = {}
    for line in command("docker", "inspect", "--format", INSPECT, *ids).splitlines():
        name, labels, state, health, restarts, oom = (json.loads(part) for part in line.split("|"))
        name = name.lstrip("/")
        if not SAFE_LABEL.fullmatch(name):
            continue
        labels = labels or {}
        service = labels.get("com.docker.compose.service", "")
        app = PROJECTS.get(labels.get("com.docker.compose.project"))
        if name in EXPECTED:
            app, service = EXPECTED[name]
        elif name.startswith("source-point-worker-") and labels.get("com.docker.compose.service") == "worker":
            app, service = "core", "worker"
        elif app:
            if service in IGNORED_SERVICES or not SAFE_LABEL.fullmatch(service):
                continue
            if app == "commerce":
                service = service.removeprefix("commerce-")
        else:
            continue
        result[name] = (app, service, state, health, restarts, oom)
    return result


def container_stats(names):
    data = {}
    if not names:
        return data
    for line in command("docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", *names).splitlines():
        name, cpu, memory = line.split("|")
        match = re.fullmatch(r"([0-9.]+)([A-Za-z]+)", memory.split("/")[0].strip())
        if match and match[2] in SIZE and cpu.endswith("%"):
            data[name] = (float(cpu[:-1]), float(match[1]) * SIZE[match[2]] / (1 << 20))
    return data


def container_metrics(metrics, containers, stats):
    for name, (app, component) in EXPECTED.items():
        containers.setdefault(name, (app, component, "missing", "", 0, False))
    for name, (app, component, running, health, restarts, oom) in containers.items():
        labels = {"application": APPLICATIONS[app], "container": name, "component": component}
        healthy = -1 if running == "running" and not health else int(running == "running" and health == "healthy")
        gauge(metrics, "container.running", int(running == "running"), **labels)
        gauge(metrics, "container.health", healthy, **labels)
        gauge(metrics, "container.restarts", restarts, **labels)
        gauge(metrics, "container.oom", int(oom), **labels)
        if name in stats:
            cpu, memory = stats[name]
            gauge(metrics, "container.cpu_pct", round(cpu, 2), **labels)
            gauge(metrics, "container.memory_mib", round(memory, 1), **labels)
    workers = sum(info[1:3] == ("worker", "running") for info in containers.values())
    gauge(metrics, "core.running_workers", workers)


def memory_metrics(metrics, containers, state_path):
    for name in ("sourcepoint_app", "sourcepoint-finance-finance-db-1", "sourcepoint_redis"):
        if name not in containers or containers[name][2] != "running":
            continue
        try:
            text = command("docker", "exec", name, "sh", "-c",
                           "cat /proc/meminfo /proc/vmstat; getconf PAGESIZE 2>/dev/null || true")
            values = dict((key, int(value)) for key, value in re.findall(
                r"^(MemTotal|MemAvailable|SwapTotal|SwapFree|pswpout):?\s+(\d+)", text, re.M))
            total, available = values["MemTotal"], values["MemAvailable"]
            page = re.search(r"^(\d+)$", text, re.M)
            gauge(metrics, "vm.memory_used_pct", round(100 * (1 - available / total), 2))
            gauge(metrics, "vm.ram_available_gib", round(available / 1024 ** 2, 3))
            gauge(metrics, "vm.swap_free_gib", round(values["SwapFree"] / 1024 ** 2, 3))
            gauge(metrics, "vm.swap_used_gib", round((values["SwapTotal"] - values["SwapFree"]) / 1024 ** 2, 3))
            if page and "pswpout" in values:
                now = time()
                written = values["pswpout"] * int(page[1])
                try:
                    previous = json.loads(state_path.read_text())
                    elapsed = now - previous["timestamp"]
                    if 30 <= elapsed <= 600 and written >= previous["bytes"]:
                        gauge(metrics, "vm.swap_out_mib_per_second",
                              round((written - previous["bytes"]) / elapsed / (1 << 20), 3))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                temp = state_path.with_suffix(".tmp")
                temp.write_text(json.dumps({"bytes": written, "timestamp": now}))
                temp.replace(state_path)
            gauge(metrics, "vm.sample_available", 1)
            return
        except (OSError, subprocess.SubprocessError, KeyError, ZeroDivisionError):
            continue
    gauge(metrics, "vm.sample_available", 0)


def collect(state_dir):
    metrics = []
    gauge(metrics, "collector.up", 1)
    disk = os.statvfs("/System/Volumes/Data")
    gauge(metrics, "host.disk_free_gib", round(disk.f_bavail * disk.f_frsize / GIB, 2))
    gauge(metrics, "host.load_1m", round(os.getloadavg()[0], 2))
    try:
        pressure = re.search(r"memory free percentage:\s*(\d+)%", command("memory_pressure", "-Q"))
        if pressure:
            gauge(metrics, "host.macos_memory_free_pct", int(pressure[1]))
    except (OSError, subprocess.SubprocessError):
        pass

    with ThreadPoolExecutor(max_workers=6) as pool:
        private_checks = pool.submit(internal_probes)
        checks = pool.map(probes, PROBES)
        try:
            containers = targets()
        except (OSError, subprocess.SubprocessError):
            containers = {}
            gauge(metrics, "docker.snapshot_available", 0)
        else:
            gauge(metrics, "docker.snapshot_available", 1)
            try:
                stats = container_stats([name for name, values in containers.items() if values[2] == "running"])
                gauge(metrics, "docker.resources_available", 1)
            except (OSError, subprocess.SubprocessError):
                stats = {}
                gauge(metrics, "docker.resources_available", 0)
            memory_metrics(metrics, containers, state_dir / "swap.json")
            container_metrics(metrics, containers, stats)
        for batch in checks:
            metrics.extend(batch)
        metrics.extend(private_checks.result())
    return metrics


def publish(metrics, license_file):
    key = license_file.read_text().strip()
    if not key or any(char.isspace() for char in key):
        raise SystemExit("The New Relic ingest key is missing or invalid.")
    if key.lower().startswith("eu"):
        origin = "https://metric-api.eu.newrelic.com"
    elif key.lower().startswith("jp"):
        origin = "https://metric-api.jp.nr-data.net"
    else:
        origin = "https://metric-api.newrelic.com"
    payload = [{"common": {"timestamp": int(time() * 1000)}, "metrics": metrics}]
    request = Request(origin + "/metric/v1", data=gzip.compress(json.dumps(payload).encode()), headers={
        "Api-Key": key, "Content-Type": "application/json", "Content-Encoding": "gzip",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:
            if response.status != 202:
                raise SystemExit(f"New Relic returned unexpected HTTP {response.status}.")
    except HTTPError as error:
        raise SystemExit(f"New Relic rejected the batch with HTTP {error.code}.") from None
    except (URLError, TimeoutError):
        raise SystemExit("Could not reach the New Relic Metric API.") from None


def publish_prometheus(metrics):
    timestamp = int(time() * 1000)
    lines = []
    for metric in metrics:
        if not math.isfinite(metric["value"]):
            continue
        name = metric["name"].replace(".", "_")
        labels = ",".join(
            f"{key}={json.dumps(value, ensure_ascii=False)}"
            for key, value in sorted(metric["attributes"].items())
        )
        lines.append(f'{name}{{{labels}}} {metric["value"]} {timestamp}')
    body = ("\n".join(lines) + "\n").encode()
    request = Request(VICTORIA_METRICS_IMPORT, data=body, headers={
        "Content-Type": "text/plain; version=0.0.4; charset=utf-8",
    })
    with build_opener(NoRedirect()).open(request, timeout=4) as response:
        if response.status != 204:
            raise OSError(f"VictoriaMetrics returned HTTP {response.status}.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--license-file", type=Path)
    parser.add_argument("--victoria-metrics", action="store_true")
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args()
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    metrics = collect(args.state_dir)
    if args.validate:
        for name in ("docker.snapshot_available", "docker.resources_available", "vm.sample_available"):
            if not any(m["name"] == PREFIX + name and m["value"] == 1 for m in metrics):
                raise SystemExit(f"Required telemetry missing: {name}")
    if args.victoria_metrics:
        try:
            publish_prometheus(metrics)
        except OSError as error:
            print(f"VictoriaMetrics import failed: {error}", file=sys.stderr)
            if args.validate:
                raise SystemExit(1) from None
    if args.license_file:
        publish(metrics, args.license_file)
    if args.validate:
        print(f"Checked {len(metrics)} metrics for {len(APPLICATIONS)} applications and the server.")
        statuses = [(m["attributes"]["application"], m["attributes"]["probe"], m["value"])
                    for m in metrics if m["name"] == PREFIX + "probe.http_status"]
        for app, probe, status in statuses:
            print(f"{app} | {probe} | HTTP {status}")
        if args.license_file:
            print("New Relic accepted the metrics with HTTP 202.")
        if args.victoria_metrics:
            print("VictoriaMetrics accepted the metrics with HTTP 204.")


if __name__ == "__main__":
    main()
