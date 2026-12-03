"""Generate the private SourcePoint New Relic operations dashboard."""

import argparse
import json
from pathlib import Path

from collect import APPLICATIONS
from dashboards import average, chart, component_table, dashboard, latest, metric, page, probe_table, query, where


APM = {
    "core": "SourcePoint-Web",
    "finance": "SourcePoint-Finance",
    "commerce": "SourcePoint-Ecommerce-API",
    "stock": "Stock-AI",
    "wealth": "Wealth-Manager-API",
    "coinback": "Coinback-API",
    "institute": "Institute-Management-API",
    "assets": "SourcePoint-AssetManagement-API",
}
NAME = "SourcePoint · Operations command center"
PRESSURE = [(0, "success"), (85, "warning"), (93, "critical")]
PASS_RATE = [(0, "critical"), (95, "warning"), (99.5, "success")]
CYAN = "#00bcd4"
VIOLET = "#a471fc"
AMBER = "#f5a524"


def visual(title, kind, source, expression, grid, tail="", description=None):
    return chart(title, kind, query(source, expression, tail), *grid, description=description)


def gauge(title, source, expression, grid, maximum, bands):
    widget = visual(title, "gauge", source, expression, grid)
    widget["rawConfiguration"].update(
        gaugeSettings={"display": "auto", "displayMode": "arc", "min": 0, "max": maximum,
                       "showThresholdMarkers": True, "showThresholdLabels": True, "thresholdsColorMode": "gradient"},
        thresholds={"thresholds": [{"from": value, "severity": color} for value, color in bands]},
    )
    return widget


def area(title, source, expression, grid, color, tail="TIMESERIES AUTO", description=None):
    widget = visual(title, "area", source, expression, grid, tail, description)
    widget["rawConfiguration"].update(colors={"color": color}, nullValues={"nullValue": "remove"})
    return widget


def marked_memory_trend(source):
    widget = area("Docker VM memory pressure bands", source, average("vm.memory_used_pct", "Used %"),
                  (4, 1, 7, 5), CYAN)
    widget["rawConfiguration"]["thresholds"] = {"isLabelVisible": True, "thresholds": [
        {"name": "High pressure", "from": 85, "to": 93, "severity": "warning"},
        {"name": "Critical pressure", "from": 93, "severity": "critical"},
    ]}
    return widget


def readiness():
    return f"100 * average({metric('probe.available')}) AS 'Pass %'"


def fleet(account_id):
    source = where()
    apps = where("application IS NOT NULL")
    markdown = {
        "title": "Operations command center", "visualization": {"id": "viz.markdown"},
        "layout": {"row": 1, "column": 1, "width": 12, "height": 1},
        "rawConfiguration": {"text": "### Operations command center\n"
            "Open the Physical Mac, Docker VM, or application tabs for detail. "
            f"[APM & Services](https://one.newrelic.com/nr1-core?account={account_id})"},
    }
    return page(
        "Fleet overview",
        markdown,
        gauge("Fleet probe pass rate", source, readiness(), (2, 1, 3, 3), 100, PASS_RATE),
        visual("Applications reporting checks", "billboard", where(f"metricName = '{metric('probe.available')}'"),
               "uniqueCount(application) AS 'Applications'", (2, 4, 3, 3)),
        gauge("Docker VM memory used", source, latest("vm.memory_used_pct", "Used %"), (2, 7, 3, 3), 100, PRESSURE),
        visual("Mac data volume free", "billboard", source, latest("host.disk_free_gib", "GiB"), (2, 10, 3, 3)),
        visual("Application checks and p95 latency", "table", apps, ", ".join([
            readiness(), f"percentile({metric('probe.duration_ms')}, 95) AS 'p95 ms'",
            "uniqueCount(probe) AS 'Routes checked'",
        ]), (5, 1, 12, 6), "FACET application LIMIT 12"),
        visual("Availability by application", "line", apps, readiness(),
               (11, 1, 6, 5), "FACET application LIMIT 12 TIMESERIES"),
        visual("p95 probe latency by application", "line", apps, f"percentile({metric('probe.duration_ms')}, 95)",
               (11, 7, 6, 5), "FACET application LIMIT 12 TIMESERIES"),
        visual("Collector coverage", "line", source, ", ".join([
            average("collector.up", "Collector"), average("docker.snapshot_available", "Docker state"),
            average("docker.resources_available", "Docker resources"), average("vm.sample_available", "VM sample"),
        ]), (16, 1, 12, 4), "TIMESERIES"),
        probe_table(source, 20, host=True),
    )


def mac_page():
    source = where()
    def stat(title, key, unit, grid):
        return visual(title, "billboard", source, latest(f"host.{key}", unit), grid)

    return page(
        "Physical Mac",
        gauge("Mac CPU busy", source, f"100 - latest({metric('host.cpu_idle_pct')}) AS 'Busy %'",
              (1, 1, 3, 3), 100, [(0, "success"), (75, "warning"), (90, "critical")]),
        gauge("macOS headroom estimate", source, latest("host.macos_memory_free_pct", "Free %"),
              (1, 4, 3, 3), 100, [(0, "critical"), (10, "warning"), (25, "success")]),
        gauge("Mac data volume used", source, latest("host.disk_used_pct", "Used %"),
              (1, 7, 3, 3), 100, [(0, "success"), (80, "warning"), (92, "critical")]),
        visual("Mac uptime", "billboard", source, f"latest({metric('host.uptime_seconds')}) / 3600 AS 'Hours'",
               (1, 10, 3, 3)),
        visual("CPU and system activity", "line", source, ", ".join([
            average("host.cpu_user_pct", "User %"), average("host.cpu_system_pct", "System %"),
            f"100 - average({metric('host.cpu_idle_pct')}) AS 'Busy %'",
        ]), (4, 1, 6, 5), "TIMESERIES"),
        visual("Mac load and running processes", "line", source, ", ".join([
            average("host.load_1m", "1 min"), average("host.load_5m", "5 min"),
            average("host.load_15m", "15 min"), average("host.processes_running", "Running processes"),
        ]), (4, 7, 6, 5), "TIMESERIES"),
        visual("Memory composition in GiB", "line", source, ", ".join(
            average(f"host.ram_{label}_gib", label.replace("_", " ").title())
            for label in ("total", "active", "wired", "compressed", "file_backed")
        ), (9, 1, 6, 5), "TIMESERIES", "File-backed memory can overlap other categories."),
        visual("macOS swap in GiB", "line", source, ", ".join([
            average("host.swap_used_gib", "Used"), average("host.swap_free_gib", "Free"),
        ]), (9, 7, 6, 5), "TIMESERIES"),
        visual("macOS swap traffic", "line", source, ", ".join([
            average("host.swap_in_mib_per_second", "In MiB/s"), average("host.swap_out_mib_per_second", "Out MiB/s"),
        ]), (14, 1, 6, 5), "TIMESERIES"),
        area("Mac internal SSD throughput", source, average("host.ssd_io_mib_per_second", "MiB/s"),
             (14, 7, 6, 5), VIOLET),
        stat("Mac data volume free", "disk_free_gib", "GiB", (19, 1, 4, 3)),
        stat("Processes on macOS", "processes", "Processes", (19, 5, 4, 3)),
        stat("macOS thermal warning", "thermal_warning_reported", "Warning (1 = yes)", (19, 9, 4, 3)),
    )


def container_rank(source, title, name, label, grid, facets="container"):
    return visual(title, "bar", source, average(f"container.{name}", label),
                  grid, f"FACET {facets} LIMIT 12")


def docker_page():
    source = where()
    return page(
        "Docker VM and workloads",
        gauge("Docker VM memory used", source, latest("vm.memory_used_pct", "Used %"), (1, 1, 3, 3), 100, PRESSURE),
        gauge("Docker VM RAM available", source, latest("vm.ram_available_gib", "GiB"), (1, 4, 3, 3), 4,
              [(0, "critical"), (0.5, "warning"), (1, "success")]),
        visual("Docker VM swap free", "billboard", source, latest("vm.swap_free_gib", "GiB"), (1, 7, 3, 3)),
        visual("Docker VM uptime", "billboard", source, f"latest({metric('vm.uptime_seconds')}) / 3600 AS 'Hours'",
               (1, 10, 3, 3)),
        marked_memory_trend(source),
        area("Docker VM swap writes", source, average("vm.swap_out_mib_per_second", "MiB/s"),
             (4, 8, 5, 5), AMBER),
        container_rank(source, "Top containers by RAM", "memory_mib", "MiB", (9, 1, 6, 5), "application, container"),
        container_rank(source, "Top containers by CPU", "cpu_pct", "CPU %", (9, 7, 6, 5), "application, container"),
        area("Docker VM load", source, average("vm.load_1m", "1-minute average"), (14, 1, 6, 4), VIOLET),
        visual("SourcePoint Celery workers", "line", source, latest("core.running_workers", "Workers"),
               (14, 7, 6, 4), "TIMESERIES"),
        component_table(source, 18, height=9, limit=80),
    )


def application_page(key, name):
    source = where(f"application = '{name}'")
    apm = f"FROM Transaction WHERE appName = '{APM[key]}'"
    apm_errors = f"FROM TransactionError WHERE appName = '{APM[key]}'"
    probe_p95 = f"percentile({metric('probe.duration_ms')}, 95)"
    rpm = "rate(count(*), 1 minute) AS 'Requests/min'"
    error_rate = "percentage(count(*), WHERE error IS true) AS 'Error %'"
    return page(
        name.removeprefix("SourcePoint "),
        gauge("Probe pass rate", source, readiness(), (1, 1, 3, 3), 100, PASS_RATE),
        visual("p95 probe latency", "billboard", source, f"{probe_p95} AS 'ms'", (1, 4, 3, 3)),
        visual("APM requests per minute", "billboard", apm, rpm, (1, 7, 3, 3)),
        visual("APM error rate", "billboard", apm, error_rate, (1, 10, 3, 3)),
        visual("APM response-time percentiles", "line", apm, "percentile(duration * 1000, 50, 95, 99) AS 'ms'",
               (4, 1, 6, 5), "TIMESERIES"),
        area("APM throughput", apm, rpm, (4, 7, 6, 5), CYAN),
        visual("Slowest transactions", "table", apm,
               "percentile(duration * 1000, 95) AS 'p95 ms', count(*) AS 'Requests'",
               (9, 1, 7, 5), "FACET name LIMIT 20"),
        visual("APM error classes", "table", apm_errors, "count(*) AS 'Errors'",
               (9, 8, 5, 5), "FACET error.class LIMIT 15", "This table fills when error events are present."),
        visual("Route readiness", "line", source, readiness(), (14, 1, 6, 5), "FACET probe TIMESERIES"),
        visual("Probe latency heatmap", "heatmap", source,
               f"histogram({metric('probe.duration_ms')}, width:3000, buckets:24)",
               (14, 7, 6, 5), "TIMESERIES AUTO"),
        probe_table(source, 19),
        container_rank(source, "Memory by container", "memory_mib", "MiB", (24, 1, 6, 5)),
        container_rank(source, "CPU by container", "cpu_pct", "CPU %", (24, 7, 6, 5)),
        visual("Container network totals", "table", source, ", ".join([
            latest("container.network_rx_bytes_total", "Received bytes"), latest("container.network_tx_bytes_total", "Sent bytes"),
            latest("container.block_read_bytes_total", "Read bytes"), latest("container.block_write_bytes_total", "Written bytes"),
        ]), (29, 1, 12, 5), "FACET container LIMIT 30", "Network and block I/O counters are cumulative for the container."),
        component_table(source, 34, height=7),
    )


def definition(account_id):
    result = dashboard(NAME, "Service performance, readiness, Docker VM and physical Mac mini health.",
                       fleet(account_id), mac_page(), docker_page(),
                       *(application_page(key, name) for key, name in APPLICATIONS.items()))
    for section in result["pages"]:
        for widget in section["widgets"]:
            for data in widget["rawConfiguration"].get("nrqlQueries", []):
                data["accountIds"] = [account_id]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.account_id <= 0:
        parser.error("--account-id must be a positive New Relic account ID.")
    args.output.write_text(json.dumps(definition(args.account_id), indent=2, ensure_ascii=False) + "\n")
