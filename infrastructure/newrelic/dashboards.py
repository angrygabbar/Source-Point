"""Render private New Relic dashboard imports for a specific account."""

import argparse
import json
from pathlib import Path

from collect import APPLICATIONS, HOST, PREFIX


APM = {
    "wealth": "Wealth-Manager-API",
    "institute": "Institute-Management-API",
    "assets": "SourcePoint-AssetManagement-API",
}
DEPENDENCIES = {
    "core": ("web", "postgres", "redis", "worker", "scheduler"),
    "finance": ("finance", "finance-db"),
    "commerce": ("api-gateway", "keycloak-runtime", "kafka", "clamav", "postgres"),
    "stock": ("application", "postgres"),
    "wealth": ("api", "frontend"),
    "coinback": ("api", "frontend", "scanner"),
    "institute": ("backend", "worker", "frontend", "postgres", "redis", "minio", "backup"),
    "assets": ("asset-api", "asset-worker", "asset-db"),
}


def metric(name):
    return PREFIX + name


def where(extra=""):
    return f"FROM Metric WHERE sourcepointHost = '{HOST}'" + (f" AND {extra}" if extra else "")


def query(source, expression, tail=""):
    event_type, separator, predicate = source.partition(" WHERE ")
    return f"SELECT {expression} {event_type}{separator}{predicate}" + (f" {tail}" if tail else "")


def latest(name, title):
    return f"latest({metric(name)}) AS '{title}'"


def average(name, title):
    return f"average({metric(name)}) AS '{title}'"


def max_sample(name, title):
    return f"max({metric(name)}) AS '{title}'"


def chart(title, viz, nrql, row, col, width, height, description=None):
    spec = {"title": title, "visualization": {"id": "viz." + viz},
            "layout": {"row": row, "column": col, "width": width, "height": height},
            "rawConfiguration": {"nrqlQueries": [{"query": nrql}]}}
    if description is not None:
        spec["description"] = description
    return spec


def page(name, *widgets):
    return {"name": name, "widgets": list(widgets)}


def dashboard(name, description, *pages):
    return {"name": name, "description": description, "permissions": "PRIVATE", "pages": list(pages)}


def probe_table(source, row, *, host=False):
    columns = [latest("probe.available", "Pass (1 = yes)"), latest("probe.http_status", "HTTP"),
               latest("probe.duration_ms", "Latest ms")]
    facets = "application, probe" if host else "probe"
    return chart("Probe status by route", "table", query(source, ", ".join(columns), f"FACET {facets} LIMIT 35"),
                 row, 1, 12, 5, "An expected sign-in redirect counts as a pass. HTTP 0 indicates a transport failure.")


def component_table(source, row, height=6, limit=40):
    fields = [
        latest("container.running", "Running (1 = yes)"),
        latest("container.health", "Health (1 = healthy, -1 = unset)"),
        latest("container.restarts", "Restarts"),
        latest("container.oom", "OOM (1 = yes)"),
        latest("container.cpu_pct", "CPU %"),
        latest("container.memory_mib", "Memory MiB"),
    ]
    return chart("Component status", "table",
                 query(source, ", ".join(fields), f"FACET component, container LIMIT {limit}"),
                 row, 1, 12, height, "Restarts are cumulative for the current container.")


def server_dashboard():
    source = where()
    host_overview = page(
        "Memory and readiness",
        chart("Docker VM memory used %", "billboard", query(source, latest("vm.memory_used_pct", "Used %")), 1, 1, 4, 2),
        chart("Docker VM RAM available", "billboard", query(source, latest("vm.ram_available_gib", "GiB")), 1, 5, 4, 2),
        chart("Docker VM swap free", "billboard", query(source, latest("vm.swap_free_gib", "GiB")), 1, 9, 4, 2),
        chart("RAM and swap headroom", "line", query(source, ", ".join([
            average("vm.ram_available_gib", "RAM available GiB"),
            average("vm.swap_free_gib", "Swap free GiB"),
        ]), "TIMESERIES"), 3, 1, 6, 4),
        chart("Swap-out activity", "line", query(source, average("vm.swap_out_mib_per_second", "MiB/s"), "TIMESERIES"), 3, 7, 6, 4,
              "Use this trend with available RAM. Swap occupied by older pages does not measure current paging activity."),
        chart("SourcePoint health-check success", "line", query(
            where("application = 'SourcePoint Core'"),
            f"100 * average({metric('probe.available')}) AS 'Pass %'",
            "FACET probe TIMESERIES"), 7, 1, 6, 4),
        chart("SourcePoint p95 health-check latency", "line", query(
            where("application = 'SourcePoint Core'"), f"percentile({metric('probe.duration_ms')}, 95)",
            "FACET probe TIMESERIES"), 7, 7, 6, 4),
        probe_table(source, 11, host=True),
    )
    host_resources = page(
        "Host and workloads",
        chart("Mac SSD free", "line", query(source, average("host.disk_free_gib", "GiB"), "TIMESERIES"), 1, 1, 4, 4),
        chart("Mac memory free estimate", "line", query(source, average("host.macos_memory_free_pct", "Free %"), "TIMESERIES"),
              1, 5, 4, 4, "macOS memory pressure estimate from the physical Mac."),
        chart("Mac load average", "line", query(source, average("host.load_1m", "Load"), "TIMESERIES"), 1, 9, 4, 4),
        chart("Collector coverage", "line", query(source, ", ".join([
            average("collector.up", "Collector heartbeat"), average("docker.snapshot_available", "Docker status"),
            average("docker.resources_available", "Docker resource stats"),
            average("vm.sample_available", "VM memory sample"),
        ]), "TIMESERIES"), 5, 1, 6, 4),
        chart("Top containers by memory", "bar", query(source, average("container.memory_mib", "MiB"),
              "FACET application, container LIMIT 15"), 5, 7, 6, 4),
        chart("Docker status across apps", "table", query(source, ", ".join([
            latest("container.running", "Running"), latest("container.health", "Health"),
            latest("container.restarts", "Restarts"), latest("container.oom", "OOM"),
        ]), "FACET application, component, container LIMIT 80"), 9, 1, 12, 9),
    )
    return dashboard("SourcePoint · Mac mini operations",
                     "Physical Mac, Docker VM pressure, SourcePoint health checks, and deployed application status.",
                     host_overview, host_resources)


def apm_page(app):
    source = f"FROM Transaction WHERE appName = '{app}'"
    errors = f"FROM TransactionError WHERE appName = '{app}'"
    return page(
        "APM",
        chart("Requests per minute", "line", query(source, "rate(count(*), 1 minute)", "TIMESERIES"), 1, 1, 4, 4),
        chart("Error percentage", "line", query(source, "percentage(count(*), WHERE error IS true)", "TIMESERIES"), 1, 5, 4, 4),
        chart("Response time percentiles", "line", query(source, "percentile(duration, 50, 95, 99)", "TIMESERIES"),
              1, 9, 4, 4, "APM transaction duration in seconds."),
        chart("Slowest transactions", "table", query(
            source, "percentile(duration, 95) AS 'p95 seconds', count(*) AS 'Requests'", "FACET name LIMIT 20"),
            5, 1, 7, 6),
        chart("Error classes", "table", query(errors, "count(*) AS 'Errors'", "FACET error.class LIMIT 20"), 5, 8, 5, 6),
    )


def app_dashboard(key, name):
    source = where(f"application = '{name}'")
    overview = page(
        "Availability",
        chart("Probe pass rate", "billboard", query(
            source, f"100 * average({metric('probe.available')}) AS 'Pass %'"),
            1, 1, 6, 2, "Measured over the dashboard time range."),
        chart("p95 probe latency", "billboard", query(source, f"percentile({metric('probe.duration_ms')}, 95)"),
              1, 7, 6, 2),
        chart("Availability by route", "line", query(
            source, f"100 * average({metric('probe.available')}) AS 'Pass %'", "FACET probe TIMESERIES"),
            3, 1, 6, 4),
        chart("Response latency by route", "line", query(source, f"percentile({metric('probe.duration_ms')}, 95)",
              "FACET probe TIMESERIES"), 3, 7, 6, 4),
        probe_table(source, 7),
    )
    resources = page(
        "Containers",
        chart("CPU use by container", "line", query(source, average("container.cpu_pct", "CPU %"),
              "FACET container LIMIT 12 TIMESERIES"), 1, 1, 6, 4),
        chart("Memory use by container", "line", query(source, average("container.memory_mib", "MiB"),
              "FACET container LIMIT 12 TIMESERIES"), 1, 7, 6, 4),
        chart("Restart count by component", "line", query(source, max_sample("container.restarts", "Restarts"),
              "FACET component LIMIT 15 TIMESERIES"), 5, 1, 6, 4),
        chart("Out-of-memory flags", "table", query(source, max_sample("container.oom", "OOM (1 = yes)"),
              "FACET component, container LIMIT 40"), 5, 7, 6, 4),
        component_table(source, 9, height=8 if key == "commerce" else 5),
    )
    names = ", ".join(f"'{component}'" for component in DEPENDENCIES[key])
    dependencies = source + f" AND component IN ({names})"
    operations = [
        component_table(dependencies, 1, 5),
        chart("Dependency health trend", "line", query(dependencies, latest("container.health", "Docker health"),
              "FACET component LIMIT 12 TIMESERIES"), 6, 1, 6, 4),
        chart("Dependency memory trend", "line", query(dependencies, average("container.memory_mib", "MiB"),
              "FACET component LIMIT 12 TIMESERIES"), 6, 7, 6, 4),
    ]
    if key == "core":
        operations.append(chart("Running Celery worker containers", "line",
              query(where(), latest("core.running_workers", "Workers"), "TIMESERIES"), 10, 1, 12, 3))
    pages = [overview, page("Dependencies", *operations), resources]
    if key in APM:
        pages.append(apm_page(APM[key]))
    return dashboard("SourcePoint · " + (name.removeprefix("SourcePoint ")),
                     f"{name} endpoint availability, component health, and resource use on the Mac mini.", *pages)


def dashboards(account_id):
    definitions = {"server": server_dashboard(), **{key: app_dashboard(key, name) for key, name in APPLICATIONS.items()}}
    for spec in definitions.values():
        for section in spec["pages"]:
            for widget in section["widgets"]:
                for data in widget["rawConfiguration"]["nrqlQueries"]:
                    data["accountIds"] = [account_id]
    return definitions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--account-id", type=int, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.account_id <= 0:
        parser.error("account-id must be a positive New Relic account ID.")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for name, spec in dashboards(args.account_id).items():
        (args.output_dir / f"{name}.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
    print("Generated nine private New Relic dashboard imports.")


if __name__ == "__main__":
    main()
