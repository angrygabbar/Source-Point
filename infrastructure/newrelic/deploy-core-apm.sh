#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
export NEW_RELIC_APM_ENV_FILE="$HOME/.config/newrelic/apm.env"
test -r "$NEW_RELIC_APM_ENV_FILE"

root="$HOME/Developer/Source-Point"
runtime="$root/apm-runtime"
mkdir -p "$runtime"
stage=$(mktemp -d "$RUNNER_TEMP/sourcepoint-core-apm.XXXXXX")
original=(docker compose --project-name source-point --project-directory "$root" --env-file "$root/.env")
candidate=("${original[@]}")
old_image=$(docker inspect --format '{{.Config.Image}}' sourcepoint_app)
image="source-point-web:apm-$GITHUB_SHA"
IFS=, read -r -a files <<< "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' sourcepoint_app)"
test "${#files[@]}" -gt 0
for path in "${files[@]}"; do
  [[ "$path" == "$root/"* && -r "$path" ]]
  original+=(-f "$path")
  if [[ "$path" != "$runtime/"* ]]; then
    candidate+=(-f "$path")
  fi
done

started=0
cleanup() {
  local status=$?
  trap - EXIT
  if (( status && started )); then
    "${original[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web || true
  fi
  rm -rf -- "$stage"
  exit "$status"
}
trap cleanup EXIT

mkdir "$stage/wheels"
cp docker-entrypoint.sh "$stage/"
grep '^newrelic==' requirements.txt > "$stage/agent-requirements.txt"
download=(docker run --rm --entrypoint python --user "$(id -u):$(id -g)"
  --env HOME=/tmp --mount "type=bind,source=$stage,target=/stage" "$old_image")
"${download[@]}" -m pip download --only-binary=:all: --dest /stage/wheels -r /stage/agent-requirements.txt
cat > "$stage/Dockerfile" <<'DOCKERFILE'
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY --chmod=755 docker-entrypoint.sh /app/docker-entrypoint.sh
COPY agent-requirements.txt /tmp/agent-requirements.txt
RUN --mount=type=bind,source=wheels,target=/wheels \
    python -m pip install --no-index --find-links=/wheels -r /tmp/agent-requirements.txt \
    && python -c 'import newrelic.agent'
DOCKERFILE
docker build --pull=false --build-arg "BASE_IMAGE=$old_image" -t "$image" "$stage"

override="$runtime/core-$GITHUB_SHA.yml"
cat > "$override" <<YAML
services:
  web:
    image: "$image"
    env_file:
      - "$NEW_RELIC_APM_ENV_FILE"
    environment:
      NEW_RELIC_APP_NAME: SourcePoint-Web
      NEW_RELIC_LOG: stdout
      NEW_RELIC_LOG_LEVEL: warning
      NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED: "false"
YAML
candidate+=(-f "$override")
"${candidate[@]}" config --quiet
started=1
"${candidate[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web
curl --fail --silent --show-error --max-time 10 https://sourcepoint.in/health >/dev/null
docker exec sourcepoint_app python -c 'import os; assert os.environ.get("NEW_RELIC_LICENSE_KEY") and os.environ["NEW_RELIC_APP_NAME"] == "SourcePoint-Web"'
echo "SourcePoint Core is healthy with its New Relic agent configured."
