"""Read the existing VictoriaMetrics feed without holding Docker access."""

from concurrent.futures import ThreadPoolExecutor
import json
from math import isfinite
from pathlib import Path
import subprocess
from threading import Lock
from time import time
from urllib.parse import urlencode
from urllib.request import urlopen

from catalog import APPLICATIONS, GRAFANA, NEW_RELIC, OWNER, PLATFORM
from runner import launch_pid, marker


PREFIX = "sourcepoint_ops_"
HOST = "sourcepoint-mac-mini"
METRICS = (
    "collector_up", "host_cpu_idle_pct", "host_macos_memory_free_pct", "host_disk_free_gib",
    "host_ssd_io_mib_per_second", "host_uptime_seconds", "host_thermal_warning_reported",
    "host_cpu_user_pct", "host_cpu_system_pct", "host_disk_total_gib", "host_disk_used_pct",
    "host_ram_total_gib", "host_ram_active_gib", "host_ram_wired_gib", "host_ram_compressed_gib",
    "host_swap_used_gib", "host_swap_free_gib", "host_load_1m", "host_load_5m", "host_load_15m",
    "host_processes", "host_processes_running",
    "vm_memory_used_pct", "vm_ram_available_gib", "vm_swap_free_gib", "vm_swap_out_mib_per_second",
    "vm_ram_total_gib", "vm_swap_used_gib", "vm_load_1m", "vm_uptime_seconds", "vm_sample_available",
    "docker_snapshot_available", "docker_resources_available", "probe_available", "probe_duration_ms", "probe_http_status",
    "container_running", "container_health", "container_cpu_pct", "container_memory_mib",
    "container_restarts", "container_oom", "container_pids", "container_memory_limit_mib",
    "container_network_rx_bytes_total", "container_network_tx_bytes_total",
    "container_block_read_bytes_total", "container_block_write_bytes_total",
)
RANGES = {"1h": (3600, 120), "6h": (21600, 300), "24h": (86400, 900)}
TREND_SIGNALS = {"vm_memory_used_pct": "docker", "host_cpu_idle_pct": "mac"}


class Telemetry:
    def __init__(self, root):
        self.root = root
        self.payload = {}
        self.next_refresh = 0
        self.lock = Lock()
        self.history_cache = {}
        self.history_lock = Lock()

    @staticmethod
    def query(query, window=None):
        params = {"query": query}
        endpoint = "query"
        if window is not None:
            params.update(window)
            endpoint = "query_range"
        url = f"http://127.0.0.1:8428/api/v1/{endpoint}?" + urlencode(params)
        with urlopen(url, timeout=3) as response:
            result = json.load(response)
        return result["data"]["result"]

    def trends(self, period):
        lookback, step = RANGES[period]
        now = int(time())
        end = now // step * step
        start = end - lookback
        with self.history_lock:
            previous = self.history_cache.get(period)
            if previous and previous["end"] == end:
                return previous
            names = "|".join(TREND_SIGNALS)
            query = f'last_over_time({{__name__=~"{PREFIX}({names})",sourcepointHost="{HOST}"}}[4m])'
            try:
                result = self.query(query, {"start": start, "end": end, "step": step})
            except (OSError, ValueError, KeyError):
                return {"start": start, "end": end, "step": step, "series": {}, "available": False}
            series = {}
            for row in result:
                name = row["metric"]["__name__"].removeprefix(PREFIX)
                points = [(timestamp, float(value)) for timestamp, value in row["values"] if isfinite(float(value))]
                series[TREND_SIGNALS[name]] = [[ts, 100 - pct if name == "host_cpu_idle_pct" else pct] for ts, pct in points]
            snapshot = {"start": start, "end": end, "step": step, "series": series, "available": True}
            self.history_cache[period] = snapshot
            return snapshot

    def sample(self):
        with self.lock:
            now = time()
            if now < self.next_refresh:
                return self.payload
            self.next_refresh = now + 12
            match = '|'.join(METRICS)
            try:
                results = self.query(f'last_over_time({{__name__=~"{PREFIX}({match})",sourcepointHost="{HOST}"}}[5m])')
                freshness = self.query(f'tlast_over_time({PREFIX}collector_up{{sourcepointHost="{HOST}"}}[5m])')
                images = self.query(f'tlast_over_time({PREFIX}container_image_info{{sourcepointHost="{HOST}"}}[5m])')
            except (OSError, ValueError, KeyError):
                self.payload = {}
                return self.payload
            image_names = {}
            for row in sorted(images, key=lambda item: float(item["value"][1])):
                label = row["metric"]
                image_names[label["container"]] = label["image"]
            self.payload = {"sampled_at": int(float(freshness[0]["value"][1])) if freshness else None,
                            "rows": results, "images": image_names}
            return self.payload

    def snapshot(self, operations, deploys, allowed):
        sample = self.sample()
        sampled_at = sample.get("sampled_at")
        overall = {}
        scoped = {app.name: {} for app in APPLICATIONS.values()}
        for row in sample.get("rows", []):
            label = row["metric"]
            name = label["__name__"].removeprefix(PREFIX)
            value = float(row["value"][1])
            if not isfinite(value):
                continue
            if label.get("application") in scoped:
                scoped[label["application"]].setdefault(name, []).append((label, value))
            elif "application" not in label:
                overall[name] = value
        try:
            processes = set(subprocess.check_output(["/bin/ps", "-axo", "comm="], text=True, timeout=2).splitlines())
            processes = {process.strip() for process in processes}
        except (OSError, subprocess.SubprocessError):
            processes = None

        applications = []
        for key, app in APPLICATIONS.items():
            series = scoped[app.name]
            probes = {
                labels["probe"]: {"name": labels["probe"], "passed": value == 1}
                for labels, value in series.get("probe_available", [])
            }
            for labels, value in series.get("probe_duration_ms", []):
                if labels["probe"] in probes:
                    probes[labels["probe"]]["latency"] = value
            for labels, value in series.get("probe_http_status", []):
                if labels["probe"] in probes:
                    probes[labels["probe"]]["http_status"] = int(value)
            containers = {}
            for signal in ("running", "health", "cpu_pct", "memory_mib", "restarts", "oom", "pids", "memory_limit_mib",
                           "network_rx_bytes_total", "network_tx_bytes_total", "block_read_bytes_total", "block_write_bytes_total"):
                for labels, value in series.get("container_" + signal, []):
                    row = containers.setdefault(labels["container"], {
                        "name": labels["container"], "component": labels["component"],
                    })
                    row[signal] = value
            for row in containers.values():
                row["image_info"] = sample.get("images", {}).get(row["name"])
            plan = marker(self.root, key)
            try:
                maintenance = json.loads(plan.read_text())["state"]
            except (OSError, ValueError, KeyError):
                maintenance = "stopping" if plan.exists() else None
            latest = operations.get(key)
            active = latest if latest and not latest["finished_at"] else None
            status = "No data"
            if active:
                status = active["status"].replace("_", " ").capitalize()
            elif maintenance:
                status = "Maintenance" if maintenance == "stopped" else "Needs attention"
            elif latest and latest["status"] == "failed" and (not sampled_at or latest["finished_at"] > sampled_at):
                status = "Needs attention"
            elif (sampled_at and latest and latest["finished_at"] > sampled_at
                  and latest["status"] == "verified" and latest["action"] != "verify"):
                status = "Verifying"
            elif sampled_at and probes:
                status = "Healthy" if all(probe["passed"] for probe in probes.values()) else "Degraded"
            local_runner = (Path.home() / "Developer/Source-Point/actions-runner" if key == "core"
                            else Path.home() / "actions-runner" / app.repo)
            label = "Unknown"
            if processes is not None:
                label = ("Busy" if str(local_runner / "bin/Runner.Worker") in processes
                         else "Online" if str(local_runner / "bin/Runner.Listener") in processes else "Offline")
            applications.append({
                "id": key, "name": app.name, "status": status, "runner": label, "runner_label": app.runner,
                "repo": f"https://github.com/{app.slug}", "impact": app.impact, "deploy": deploys.get(key),
                "probes": sorted(probes.values(), key=lambda probe: probe["name"]),
                "containers": sorted(containers.values(), key=lambda row: row["name"]),
                "maintenance": maintenance, "can_operate": key in allowed, "operation": active, "last_operation": latest,
            })
        return {"applications": applications, "host": overall, "sampled_at": sampled_at,
                "links": {"grafana": GRAFANA, "new_relic": NEW_RELIC}}


def native_status(target):
    try:
        if target == "docker":
            report = subprocess.check_output(["/usr/local/bin/orbctl", "status"], text=True, timeout=2)
            return "Running" if report.strip() == "Running" else "Idle"
        return "Running" if launch_pid(PLATFORM[target][1]) is not None else "Idle"
    except (OSError, subprocess.SubprocessError):
        return "Unavailable"


def deployments(github):
    def one(item):
        key, app = item
        try:
            result = github.latest_deploy(app)
        except Exception:
            return key, None
        if result is None:
            return key, None
        return key, {"number": result["run_number"], "sha": result["head_sha"][:7],
                     "time": result["updated_at"], "url": f"https://github.com/{OWNER}/{app.repo}/actions/runs/{result['id']}"}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, APPLICATIONS.items()))
