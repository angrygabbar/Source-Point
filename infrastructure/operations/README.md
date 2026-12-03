# SourcePoint Operations Console

The console runs on the Mac mini as a native LaunchAgent. It reads VictoriaMetrics for fleet readiness, capacity trends, Mac and Docker metrics. A GitHub App signs in approved admins and dispatches allowlisted actions to workflows in the owning private repositories. The runner matches the GitHub App identity and an active admin request before touching services. It verifies the result and preserves the GitHub run for the audit trail.

## Local preview

From the SourcePoint checkout, run the unit tests and start the loopback preview.

```sh
python3 -m unittest discover -s infrastructure/operations -p 'test_*.py'
python3 infrastructure/operations/console.py --preview "$(mktemp -d)" --port 3389
```

Open [the local preview](http://127.0.0.1:3389). It uses simulated metrics and workflow states. Start, Stop and Restart in the preview operate on the temporary SQLite database only.

## Production setup

1. Register a private GitHub App with the callback URL `https://gauravs-mac-mini.tail142919.ts.net:8443/auth/callback`. Install it on the selected SourcePoint repositories. Grant Actions read and write permission. Its login authorizes identity only. Installation tokens stay on the Mac. [GitHub App authentication](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app)
2. Copy `config.example.json` to the Mac's `~/.config/sourcepoint/operations/config.json` and set the actual GitHub App credentials and bot login generated from its slug. Add the approved numeric GitHub user IDs to `admin_github_ids` and set the target list. Store the PEM and config in the private directory with file mode 0600. The example enables Stock AI only. The allowlist controls both access to telemetry and authority to run actions.
3. Merge the Console and guard workflows into the owning repositories through their normal review process. Run **Install SourcePoint Operations Console** from Source-Point. The workflow installs the shared runner at `~/.config/sourcepoint/operations/current/runner.py`. To supply configuration through Actions, put the configuration JSON with its private_key PEM field in the encrypted OPERATIONS_CONFIG_BUNDLE secret in the production-platform environment and select configure. Select expose to enable private Tailscale access. The console uses port 8443, while Grafana uses port 443. [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve)
4. Put the same GitHub production access protections on the new maintenance workflow that each owning repository uses for deployment. Protect the Source-Point `production-platform` environment before enabling platform targets. For any existing maintenance workflows that remain available independently, restrict their production environment to trusted administrators.
5. Use **Verify runner** in an app's details to dispatch a read-only readiness check through its owning repository. Verify Stop and Start in an approved maintenance window.
6. Run **Deploy SourcePoint Grafana** with its existing mobile setting to refresh the shared collector when publishing image labels. Image tags are collected from the actual Docker containers and stay in local VictoriaMetrics.

## Phone and iPad access

Connect the device to the authorized Tailscale network and open the console at the configured private HTTPS origin in Safari. Sign in with a GitHub account on the console's admin allowlist. The mobile and tablet views expose the same data, with service controls in each app's details on narrower screens. The existing Grafana Viewer account is separate from this console. [Tailscale for iPhone and iPad](https://tailscale.com/docs/install/ios)

## Maintenance

The workflow in each repository shares its deployment concurrency group. Stop writes the planned maintenance marker before touching containers. It temporarily switches affected workloads with Docker's `always` restart policy to `unless-stopped`. Start restores their policy and clears the marker after readiness checks pass. Deployments and applicable direct operations respect the marker. Persistent services such as databases, storage, caches, and Ecommerce identity stay outside application actions. Core provides shared login and portal routes, so Core downtime can affect other applications. [Docker restart policies](https://docs.docker.com/engine/containers/start-containers-automatically/)

GitHub workflow conclusions and the latest telemetry sample are both visible. The local SQLite history includes the individual operator, target, reason, timestamp, and GitHub run. Workflows wait for the registered runner. A request that may already have reached GitHub is reconciled by its unique run name.

Platform targets include Grafana, the telemetry collector, the Finance gateway, and the OrbStack Docker engine. Docker restart requires an exclusive runner and verifies the containers that were running beforehand. An attempted Docker restart that cannot verify recovery leaves the global maintenance marker in place. After an administrator has verified Docker and the workloads independently, they can archive that marker from `~/.config/sourcepoint/operations/maintenance/docker.json` before resuming deployments. Use separate host access for Mac power or operating system recovery.
