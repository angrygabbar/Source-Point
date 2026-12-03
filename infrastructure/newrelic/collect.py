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
from tempfile import NamedTemporaryFile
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
INSPECT = "{{json .Name}}|{{json .Config.Labels}}|{{json .State.Status}}|{{if .State.Health}}{{json .State.Health.Status}}{{else}}\"\"{{end}}|{{.RestartCount}}|{{.State.OOMKilled}}|{{json .Config.Image}}"
SAFE_LABEL = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,100}$", re.I)
SAFE_IMAGE = re.compile(r"^[a-z0-9][a-z0-9./:@_-]{0,239}$", re.I)
SIZE = {"B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": GIB, "TiB": 1 << 40}
IO_SIZE = {**SIZE, "kB": 1000, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}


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
        name, labels, state, health, restarts, oom, image = (json.loads(part) for part in line.split("|"))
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
        result[name] = (app, service, state, health, restarts, oom, image)
    return result


def container_stats(names):
    data = {}
    if not names:
        return data
    fmt = "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.PIDs}}|{{.NetIO}}|{{.BlockIO}}"
    for line in command("docker", "stats", "--no-stream", "--format", fmt, *names).splitlines():
        name, cpu, memory, pids, network, block = line.split("|")
        stats = {}
        if cpu.endswith("%"):
            stats["cpu_pct"] = round(float(cpu[:-1]), 2)
        if pids.isdecimal():
            stats["pids"] = int(pids)
        pairs = (
            (memory, ("memory_mib", "memory_limit_mib"), 1 << 20),
            (network, ("network_rx_bytes_total", "network_tx_bytes_total"), 1),
            (block, ("block_read_bytes_total", "block_write_bytes_total"), 1),
        )
        for raw, keys, divisor in pairs:
            for key, quantity in zip(keys, raw.split("/")):
                match = re.fullmatch(r"([0-9.]+)([A-Za-z]+)", quantity.strip())
                if match and match[2] in IO_SIZE:
                    stats[key] = round(float(match[1]) * IO_SIZE[match[2]] / divisor, 1)
        data[name] = stats
    return data


def container_metrics(metrics, containers, stats):
    for name, (app, component) in EXPECTED.items():
        containers.setdefault(name, (app, component, "missing", "", 0, False, ""))
    for name, (app, component, running, health, restarts, oom, image) in containers.items():
        labels = {"application": APPLICATIONS[app], "container": name, "component": component}
        healthy = -1 if running == "running" and not health else int(running == "running" and health == "healthy")
        gauge(metrics, "container.running", int(running == "running"), **labels)
        gauge(metrics, "container.health", healthy, **labels)
        gauge(metrics, "container.restarts", restarts, **labels)
        gauge(metrics, "container.oom", int(oom), **labels)
        if image and SAFE_IMAGE.fullmatch(image):
            gauge(metrics, "container.image_info", 1, image=image, **labels)
        for key, value in stats.get(name, {}).items():
            gauge(metrics, f"container.{key}", value, **labels)
    workers = sum(info[1:3] == ("worker", "running") for info in containers.values())
    gauge(metrics, "core.running_workers", workers)


def memory_metrics(metrics, containers, state_path):
    for name in ("sourcepoint_app", "sourcepoint-finance-finance-db-1", "sourcepoint_redis"):
        if name not in containers or containers[name][2] != "running":
            continue
        try:
            text = command("docker", "exec", name, "sh", "-c",
                           "cat /proc/meminfo /proc/vmstat; getconf PAGESIZE 2>/dev/null || true; "
                           "awk '{print \"Uptime: \" $1}' /proc/uptime; "
                           "awk '{print \"Load1: \" $1}' /proc/loadavg")
            values = dict((key, int(value)) for key, value in re.findall(
                r"^(MemTotal|MemAvailable|SwapTotal|SwapFree|pswpout):?\s+(\d+)", text, re.M))
            total, available = values["MemTotal"], values["MemAvailable"]
            page = re.search(r"^(\d+)$", text, re.M)
            gauge(metrics, "vm.memory_used_pct", round(100 * (1 - available / total), 2))
            gauge(metrics, "vm.ram_available_gib", round(available / 1024 ** 2, 3))
            gauge(metrics, "vm.ram_total_gib", round(total / 1024 ** 2, 3))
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
            for label, key in (("Uptime", "uptime_seconds"), ("Load1", "load_1m")):
                match = re.search(rf"^{label}:\s+([0-9.]+)", text, re.M)
                if match:
                    gauge(metrics, f"vm.{key}", float(match[1]))
            gauge(metrics, "vm.sample_available", 1)
            return
        except (OSError, subprocess.SubprocessError, KeyError, ZeroDivisionError):
            continue
    gauge(metrics, "vm.sample_available", 0)


def host_command(*args):
    try:
        return command(*args)
    except (OSError, subprocess.SubprocessError):
        return ""


def host_rates(metrics, state_path, counters):
    timestamp = time()
    if not counters:
        return
    try:
        old = json.loads(state_path.read_text())
        elapsed = timestamp - old["timestamp"]
        if elapsed < 30:
            return
        if elapsed <= 600:
            for key, value in counters.items():
                if key in old["counters"] and value >= old["counters"][key]:
                    gauge(metrics, f"host.{key}_per_second", round((value - old["counters"][key]) / elapsed, 3))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    with NamedTemporaryFile(mode="w", dir=state_path.parent, delete=False) as handle:
        json.dump({"timestamp": timestamp, "counters": counters}, handle)
        temporary = Path(handle.name)
    temporary.replace(state_path)


def host_metrics(state_dir):
    metrics = []
    disk = os.statvfs("/System/Volumes/Data")
    gauge(metrics, "host.disk_free_gib", round(disk.f_bavail * disk.f_frsize / GIB, 2))
    gauge(metrics, "host.disk_total_gib", round(disk.f_blocks * disk.f_frsize / GIB, 2))
    gauge(metrics, "host.disk_used_pct", round(100 * (disk.f_blocks - disk.f_bfree) / disk.f_blocks, 2))
    for interval, value in zip((1, 5, 15), os.getloadavg()):
        gauge(metrics, f"host.load_{interval}m", round(value, 2))
    pressure = re.search(r"memory free percentage:\s*(\d+)%", host_command("memory_pressure", "-Q"))
    if pressure:
        gauge(metrics, "host.macos_memory_free_pct", int(pressure[1]))

    top = host_command("top", "-l", "2", "-s", "1", "-n", "0")
    cpu = re.findall(r"CPU usage: ([0-9.]+)% user, ([0-9.]+)% sys, ([0-9.]+)% idle", top)
    if cpu:
        for mode, value in zip(("user", "system", "idle"), cpu[-1]):
            gauge(metrics, f"host.cpu_{mode}_pct", float(value))
    processes = re.findall(r"Processes: (\d+) total, (\d+) running", top)
    if processes:
        gauge(metrics, "host.processes", int(processes[-1][0]))
        gauge(metrics, "host.processes_running", int(processes[-1][1]))

    boot = re.search(r"\bsec\s*=\s*(\d+)", host_command("sysctl", "-n", "kern.boottime"))
    if boot:
        gauge(metrics, "host.uptime_seconds", int(time()) - int(boot[1]))
    ram = host_command("sysctl", "-n", "hw.memsize")
    if ram.isdecimal():
        gauge(metrics, "host.ram_total_gib", round(int(ram) / GIB, 3))
    swap = host_command("sysctl", "-n", "vm.swapusage")
    for key, value, unit in re.findall(r"(total|used|free)\s*=\s*([0-9.]+)([KMG])", swap):
        gauge(metrics, f"host.swap_{key}_gib", round(float(value) * SIZE[f"{unit}iB"] / GIB, 3))

    vm_state = host_command("vm_stat")
    page_size = re.search(r"page size of (\d+) bytes", vm_state)
    page_counts = dict(re.findall(r'^"?([^"\n:]+)"?:\s+(\d+)\.', vm_state, re.M))
    counters = {}
    if page_size:
        mib_per_page = int(page_size[1]) / (1 << 20)
        for label, key in (("Pages active", "active"), ("Pages wired down", "wired"),
                           ("Pages occupied by compressor", "compressed"), ("File-backed pages", "file_backed")):
            if label in page_counts:
                gauge(metrics, f"host.ram_{key}_gib", round(int(page_counts[label]) * mib_per_page / 1024, 3))
        for label, key in (("Swapins", "swap_in_mib"), ("Swapouts", "swap_out_mib")):
            if label in page_counts:
                counters[key] = int(page_counts[label]) * mib_per_page
    iostat = re.search(r"^\s*[0-9.]+\s+(\d+)\s+([0-9.]+)\s*$",
                       host_command("iostat", "-Id", "-c", "1", "disk0"), re.M)
    if iostat:
        counters["ssd_transfers"] = int(iostat[1])
        counters["ssd_io_mib"] = float(iostat[2])
    thermal = host_command("pmset", "-g", "therm")
    if "No thermal warning level has been recorded" in thermal:
        gauge(metrics, "host.thermal_warning_reported", 0)
    elif "Thermal" in thermal:
        gauge(metrics, "host.thermal_warning_reported", 1)
    host_rates(metrics, state_dir / "mac-counters.json", counters)
    return metrics


def collect(state_dir):
    metrics = []
    gauge(metrics, "collector.up", 1)

    with ThreadPoolExecutor(max_workers=6) as pool:
        private_checks = pool.submit(internal_probes)
        physical_host = pool.submit(host_metrics, state_dir)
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
        metrics.extend(physical_host.result())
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
        publish([metric for metric in metrics if metric["name"] != PREFIX + "container.image_info"], args.license_file)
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
