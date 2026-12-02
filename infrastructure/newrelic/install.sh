#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

dir="$HOME/.config/sourcepoint/newrelic"
key="$HOME/.config/newrelic/license-key"
label=com.sourcepoint.newrelic-health
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"
test -s "$key"
mkdir -p "$dir/state" "$HOME/Library/LaunchAgents"
stage=$(mktemp -d "$dir/.release.XXXXXX")
trap 'rm -f "$stage/collect.py" "$stage/agent.plist"; rmdir "$stage"' EXIT
install -m 600 infrastructure/newrelic/collect.py "$stage/collect.py"
/usr/bin/python3 "$stage/collect.py" --state-dir "$dir/state" --license-file "$key" --validate
/usr/bin/python3 - "$dir" "$key" "$label" "$stage/agent.plist" <<'PY'
from pathlib import Path
import plistlib
import sys

directory, key, label, target = sys.argv[1:]
directory = Path(directory)
config = {
    "Label": label,
    "ProgramArguments": ["/usr/bin/python3", str(directory / "collect.py"),
                         "--state-dir", str(directory / "state"), "--license-file", key],
    "StartInterval": 120,
    "RunAtLoad": True,
    "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                             "LC_ALL": "C"},
    "StandardErrorPath": str(directory / "errors.log"),
}
Path(target).write_bytes(plistlib.dumps(config))
PY
plutil -lint "$stage/agent.plist"
launchctl bootout "$domain/$label" 2>/dev/null || true
install -m 600 "$stage/collect.py" "$dir/collect.py"
install -m 600 "$stage/agent.plist" "$plist"
launchctl bootstrap "$domain" "$plist"
launchctl print "$domain/$label" >/dev/null
echo "New Relic collector is enabled at two-minute intervals."
