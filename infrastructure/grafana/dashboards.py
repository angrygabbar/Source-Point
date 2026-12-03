"""Generate Grafana's provisioned SourcePoint dashboards."""

import argparse
from itertools import count
import json
from pathlib import Path


DATASOURCE = {"type": "prometheus", "uid": "sourcepoint-metrics"}
GREEN = "#26c99a"
RED = "#f2495c"
AMBER = "#ffb357"
CYAN = "#32d5f9"
VIOLET = "#a88bfa"
ALL_PROBES = "sourcepoint_ops_probe_available"
LATENCY = "sourcepoint_ops_probe_duration_ms"
RAM = "sourcepoint_ops_vm_memory_used_pct"
CONTAINER_RAM = "sourcepoint_ops_container_memory_mib"
CONTAINER_CPU = "sourcepoint_ops_container_cpu_pct"
APPLICATION = '{application=~"${application:regex}"}'
PRESSURE = [(None, GREEN), (85, AMBER), (93, RED)]
HEADROOM = [(None, RED), (0.5, AMBER), (1, GREEN)]
AVAILABILITY = [(None, RED), (95, AMBER), (99.5, GREEN)]
FAILURES = [(None, GREEN), (1, RED)]
REDUCER = {"values": False, "calcs": ["lastNotNull"], "fields": ""}
DASHBOARDS = {
    "sourcepoint-command": ("SourcePoint · Operations command center", "operations-command-center"),
    "sourcepoint-fleet": ("SourcePoint · Fleet overview", "fleet-overview"),
    "sourcepoint-capacity": ("SourcePoint · Mac mini capacity", "mac-mini-capacity"),
    "sourcepoint-app": ("SourcePoint · Application detail", "application-detail"),
}


def sample(name):
    return f"last_over_time({name}[5m])"


def panel(title, kind, grid, queries, *, unit="short", thresholds=None, bounds=None, description=None):
    x, y, w, h = grid
    defaults = {"unit": unit, "noValue": "No sample", "color": {"mode": "palette-classic"}}
    if bounds is not None:
        defaults["min"], defaults["max"] = bounds
    if thresholds is not None:
        defaults.update(color={"mode": "thresholds"}, thresholds={
            "mode": "absolute", "steps": [{"value": value, "color": color} for value, color in thresholds],
        })
    instant = kind in {"stat", "gauge", "bargauge"}
    data = {
        "title": title, "type": kind, "datasource": DATASOURCE,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "targets": [
            {"refId": chr(65 + index), "datasource": DATASOURCE, "expr": expr, "legendFormat": legend,
             "instant": instant, "range": not instant, "interval": "2m", "editorMode": "code"}
            for index, (expr, legend) in enumerate(queries)
        ],
    }
    if description:
        data["description"] = description
    return data


def stat(title, expr, grid, *, unit="short", thresholds=None, description=None):
    data = panel(title, "stat", grid, [(expr, "")], unit=unit,
                 thresholds=thresholds or [(None, CYAN)], description=description)
    data["options"] = {"reduceOptions": REDUCER, "colorMode": "background", "graphMode": "none",
                       "justifyMode": "auto", "textMode": "value"}
    return data


def gauge(title, expr, grid, *, unit, bounds, thresholds, description=None):
    data = panel(title, "gauge", grid, [(expr, "")], unit=unit, bounds=bounds, thresholds=thresholds,
                 description=description)
    data["options"] = {"reduceOptions": REDUCER, "showThresholdLabels": False, "showThresholdMarkers": True}
    return data


def trend(title, grid, queries, *, unit, colors=(), thresholds=None, bounds=None, description=None):
    data = panel(title, "timeseries", grid, queries, unit=unit, bounds=bounds,
                 thresholds=thresholds, description=description)
    defaults = data["fieldConfig"]["defaults"]
    defaults["custom"] = {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 18,
                          "gradientMode": "opacity", "showPoints": "never", "spanNulls": False}
    if thresholds:
        defaults["custom"]["thresholdsStyle"] = {"mode": "area"}
    data["fieldConfig"]["overrides"] = [
        {"matcher": {"id": "byName", "options": name},
         "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}
        for name, color in colors
    ]
    data["options"] = {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                       "tooltip": {"mode": "multi", "sort": "desc"}}
    return data


def ranking(title, grid, expr, legend, unit, color):
    data = panel(title, "bargauge", grid, [(expr, legend)], unit=unit)
    data["fieldConfig"]["defaults"].update(color={"mode": "fixed", "fixedColor": color}, min=0)
    data["options"] = {"reduceOptions": REDUCER, "orientation": "horizontal", "displayMode": "gradient",
                       "showUnfilled": True, "minVizHeight": 12, "maxVizHeight": 32, "valueMode": "color"}
    return data


def timeline(title, grid, expr, legend, labels, description=None):
    data = panel(title, "state-timeline", grid, [(expr, legend)], description=description)
    data["fieldConfig"]["defaults"].update(
        color={"mode": "thresholds"},
        thresholds={"mode": "absolute", "steps": [
            {"value": value if index else None, "color": color}
            for index, (value, _, color) in enumerate(labels)
        ]},
        mappings=[{
            "type": "value",
            "options": {str(value): {"text": text, "color": color, "index": index}
                        for index, (value, text, color) in enumerate(labels)},
        }],
        custom={"fillOpacity": 88, "lineWidth": 0, "spanNulls": False},
    )
    data["options"] = {"mergeValues": True, "showValue": "never", "rowHeight": 0.72,
                       "legend": {"displayMode": "list", "placement": "bottom", "showLegend": False},
                       "tooltip": {"mode": "single"}}
    return data


def latency_heatmap(grid):
    data = panel("Response-time distribution", "heatmap", grid,
                 [(LATENCY + APPLICATION, "{{probe}}")], unit="ms",
                 description="Color intensity shows how many probe samples landed in each latency band.")
    data["options"] = {
        "calculate": True,
        "calculation": {"xBuckets": {"mode": "size", "value": "5m"},
                        "yBuckets": {"mode": "count", "value": "20"}},
        "cellGap": 2, "color": {"mode": "scheme", "scheme": "Viridis", "steps": 40},
        "legend": {"show": True}, "tooltip": {"show": True, "yHistogram": True}, "yAxis": {"unit": "ms"},
    }
    return data


def fleet():
    probes = sample(ALL_PROBES)
    return [
        stat("Applications sampled", f"count(count by (application) ({probes}))", (0, 0, 6, 4)),
        stat("Checks passing", f"100 * avg({probes})", (6, 0, 6, 4), unit="percent", thresholds=AVAILABILITY),
        stat("Failed checks", f"sum(1 - {probes})", (12, 0, 6, 4), thresholds=FAILURES),
        stat("Docker VM memory", sample(RAM), (18, 0, 6, 4), unit="percent", thresholds=PRESSURE),
        timeline("Application readiness", (0, 4, 15, 10), f"min by (application) ({probes})", "{{application}}",
                 [(0, "At least one check failed", RED), (1, "All checks passed", GREEN)],
                 "A failed probe puts the application in a failed state. Samples expire after five minutes."),
        ranking("Memory by application", (15, 4, 9, 10),
                f"sort_desc(sum by (application) ({sample(CONTAINER_RAM)}))", "{{application}}", "mbytes", VIOLET),
        trend("Slowest route p95 by application", (0, 14, 15, 9),
              [(f"max by (application) (quantile_over_time(0.95, {LATENCY}[10m]))", "{{application}}")],
              unit="ms", description="Each line shows the highest route p95 over a rolling ten-minute window."),
        ranking("CPU by application", (15, 14, 9, 9),
                f"sort_desc(sum by (application) ({sample(CONTAINER_CPU)}))", "{{application}}", "percent", CYAN),
        trend("Collector coverage", (0, 23, 24, 6),
              [("sourcepoint_ops_collector_up", "Collector"), ("sourcepoint_ops_vm_sample_available", "VM sample"),
               ("sourcepoint_ops_docker_snapshot_available", "Docker state"),
               ("sourcepoint_ops_docker_resources_available", "Docker resources")],
              unit="short", bounds=(0, 1), description="Each signal is 1 when a sample was collected. Gaps indicate missing data."),
    ]


def capacity():
    vm_ram = "sourcepoint_ops_vm_ram_available_gib"
    vm_swap = "sourcepoint_ops_vm_swap_free_gib"
    return [
        gauge("Docker VM memory pressure", sample(RAM), (0, 0, 8, 6), unit="percent", bounds=(0, 100),
              thresholds=PRESSURE, description="Used memory is 100% minus memory available inside the Docker VM."),
        gauge("Docker VM RAM available", sample(vm_ram), (8, 0, 7, 6), unit="suffix: GiB", bounds=(0, 4),
              thresholds=HEADROOM),
        stat("Mac SSD free", sample("sourcepoint_ops_host_disk_free_gib"), (15, 0, 5, 6), unit="suffix: GiB"),
        stat("Swap free", sample(vm_swap), (20, 0, 4, 6), unit="suffix: GiB"),
        trend("Docker VM pressure over time", (0, 6, 12, 9), [(RAM, "Memory used")], unit="percent",
              bounds=(0, 100), colors=[("Memory used", CYAN)], thresholds=PRESSURE,
              description="The shaded bands begin at 85% and 93%."),
        trend("VM memory and swap headroom", (12, 6, 12, 9),
              [(vm_ram, "RAM available"), (vm_swap, "Swap free")], unit="suffix: GiB",
              colors=[("RAM available", CYAN), ("Swap free", VIOLET)]),
        ranking("Top containers by memory", (0, 15, 12, 10),
                f"topk(10, {sample(CONTAINER_RAM)})", "{{application}} / {{component}}", "mbytes", VIOLET),
        ranking("Top containers by CPU", (12, 15, 12, 10),
                f"topk(10, {sample(CONTAINER_CPU)})", "{{application}} / {{component}}", "percent", CYAN),
        trend("Swap-out activity", (0, 25, 8, 8), [("sourcepoint_ops_vm_swap_out_mib_per_second", "Swap writes")],
              unit="suffix: MiB/s", colors=[("Swap writes", AMBER)],
              description="Paging activity per second. Free swap is tracked separately."),
        trend("Physical Mac memory headroom", (8, 25, 8, 8),
              [("sourcepoint_ops_host_macos_memory_free_pct", "Free memory estimate")], unit="percent",
              colors=[("Free memory estimate", CYAN)]),
        trend("Physical Mac load average", (16, 25, 8, 8),
              [("sourcepoint_ops_host_load_1m", "1-minute load")], unit="short", colors=[("1-minute load", VIOLET)]),
    ]


def application():
    probe = ALL_PROBES + APPLICATION
    latency = LATENCY + APPLICATION
    running = "sourcepoint_ops_container_running" + APPLICATION
    oom = "sourcepoint_ops_container_oom" + APPLICATION
    p95 = f"quantile_over_time(0.95, {latency}[10m])"
    return [
        gauge("Checks passing", f"100 * avg({sample(probe)})", (0, 0, 6, 6), unit="percent", bounds=(0, 100),
              thresholds=AVAILABILITY),
        gauge("Slowest route p95", f"max({p95})", (6, 0, 6, 6), unit="ms", bounds=(0, 2000),
              thresholds=[(None, GREEN), (1000, AMBER), (1800, RED)]),
        stat("Running containers", f"sum({sample(running)})", (12, 0, 6, 6)),
        stat("OOM flags", f"sum({sample(oom)})", (18, 0, 6, 6), thresholds=FAILURES),
        timeline("Readiness by route", (0, 6, 12, 9), sample(probe), "{{probe}}",
                 [(0, "Failed", RED), (1, "Passed", GREEN)],
                 "A sign-in redirect counts as a pass when the route expects authentication."),
        latency_heatmap((12, 6, 12, 9)),
        trend("Route latency percentiles", (0, 15, 12, 9),
              [(p95, "{{probe}} · p95"), (f"quantile_over_time(0.5, {latency}[10m])", "{{probe}} · p50")],
              unit="ms", description="Percentiles use a rolling ten-minute window per route."),
        timeline("Container health", (12, 15, 12, 9), sample("sourcepoint_ops_container_health" + APPLICATION),
                 "{{component}} · {{container}}",
                 [(-1, "Running without a Docker health check", AMBER), (0, "Unhealthy or stopped", RED),
                  (1, "Healthy", GREEN)]),
        ranking("Container memory", (0, 24, 12, 9),
                f"topk(10, {sample(CONTAINER_RAM + APPLICATION)})", "{{container}}", "mbytes", VIOLET),
        ranking("Container CPU", (12, 24, 12, 9),
                f"topk(10, {sample(CONTAINER_CPU + APPLICATION)})", "{{container}}", "percent", CYAN),
        trend("Restarts since container creation", (0, 33, 24, 8),
              [("sourcepoint_ops_container_restarts" + APPLICATION, "{{container}}")], unit="short"),
    ]


def mac_health():
    def host(name):
        return "sourcepoint_ops_host_" + name

    return [
        gauge("Mac CPU busy", f"100 - {sample(host('cpu_idle_pct'))}", (0, 0, 6, 5), unit="percent",
              bounds=(0, 100), thresholds=[(None, GREEN), (75, AMBER), (90, RED)]),
        gauge("macOS memory headroom estimate", sample(host("macos_memory_free_pct")), (6, 0, 6, 5),
              unit="percent", bounds=(0, 100), thresholds=[(None, RED), (10, AMBER), (25, GREEN)]),
        gauge("Mac data volume used", sample(host("disk_used_pct")), (12, 0, 6, 5), unit="percent",
              bounds=(0, 100), thresholds=[(None, GREEN), (80, AMBER), (92, RED)]),
        stat("Mac uptime", sample(host("uptime_seconds")), (18, 0, 6, 5), unit="dtdurations"),
        trend("CPU use", (0, 5, 12, 8),
              [(host("cpu_user_pct"), "User"), (host("cpu_system_pct"), "System"),
               (f"100 - {host('cpu_idle_pct')}", "Busy")], unit="percent", bounds=(0, 100)),
        trend("Load averages and running processes", (12, 5, 12, 8),
              [(host("load_1m"), "1 min"), (host("load_5m"), "5 min"), (host("load_15m"), "15 min"),
               (host("processes_running"), "Running processes")], unit="short"),
        trend("Physical memory composition", (0, 13, 12, 8),
              [(host(f"ram_{key}_gib"), label) for key, label in (
                  ("total", "Installed"), ("active", "Active"), ("wired", "Wired"),
                  ("compressed", "Compressed"), ("file_backed", "File-backed"))],
              unit="suffix: GiB", description="The file-backed estimate can overlap other memory categories."),
        trend("macOS swap allocation", (12, 13, 12, 8),
              [(host("swap_used_gib"), "Used"), (host("swap_free_gib"), "Available")], unit="suffix: GiB"),
        trend("macOS paging activity", (0, 21, 12, 8),
              [(host("swap_in_mib_per_second"), "Swap in"), (host("swap_out_mib_per_second"), "Swap out")],
              unit="suffix: MiB/s", description="Rates are calculated between collector samples."),
        trend("Internal SSD throughput", (12, 21, 12, 8),
              [(host("ssd_io_mib_per_second"), "Read + write")], unit="suffix: MiB/s"),
        stat("Mac data volume free", sample(host("disk_free_gib")), (0, 29, 8, 4), unit="suffix: GiB"),
        stat("Running and sleeping processes", sample(host("processes")), (8, 29, 8, 4)),
        stat("macOS thermal warning", sample(host("thermal_warning_reported")), (16, 29, 8, 4), thresholds=FAILURES,
             description="0 means macOS reports no thermal warning. 1 means macOS reports a warning. This is not a temperature sensor."),
    ]


def io_trend(title, grid, pairs, selector):
    return trend(title, grid, [
        (f"sum(rate(sourcepoint_ops_container_{metric}_bytes_total{selector}[10m]))", label)
        for metric, label in pairs
    ], unit="Bps", colors=[(pairs[0][1], CYAN), (pairs[1][1], VIOLET)],
        description="Rates use container counters over ten minutes and correct for counter resets.")


def detailed_application():
    return [
        *application(),
        stat("Unavailable checks", f"sum(1 - {sample(ALL_PROBES + APPLICATION)})",
             (0, 41, 6, 4), thresholds=FAILURES),
        stat("Tracked containers", f"count({sample('sourcepoint_ops_container_running' + APPLICATION)})",
             (6, 41, 6, 4)),
        stat("Container PIDs", f"sum({sample('sourcepoint_ops_container_pids' + APPLICATION)})",
             (12, 41, 6, 4)),
        stat("Total container memory", f"sum({sample(CONTAINER_RAM + APPLICATION)})",
             (18, 41, 6, 4), unit="mbytes"),
        io_trend("Network traffic", (0, 45, 12, 8),
                 [("network_rx", "Received"), ("network_tx", "Sent")], APPLICATION),
        io_trend("Storage traffic", (12, 45, 12, 8),
                 [("block_read", "Read"), ("block_write", "Written")], APPLICATION),
    ]


def collapsed_section(title, row, widgets):
    for widget in widgets:
        widget["gridPos"]["y"] += row + 1
    return {"title": title, "type": "row", "collapsed": True, "panels": widgets,
            "gridPos": {"x": 0, "y": row, "w": 24, "h": 1}}


def command_center():
    vm_panels = capacity()[:9] + [
        stat("Docker VM uptime", sample("sourcepoint_ops_vm_uptime_seconds"), (8, 25, 8, 8), unit="dtdurations"),
        trend("Docker VM load", (16, 25, 8, 8),
              [("sourcepoint_ops_vm_load_1m", "1-minute load")], unit="short"),
        io_trend("Container network traffic", (0, 33, 12, 8),
                 [("network_rx", "Received"), ("network_tx", "Sent")], ""),
        io_trend("Container storage traffic", (12, 33, 12, 8),
                 [("block_read", "Read"), ("block_write", "Written")], ""),
    ]
    view = dashboard("sourcepoint-command", [
        *fleet(),
        collapsed_section("Physical Mac health", 29, mac_health()),
        collapsed_section("Docker VM and containers", 30, vm_panels),
        collapsed_section("Application drill-down · select an app above", 31, detailed_application()),
    ])
    view["templating"] = application_filter()
    return view


def dashboard(uid, panels):
    title, _ = DASHBOARDS[uid]
    links = [{"title": label, "type": "link", "url": f"/d/{other}/{slug}", "includeVars": False,
              "keepTime": True, "targetBlank": False}
             for other, (label, slug) in DASHBOARDS.items() if other != uid]
    links.append({"title": "New Relic APM", "type": "link", "url": "https://one.newrelic.com/nr1-core",
                  "targetBlank": True})
    identifiers = count(1)
    for item in panels:
        item["id"] = next(identifiers)
        for nested in item.get("panels", []):
            nested["id"] = next(identifiers)
    return {
        "uid": uid, "title": title, "editable": False, "schemaVersion": 41, "version": 1,
        "tags": ["sourcepoint", "production"], "refresh": "2m", "timezone": "browser",
        "time": {"from": "now-1h", "to": "now"},
        "timepicker": {"refresh_intervals": ["2m", "5m", "15m", "1h"]},
        "panels": panels,
        "links": links,
    }


def application_filter():
    label_query = f"label_values({ALL_PROBES}, application)"
    return {"list": [{
        "name": "application", "label": "Application", "type": "query", "datasource": DATASOURCE,
        "query": {"query": label_query, "refId": "Applications"}, "definition": label_query,
        "current": {"text": "SourcePoint Core", "value": "SourcePoint Core"},
        "refresh": 1, "sort": 1, "multi": False, "includeAll": False,
    }]}


def definitions():
    app_view = dashboard("sourcepoint-app", application())
    app_view["templating"] = application_filter()
    return {
        "command": command_center(), "fleet": dashboard("sourcepoint-fleet", fleet()),
        "capacity": dashboard("sourcepoint-capacity", capacity()), "application": app_view,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for name, spec in definitions().items():
        (args.output_dir / f"{name}.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
