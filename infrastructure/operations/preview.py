"""Inert local preview metrics. The preview never sends a GitHub request."""

from math import sin
from time import time

from telemetry import RANGES


def populate(snapshot, operations):
    now = int(time())
    snapshot["sampled_at"] = now - 32
    snapshot["host"] = {
        "host_cpu_idle_pct": 69, "host_macos_memory_free_pct": 37,
        "host_disk_free_gib": 71.2, "host_uptime_seconds": 25119, "host_thermal_warning_reported": 0,
        "host_cpu_user_pct": 21.4, "host_cpu_system_pct": 9.6,
        "host_disk_total_gib": 228.3, "host_disk_used_pct": 68.8, "host_ssd_io_mib_per_second": 3.4,
        "host_ram_total_gib": 16, "host_ram_active_gib": 5.7, "host_ram_wired_gib": 3.2,
        "host_ram_compressed_gib": 2.1, "host_swap_used_gib": 1.4, "host_swap_free_gib": 2.6,
        "host_load_1m": 2.4, "host_load_5m": 2.7, "host_load_15m": 2.5,
        "host_processes": 462, "host_processes_running": 5,
        "vm_memory_used_pct": 95.7, "vm_ram_available_gib": 0.503, "vm_swap_free_gib": 3.1,
        "vm_ram_total_gib": 11.7, "vm_swap_used_gib": 0.9, "vm_load_1m": 2.9, "vm_uptime_seconds": 24689,
        "vm_sample_available": 1, "docker_snapshot_available": 1, "vm_swap_out_mib_per_second": 0.04,
        "docker_resources_available": 1,
    }
    route_names = ["API readiness", "Public gateway", "Frontend sign-in", "Identity discovery", "Operations portal"]
    component_names = [
        ("Web", "Worker", "Scheduler"), ("Application",), ("Gateway", "Storefront", "Seller portal", "Operations portal"),
        ("Application",), ("API", "Frontend"), ("API", "Scanner", "Frontend"), ("API", "Worker", "Frontend"), ("API", "Worker"),
    ]
    for index, app in enumerate(snapshot["applications"]):
        latest = operations.get(app["id"])
        stopped = latest and latest["status"] == "verified" and latest["action"] == "stop"
        app["status"] = latest["status"].capitalize() if app["operation"] else "Maintenance" if stopped else "Healthy"
        app["maintenance"] = "stopped" if stopped else None
        app["runner"] = "Busy" if app["operation"] else "Online"
        app["deploy"] = {"number": 108 - index * 9, "time": "2026-12-03T08:46:56Z",
                         "sha": "6c4294e", "url": app["repo"] + "/actions"}
        app["probes"] = [{"name": name, "passed": not stopped, "latency": 52 + index * 28 + count * 67,
                          "http_status": 503 if stopped else (302 if name == "Frontend sign-in" else 200)}
                         for count, name in enumerate(route_names[:[2, 2, 5, 2, 3, 2, 3, 2][index]])]
        app["containers"] = [{"name": app["id"] + "-" + name.lower().replace(" ", "-"),
                              "component": name, "running": int(not stopped), "health": int(not stopped),
                              "cpu_pct": 0.9 + index + count, "memory_mib": 127 + count * 48,
                              "restarts": 0, "oom": 0, "pids": 12 + 2 * count, "memory_limit_mib": 1024,
                              "network_rx_bytes_total": 24e6 + index * 7e6, "network_tx_bytes_total": 12e6,
                              "block_read_bytes_total": 21e6, "block_write_bytes_total": 9e6,
                              "image_info": "sourcepoint/" + app["id"] + ":preview"}
                             for count, name in enumerate(component_names[index])]


def trends(period):
    lookback, step = RANGES[period]
    end = int(time()) // step * step
    start = end - lookback
    stamps = range(start, end + 1, step)
    docker = []
    mac = []
    for index, ts in enumerate(stamps):
        progress = index * step / lookback
        high = 92 + progress * 3.7 + sin(index * 0.53) * 0.9 + sin(index * 1.8) * 0.3
        busy = 29 + sin(index * 0.67) * 8 + sin(index * 1.8) * 6 + 14 * max(0, sin(index * 0.42))
        docker.append([ts, round(high, 2)])
        mac.append([ts, round(busy, 2)])
    docker[-1][1] = 95.7
    mac[-1][1] = 31
    return {"start": start, "end": end, "step": step, "available": True, "series": {"docker": docker, "mac": mac}}
