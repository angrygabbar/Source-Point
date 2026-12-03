#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

root="$HOME/.config/sourcepoint/grafana"
launch="$HOME/Library/LaunchAgents"
domain="gui/$(id -u)"
grafana_label=com.sourcepoint.grafana
metrics_label=com.sourcepoint.victoriametrics
grafana_version=13.3.2
metrics_version=1.157.0
grafana="$root/versions/grafana-$grafana_version"
metrics="$root/versions/victoriametrics-$metrics_version"
release="$root/releases/$GITHUB_SHA"
mkdir -p "$root"/{versions,releases,state,logs} "$launch"
stage=$(mktemp -d "$root/.deploy.XXXXXX")
changed=0

stop_service() {
  local label="$1" pid
  pid=$(launchctl list | awk -v label="$label" '$3 == label && $1 ~ /^[0-9]+$/ {print $1}')
  launchctl bootout "$domain/$label" 2>/dev/null || true
  for attempt in {1..15}; do
    if ! launchctl print "$domain/$label" >/dev/null 2>&1 &&
        { [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; }; then
      return 0
    fi
    sleep 1
  done
  echo "The previous $label process did not stop." >&2
  return 1
}

start_service() {
  local label="$1"
  for attempt in {1..8}; do
    if launchctl bootstrap "$domain" "$launch/$label.plist"; then
      return 0
    fi
    sleep 2
  done
  return 1
}

cleanup() {
  local status=$?
  trap - EXIT
  if (( status && changed )); then
    for label in "$grafana_label" "$metrics_label"; do
      stop_service "$label" || true
    done
    for label in "$metrics_label" "$grafana_label"; do
      if [[ -f "$stage/$label.previous" ]]; then
        install -m 600 "$stage/$label.previous" "$launch/$label.plist"
        start_service "$label" || true
      else
        rm -f "$launch/$label.plist"
      fi
    done
  fi
  rm -rf -- "$stage"
  exit "$status"
}
trap cleanup EXIT

for service in "$grafana_label:3300" "$metrics_label:8428"; do
  label=${service%:*}
  port=${service##*:}
  if [[ -f "$launch/$label.plist" ]]; then
    cp "$launch/$label.plist" "$stage/$label.previous"
  elif lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null; then
    echo "Port $port already has a listener outside the SourcePoint Grafana deployment." >&2
    exit 1
  fi
done

download() {
  local url="$1" checksum="$2" archive="$3"
  curl --fail --silent --show-error --location --retry 2 --max-time 180 "$url" --output "$archive"
  printf '%s  %s\n' "$checksum" "$archive" | shasum -a 256 -c -
}

if [[ ! -x "$grafana/bin/grafana" ]]; then
  archive="grafana_${grafana_version}_44555861735_darwin_arm64.tar.gz"
  download "https://dl.grafana.com/grafana/release/$grafana_version/$archive" \
    2b049cca6ab20cb810026da011ed27427870401b12d217fda94230817a223deb "$stage/grafana.tgz"
  mkdir "$stage/grafana"
  tar -xzf "$stage/grafana.tgz" -C "$stage/grafana" --strip-components=1
  test -x "$stage/grafana/bin/grafana"
  mv "$stage/grafana" "$grafana"
fi
if [[ ! -x "$metrics/victoria-metrics-prod" ]]; then
  archive="victoria-metrics-darwin-arm64-v$metrics_version.tar.gz"
  download "https://github.com/VictoriaMetrics/VictoriaMetrics/releases/download/v$metrics_version/$archive" \
    60668b73d3869ee33973ffa0b22a9266dea4aed5299fe23b569ec68446543987 "$stage/metrics.tgz"
  mkdir "$stage/metrics"
  tar -xzf "$stage/metrics.tgz" -C "$stage/metrics" victoria-metrics-prod
  test -x "$stage/metrics/victoria-metrics-prod"
  mv "$stage/metrics" "$metrics"
fi

mkdir -p "$release/dashboards" "$release/provisioning"/{plugins,alerting} "$root/state"/{grafana,victoria}
for key in admin-password secret-key; do
  if [[ ! -s "$root/state/$key" ]]; then
    openssl rand -hex 32 > "$stage/$key"
    install -m 600 "$stage/$key" "$root/state/$key"
  fi
done
cp -R infrastructure/grafana/provisioning/. "$release/provisioning/"
/usr/bin/python3 infrastructure/grafana/dashboards.py "$release/dashboards"
mobile_host=""
if [[ "${SOURCEPOINT_ENABLE_GRAFANA_MOBILE:-0}" == 1 || -s "$root/state/mobile-origin" ]]; then
  mobile_host=$(/usr/bin/python3 infrastructure/grafana/mobile_access.py)
fi
/usr/bin/python3 - "$root" "$release" "$grafana" "$metrics" "$stage" "$grafana_label" "$metrics_label" "$mobile_host" <<'PY'
import plistlib
import sys
from pathlib import Path

root, release, grafana, metrics, stage = map(Path, sys.argv[1:6])
grafana_label, metrics_label, mobile_host = sys.argv[6:]
state, logs = root / "state", root / "logs"
settings = Path("infrastructure/grafana/grafana.ini").read_text().replace("@STATE@", str(state))
if mobile_host:
    from configparser import ConfigParser

    config = ConfigParser(interpolation=None)
    config.read_string(settings)
    config["server"]["domain"] = mobile_host
    config["server"]["root_url"] = f"https://{mobile_host}/"
    config["server"]["enforce_domain"] = "false"
    config["security"]["cookie_secure"] = "true"
    config["security"]["csrf_trusted_origins"] = f"{mobile_host} 127.0.0.1"
    config["auth.anonymous"]["enabled"] = "false"
    config["users"]["auto_assign_org_role"] = "Viewer"
    with (release / "grafana.ini").open("w") as file:
        config.write(file)
else:
    (release / "grafana.ini").write_text(settings)

def agent(label, arguments, environment):
    settings = {
        "Label": label, "ProgramArguments": list(map(str, arguments)),
        "KeepAlive": True, "RunAtLoad": True, "ThrottleInterval": 10,
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin", **environment},
        "StandardOutPath": str(logs / f"{label}.log"),
        "StandardErrorPath": str(logs / f"{label}.log"),
    }
    (stage / f"{label}.plist").write_bytes(plistlib.dumps(settings))

agent(metrics_label, [
    metrics / "victoria-metrics-prod", "-httpListenAddr=127.0.0.1:8428",
    f"-storageDataPath={state / 'victoria'}", "-retentionPeriod=30d",
    "-memory.allowedBytes=134217728", "-search.latencyOffset=5s",
    "-search.maxQueryDuration=15s", "-search.maxConcurrentRequests=12",
    "-storage.minFreeDiskSpaceBytes=5368709120",
], {"GOMEMLIMIT": "256MiB"})
agent(grafana_label, [
    grafana / "bin/grafana", "server", "--homepath", grafana,
    "--config", release / "grafana.ini",
], {
    "SOURCEPOINT_GRAFANA_DATA": str(state / "grafana"),
    "SOURCEPOINT_GRAFANA_LOGS": str(logs),
    "SOURCEPOINT_GRAFANA_PROVISIONING": str(release / "provisioning"),
    "SOURCEPOINT_GRAFANA_DASHBOARDS": str(release / "dashboards"),
    "GOMEMLIMIT": "512MiB",
})
PY

wait_for() {
  local url="$1"
  for attempt in {1..25}; do
    if curl --silent --fail --max-time 3 "$url" >/dev/null; then
      return
    fi
    sleep 2
  done
  echo "Service did not become ready at $url." >&2
  return 1
}

plutil -lint "$stage/$metrics_label.plist" "$stage/$grafana_label.plist"
changed=1
stop_service "$grafana_label"
stop_service "$metrics_label"
install -m 600 "$stage/$metrics_label.plist" "$launch/$metrics_label.plist"
start_service "$metrics_label"
wait_for http://127.0.0.1:8428/health
install -m 600 "$stage/$grafana_label.plist" "$launch/$grafana_label.plist"
start_service "$grafana_label"
wait_for http://127.0.0.1:3300/api/health
verify=(/usr/bin/python3 infrastructure/grafana/verify.py)
if [[ -n "$mobile_host" ]]; then
  # A rollback to anonymous access must never run after publishing the endpoint.
  changed=0
  /usr/bin/python3 infrastructure/grafana/mobile_access.py --enable "$root/state"
  verify+=(--viewer-password-file "$root/state/mobile-viewer-password")
else
  for uid in sourcepoint-command sourcepoint-fleet sourcepoint-capacity sourcepoint-app; do
    wait_for "http://127.0.0.1:3300/api/dashboards/uid/$uid"
  done
  changed=0
fi

touch "$root/collect-metrics"
bash infrastructure/newrelic/install.sh
"${verify[@]}"
