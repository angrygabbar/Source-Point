#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

root="$HOME/Developer/Source-Point"
runtime="$root/health-runtime"
base=(docker compose --project-name source-point --project-directory "$root" --env-file "$root/.env")
stage=$(mktemp -d "$RUNNER_TEMP/sourcepoint-health.XXXXXX")
mkdir -p "$stage/context/"{blueprints,services,templates/mail,tests} "$runtime"
cp blueprints/admin_core.py "$stage/context/blueprints/"
cp services/server_health.py "$stage/context/services/"
cp worker.py "$stage/context/"
cp templates/admin_health_check.html "$stage/context/templates/"
cp templates/mail/health_check_report.html "$stage/context/templates/mail/"
cp tests/test_server_health.py "$stage/context/tests/"

find_config() {
  local service="$1" path
  local -a files
  IFS=, read -r -a files <<< "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$service")"
  [[ "${#files[@]}" -gt 0 ]]
  original=("${base[@]}")
  candidate=("${base[@]}")
  for path in "${files[@]}"; do
    [[ "$path" == "$root/"* && -r "$path" ]]
    original+=(-f "$path")
    if [[ "$path" != "$runtime/"* ]]; then
      candidate+=(-f "$path")
    fi
  done
}

find_config sourcepoint_app
old_web=("${original[@]}")
web=("${candidate[@]}")
find_config source-point-worker-2
old_workers=("${original[@]}")
workers=("${candidate[@]}")

web_started=0
workers_started=0
finish() {
  local status=$?
  trap - EXIT
  if (( status && workers_started )); then
    COMPOSE_PARALLEL_LIMIT=1 "${old_workers[@]}" up -d --no-deps --no-build --pull never worker || true
  fi
  if (( status && web_started )); then
    "${old_web[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web || true
  fi
  rm -rf -- "$stage"
  exit "$status"
}
trap finish EXIT

cat > "$stage/context/Dockerfile" <<'DOCKERFILE'
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
COPY blueprints/admin_core.py /app/blueprints/
COPY services/server_health.py /app/services/
COPY worker.py /app/
COPY templates/admin_health_check.html /app/templates/
COPY templates/mail/health_check_report.html /app/templates/mail/
COPY tests/test_server_health.py /tmp/sourcepoint-health-tests/
WORKDIR /app
RUN python -m py_compile /app/blueprints/admin_core.py /app/services/server_health.py /app/worker.py \
    && python -m unittest discover -s /tmp/sourcepoint-health-tests -v \
    && rm -rf /tmp/sourcepoint-health-tests
DOCKERFILE
web_image="source-point-web:health-${GITHUB_SHA}"
worker_image="source-point-worker:health-${GITHUB_SHA}"
docker build --pull=false --build-arg "BASE_IMAGE=$(docker inspect --format '{{.Config.Image}}' sourcepoint_app)" \
  -t "$web_image" "$stage/context"
docker build --pull=false --build-arg "BASE_IMAGE=$(docker inspect --format '{{.Config.Image}}' source-point-worker-2)" \
  -t "$worker_image" "$stage/context"

release="$runtime/check-${GITHUB_SHA}.yml"
printf 'services:\n  web:\n    image: "%s"\n  worker:\n    image: "%s"\n' "$web_image" "$worker_image" > "$release"
web+=(-f "$release")
workers+=(-f "$release")
"${web[@]}" config --quiet
"${workers[@]}" config --quiet

web_started=1
"${web[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web
curl --fail --silent --show-error --max-time 10 https://sourcepoint.in/health >/dev/null
docker exec sourcepoint_app python -c '
from services.server_health import check_application
probe, alert = check_application()
assert probe.get("http_status") == 200, (probe, alert)
print("Web probe returned HTTP 200.")
'
workers_started=1
COMPOSE_PARALLEL_LIMIT=1 "${workers[@]}" up -d --no-deps --no-build --pull never worker
for name in source-point-worker-2 source-point-worker-3; do
  [[ "$(docker inspect --format '{{.Config.Image}}' "$name")" == "$worker_image" ]]
  docker exec "$name" python -c '
from services.server_health import check_application
probe, alert = check_application()
assert probe.get("http_status") == 200, (probe, alert)
print("Worker probe returned HTTP 200.")
'
done
docker exec -i source-point-worker-2 python - <<'PY'
from time import sleep
from app import app
from extensions import celery

with app.app_context():
    for _ in range(10):
        if len(celery.control.ping(timeout=3)) == 2:
            print("Both task workers respond.")
            break
        sleep(2)
    else:
        raise SystemExit("The task workers did not recover.")
PY
