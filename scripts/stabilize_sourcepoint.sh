#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

root="$HOME/Developer/Source-Point"
runtime="$root/stability-runtime"
project=source-point
volume=source-point_redis_data
mkdir -p "$runtime"
install -m 600 infrastructure/sourcepoint-stability.override.yml "$runtime/compose.override.yml"
base=(docker compose --project-name "$project" --project-directory "$root" --env-file "$root/.env")
compose_files=()
checkout_config() {
  local service="$1" files file
  files=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$service")
  [[ -n "$files" ]]
  IFS=, read -r -a current <<< "$files"
  compose_files=()
  for file in "${current[@]}"; do
    [[ "$file" == "$root/"* && -r "$file" ]]
    if [[ "$file" != "$runtime/compose.override.yml" ]]; then
      compose_files+=(-f "$file")
    fi
  done
  compose_files+=(-f "$runtime/compose.override.yml")
  "${base[@]}" "${compose_files[@]}" config --quiet
}

# Each service uses its own recorded Compose files. Module stacks can share the
# project label, so recreating the whole project would touch unrelated services.
for container in sourcepoint_redis sourcepoint_db_dev source-point-worker-2 sourcepoint_app; do
  checkout_config "$container"
done
for container in sourcepoint_db_dev sourcepoint_app; do
  checkout_config "$container"
  "${base[@]}" "${compose_files[@]}" config --format json | python3 -c '
import json, sys
config = json.load(sys.stdin)
name = sys.argv[1]
service = config["services"]["db" if name.endswith("_dev") else "web"]
if len(service.get("ports", [])) != 1 or service["ports"][0].get("host_ip") != "127.0.0.1":
    raise SystemExit("Expected exactly one loopback binding.")
' "$container"
done

checkout_config sourcepoint_redis
redis_id=$(docker inspect --format '{{.Id}}' sourcepoint_redis)
redis_image=$(docker inspect --format '{{.Image}}' sourcepoint_redis)
redis_data=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' sourcepoint_redis)
if [[ "$redis_data" != "$volume" ]]; then
  [[ -z "$redis_data" ]]
  [[ "$(docker exec "$redis_id" redis-cli --raw CONFIG GET dir | tail -n1)" == /data ]]
  [[ "$(docker exec "$redis_id" redis-cli --raw CONFIG GET dbfilename | tail -n1)" == dump.rdb ]]
  [[ "$(docker exec "$redis_id" redis-cli --raw CONFIG GET appendonly | tail -n1)" == no ]]
  [[ "$(docker exec "$redis_id" redis-cli --raw PING)" == PONG ]]
  # Quiesce writes while copying the final snapshot. Keep an owner-only recovery copy.
  snapshot=$(mktemp -d "$runtime/redis-snapshot.XXXXXX")
  trap 'docker exec "$redis_id" redis-cli CLIENT UNPAUSE >/dev/null 2>&1 || true' EXIT
  [[ "$(docker exec "$redis_id" redis-cli --raw CLIENT PAUSE 120000 WRITE)" == OK ]]
  [[ "$(docker exec "$redis_id" redis-cli --raw SAVE)" == OK ]]
  docker cp "$redis_id:/data/dump.rdb" "$snapshot/dump.rdb"
  chmod 600 "$snapshot/dump.rdb"
  test -s "$snapshot/dump.rdb"
  docker volume create --label com.docker.compose.project="$project" \
    --label com.docker.compose.volume=sourcepoint_redis_data "$volume" >/dev/null
  docker run --rm -i --network none --mount "type=volume,source=$volume,target=/data" \
    --entrypoint sh "$redis_image" -ceu '
      umask 077
      trap "rm -f /data/migration.rdb" EXIT
      cat > /data/migration.rdb
      redis-check-rdb /data/migration.rdb >/dev/null
      chown redis:redis /data/migration.rdb
      mv /data/migration.rdb /data/dump.rdb
    ' < "$snapshot/dump.rdb"
fi
"${base[@]}" "${compose_files[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 redis
trap - EXIT
[[ "$(docker exec sourcepoint_redis redis-cli --raw PING)" == PONG ]]
[[ -z "$(docker port sourcepoint_redis)" ]]
[[ "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' sourcepoint_redis)" == "$volume" ]]
echo "Redis is healthy on the internal network and has a persistent data volume."

checkout_config sourcepoint_db_dev
"${base[@]}" "${compose_files[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 db
[[ "$(docker port sourcepoint_db_dev 5432/tcp)" == 127.0.0.1:5434 ]]

checkout_config sourcepoint_app
"${base[@]}" "${compose_files[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 web
[[ "$(docker port sourcepoint_app 5000/tcp)" == 127.0.0.1:5000 ]]
curl --fail --silent --show-error --max-time 10 https://sourcepoint.in/health >/dev/null

checkout_config source-point-worker-2
COMPOSE_PARALLEL_LIMIT=1 "${base[@]}" "${compose_files[@]}" up -d --no-deps --no-build --pull never worker
worker_id=$("${base[@]}" "${compose_files[@]}" ps -q worker | head -n1)
docker exec -i "$worker_id" python - <<'PY'
from time import sleep
from app import app
from extensions import celery

with app.app_context():
    for _ in range(12):
        if len(celery.control.ping(timeout=3)) == 2:
            print("Both SourcePoint task workers respond.")
            break
        sleep(2)
    else:
        raise SystemExit("The task worker pool did not recover.")
PY
