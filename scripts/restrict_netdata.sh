#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

netdata_config=/opt/homebrew/etc/netdata/netdata.conf
[[ -f "$netdata_config" && -O "$netdata_config" && ! -L "$netdata_config" ]]
backup_dir="$HOME/.config/sourcepoint/netdata"
mkdir -p "$backup_dir"
backup=$(mktemp "$backup_dir/netdata.conf.XXXXXX")
cat "$netdata_config" > "$backup"

changed=$(python3 - "$netdata_config" <<'PY'
import os
import re
import sys
import tempfile
from pathlib import Path

path = Path(sys.argv[1])
original = path.read_text()
section = re.search(r"(?ms)^\[web\][^\n]*\n(.*?)(?=^\[|\Z)", original)
binding = "    bind to = 127.0.0.1\n"
if section:
    existing = section[1]
    updated, matches = re.subn(r"(?m)^\s*bind to\s*=[^\n]*\n?", binding, existing)
    result = original[:section.start(1)] + (updated if matches else binding + existing) + original[section.end(1):]
else:
    result = original.rstrip() + "\n\n[web]\n" + binding
if result == original:
    print("no")
else:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        output.write(result)
    os.chmod(output.name, path.stat().st_mode & 0o777)
    os.replace(output.name, path)
    print("yes")
PY
)
if [[ "$changed" == yes ]]; then
  rollback() {
    rc=$?
    if (( rc )); then
      cat "$backup" > "$netdata_config"
      brew services restart netdata || true
    fi
  }
  trap rollback EXIT
  brew services restart netdata
fi
for attempt in $(seq 1 20); do
  if curl --fail --silent --max-time 2 http://127.0.0.1:19999/api/v1/info >/dev/null; then
    sockets=$(lsof -nP -iTCP:19999 -sTCP:LISTEN -Fn | awk '/^n/{print}')
    if [[ "$sockets" == n127.0.0.1:19999 ]]; then
      echo 'Netdata is healthy and accepts connections only from server loopback.'
      exit 0
    fi
  fi
  sleep 2
done
echo 'Netdata did not return on loopback only.' >&2
exit 1
