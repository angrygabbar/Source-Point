# SourcePoint New Relic dashboards

The Mac mini collector sends operational telemetry to the existing New Relic account every two minutes. It uses the existing server-side ingest credential. The server dashboard separates the physical Mac from the Docker VM and shows available RAM, free swap, swap-out activity, and the internal and public SourcePoint health probes.

The eight application dashboards show availability, probe latency, dependencies, CPU, memory, restart counters, and out-of-memory flags. Wealth Manager, Institute Management, and Asset Management also have APM pages tied to their configured application names. Those pages populate when there is application telemetry in the selected time range.

Run the dashboard generator with the New Relic account ID from the dashboard account picker.

```sh
python3 infrastructure/newrelic/dashboards.py --account-id ACCOUNT_ID --output-dir dashboard-import
```

In New Relic Dashboards, use **Import dashboard** for each JSON file. Select the same account and keep access private unless sharing is intended. Files use the documented New Relic dashboard format.

The **Deploy SourcePoint New Relic telemetry** GitHub Actions workflow validates the production probe targets and installs the collector as a user LaunchAgent. Application containers continue running during the collector installation. The ingest key stays in the existing server configuration.
