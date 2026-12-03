"""Check the Grafana datasource and the live fleet through Grafana's HTTP API."""

import json
from time import sleep
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


GRAFANA = "http://127.0.0.1:3300"
DATASOURCE = "/api/datasources/proxy/uid/sourcepoint-metrics/api/v1/query"


def load(path):
    with urlopen(GRAFANA + path, timeout=5) as response:
        return json.load(response)


def query(expression):
    response = load(f"{DATASOURCE}?{urlencode({'query': expression})}")
    if response["status"] != "success":
        raise ValueError("The Grafana datasource rejected the query.")
    return response["data"]["result"]


for uid in ("sourcepoint-fleet", "sourcepoint-capacity", "sourcepoint-app"):
    dashboard = load(f"/api/dashboards/uid/{uid}")["dashboard"]
    if dashboard["uid"] != uid or not dashboard["panels"]:
        raise SystemExit(f"Grafana did not provision {uid}.")
    print(f'{dashboard["title"]}: {len(dashboard["panels"])} panels.')

for attempt in range(12):
    try:
        probes = query("last_over_time(sourcepoint_ops_probe_available[5m])")
        applications = {sample["metric"]["application"] for sample in probes}
        memory = query("last_over_time(sourcepoint_ops_vm_memory_used_pct[5m])")
        containers = query("last_over_time(sourcepoint_ops_container_memory_mib[5m])")
    except (URLError, ValueError):
        pass
    else:
        if len(applications) >= 8 and memory and containers:
            print(f"Grafana queried {len(probes)} probes in {len(applications)} apps and {len(containers)} containers.")
            break
    sleep(5)
else:
    raise SystemExit("Grafana did not return fresh metrics for the server and all eight applications.")
