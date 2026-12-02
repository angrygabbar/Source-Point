#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

root="$HOME/Developer/Source-Point"
source_env="$root/.env"
finance_env="$HOME/Developer/SourcePoint_Finance/.env.production"
asset_env="$HOME/.config/sourcepoint/asset-management.env"
finance_url=https://finance.sourcepoint.in

finance_host=${finance_url#https://}
finance_ip=$(dig +time=2 +tries=1 @1.1.1.1 +short "$finance_host" A | awk '/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ {print; exit}')
[[ -n "$finance_ip" ]]
curl --fail --silent --show-error --max-time 15 --resolve "$finance_host:443:$finance_ip" \
  "$finance_url/auth/login" | grep -Fq 'Continue with SourcePoint'
test -r "$source_env" && test -r "$finance_env" && test -r "$asset_env"
old_image=$(docker inspect --format '{{.Config.Image}}' sourcepoint_app)
project=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' sourcepoint_app)
config_files=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' sourcepoint_app)
[[ "$project" == source-point && -n "$config_files" && -n "$old_image" ]]
IFS=, read -r -a current_files <<< "$config_files"
base=(docker compose --project-name "$project" --project-directory "$root" --env-file "$source_env")
original=("${base[@]}")
candidate=("${base[@]}")
for file in "${current_files[@]}"; do
  [[ "$file" == "$root/"* && -r "$file" ]]
  original+=(-f "$file")
  if [[ "$file" != "$root/finance-runtime/"* ]]; then
    candidate+=(-f "$file")
  fi
done

stage=$(mktemp -d "$RUNNER_TEMP/sourcepoint-finance.XXXXXX")
mkdir -p "$stage/build/blueprints" "$stage/build/templates"
cp app.py config.py "$stage/build/"
cp blueprints/finance_connect.py blueprints/finance_workspace.py blueprints/finance_operations.py blueprints/asset_management_module.py "$stage/build/blueprints/"
cp templates/layout.html "$stage/build/templates/"
cp "$source_env" "$stage/sourcepoint.env"

env_changed=0
started=0
restored=1
cleanup() {
  result=$?
  trap - EXIT
  if (( result != 0 && env_changed )); then
    cp "$stage/sourcepoint.env" "$source_env"
    if (( started )); then
      echo 'Restoring the previous SourcePoint web release.' >&2
      "${original[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web || restored=0
    fi
  fi
  if (( restored )); then
    rm -f -- "$stage/sourcepoint.env" "$stage/build/app.py" "$stage/build/config.py" "$stage/build/Dockerfile" \
      "$stage/build/blueprints/finance_connect.py" "$stage/build/blueprints/finance_workspace.py" "$stage/build/blueprints/finance_operations.py" "$stage/build/blueprints/asset_management_module.py" "$stage/build/templates/layout.html"
    rmdir "$stage/build/blueprints" "$stage/build/templates" "$stage/build" "$stage"
  fi
  exit "$result"
}
trap cleanup EXIT

new_image="source-point-web:finance-${GITHUB_SHA}"
cat > "$stage/build/Dockerfile" <<'DOCKERFILE'
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY app.py config.py /app/
COPY blueprints/finance_connect.py blueprints/finance_workspace.py blueprints/finance_operations.py blueprints/asset_management_module.py /app/blueprints/
COPY templates/layout.html /app/templates/
RUN python -m py_compile /app/app.py /app/config.py /app/blueprints/finance_connect.py /app/blueprints/finance_workspace.py /app/blueprints/finance_operations.py /app/blueprints/asset_management_module.py
DOCKERFILE
docker build --pull=false --build-arg "BASE_IMAGE=$old_image" --tag "$new_image" "$stage/build"

mkdir -p "$root/finance-runtime"
release_file="$root/finance-runtime/web-${GITHUB_SHA}.yml"
printf 'services:\n  web:\n    image: "%s"\n' "$new_image" > "$release_file"
candidate+=(-f "$release_file")

env_changed=1
python3 - "$source_env" "$finance_env" "$asset_env" <<'PY'
import os
import re
import sys
import tempfile
from pathlib import Path

source, finance, asset = map(Path, sys.argv[1:])
keys = ("FINANCE_PUBLIC_URL", "FINANCE_SSO_SECRET")
settings = dict(line.split("=", 1) for line in finance.read_text().splitlines()
                if line.partition("=")[0] in keys)
if (settings.get("FINANCE_PUBLIC_URL") != "https://finance.sourcepoint.in"
        or not re.fullmatch(r"[a-f0-9]{64}", settings.get("FINANCE_SSO_SECRET", ""))):
    raise SystemExit("The Finance production environment is incomplete.")

for line in asset.read_text().splitlines():
    if line.startswith("ASSET_MANAGEMENT_SSO_SECRET="):
        secret = line.partition("=")[2].strip().strip("\"'")
        break
else:
    raise SystemExit("Asset Management SSO secret is missing.")
if not re.fullmatch(r"[A-Za-z0-9_+/=-]{32,200}", secret):
    raise SystemExit("Asset Management SSO secret contains an unexpected value.")
settings.update(ASSET_MANAGEMENT_API_URL="http://asset-api:8000", ASSET_MANAGEMENT_SSO_SECRET=secret)
keys = list(settings)
pattern = re.compile(r"^\s*(?:export\s+)?(?:" + "|".join(keys) + r")\s*=")
lines = [line for line in source.read_text().splitlines(keepends=True) if not pattern.match(line)]
content = "".join(lines).rstrip("\r\n") + "\n"
content += "".join(f"{key}={settings[key]}\n" for key in keys)
with tempfile.NamedTemporaryFile(mode="w", dir=source.parent, delete=False, prefix=".finance-") as handle:
    handle.write(content)
os.replace(handle.name, source)
PY

"${candidate[@]}" config --quiet
started=1
"${candidate[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web

sourcepoint_health=$(curl --fail --silent --show-error --max-time 10 https://sourcepoint.in/health)
[[ -n "$sourcepoint_health" ]]
link=$(curl --fail --silent --show-error --max-time 10 --output /dev/null --write-out '%{redirect_url}' https://sourcepoint.in/finance)
[[ "$link" == "$finance_url/auth/sourcepoint" ]]
echo "SourcePoint web is healthy and opens the Finance single sign-on route."

asset_code=$(curl --silent --show-error --max-time 10 --output /dev/null --write-out '%{http_code}' https://sourcepoint.in/asset-management)
[[ "$asset_code" == 302 ]]
docker exec sourcepoint_app python -c 'import urllib.request; urllib.request.urlopen("http://asset-api:8000/ready",timeout=5)' >/dev/null
echo "The Asset Management gateway redirects to SourcePoint sign-in and its private upstream is healthy."
