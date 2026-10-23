#!/usr/bin/env bash
# Production deployment. Root operation requires an explicit opt-in.
set -Eeuo pipefail
umask 077

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ "$(id -u)" -eq 0 && "${VENDORA_ALLOW_ROOT_DEPLOY:-false}" != "true" ]]; then
  echo "ERROR: root deployment requires VENDORA_ALLOW_ROOT_DEPLOY=true." >&2
  exit 1
fi
if [[ ! -s .env ]]; then
  echo "ERROR: missing /opt/vendora/.env; initialize it once on the server." >&2
  exit 1
fi

compose=(docker compose --project-name vendora --file compose.yaml --env-file .env)
"${compose[@]}" config --quiet

# Stop the deployment before backup/build when Docker or backup filesystem is full.
disk_guard="$PWD/deploy/docker-disk-guard.sh"
bash "$disk_guard" preflight

# Reclaim build cache even when the backup, build, or healthcheck fails. Preserve
# the original exit status; never delete volumes, running containers or backups.
deployment_cleanup() {
  local status=$?
  local outcome=failure
  trap - EXIT
  if (( status == 0 )); then outcome=success; fi
  if ! bash "$disk_guard" cleanup "$outcome"; then
    echo 'ERROR: post-deployment disk cleanup/check failed.' >&2
    if (( status == 0 )); then status=1; fi
  fi
  exit "$status"
}
trap deployment_cleanup EXIT

# Never initialize PostgreSQL over an existing volume with an unknown owner.
container_id="$("${compose[@]}" ps -aq postgres)"
if [[ -n "$container_id" ]]; then
  if [[ "$(docker inspect -f '{{.State.Running}}' "$container_id")" != "true" ]]; then
    echo "ERROR: existing PostgreSQL container is stopped; back it up manually first." >&2
    exit 1
  fi
  # Container "running" does not mean SQL is available: recovery can loop
  # indefinitely when the filesystem is full.
  postgres_ready=false
  for attempt in {1..10}; do
    if recovery="$( "${compose[@]}" exec -T postgres \
      psql -U postgres -d playerok -Atqc 'SELECT pg_is_in_recovery()' 2>/dev/null)" \
      && [[ "$recovery" == f ]]; then
      postgres_ready=true
      break
    fi
    sleep 2
  done
  if [[ "$postgres_ready" != true ]]; then
    echo 'ERROR: PostgreSQL is not ready (or is recovering). No backup/build attempted.' >&2
    exit 1
  fi
  stamp="$(date -u +'%Y%m%d-%H%M%S')"
  mkdir -p data/backups
  backup_dir="$(mktemp -d "data/backups/${stamp}-XXXXXXXX")"
  echo 'Backing up current PostgreSQL and encrypted configuration...'
  if ! "${compose[@]}" exec -T postgres \
    pg_dump -U postgres -d playerok --format=custom > "$backup_dir/database.dump.part"; then
    rm -f -- "$backup_dir/database.dump.part"
    rmdir -- "$backup_dir" || true
    echo 'ERROR: PostgreSQL backup failed; running services were not stopped.' >&2
    exit 1
  fi
  [[ -s "$backup_dir/database.dump.part" ]] || { echo 'ERROR: empty database backup' >&2; exit 1; }
  docker exec -i "$container_id" pg_restore --list < "$backup_dir/database.dump.part" >/dev/null
  mv "$backup_dir/database.dump.part" "$backup_dir/database.dump"
  cp -p .env "$backup_dir/config.env"
  printf 'Backup complete: %s\n' "$(date -u --iso-8601=seconds)" > "$backup_dir/complete.txt"
  echo "Backup saved in $backup_dir (keep this directory private)."
elif docker volume inspect vendora_postgres-data >/dev/null 2>&1; then
  echo 'ERROR: PostgreSQL volume exists but its Vendora container is missing. Inspect before deploying.' >&2
  exit 1
fi

# Build replacement images while current services still process sales.
# Keep pip/build memory bounded on the production VPS with 1 GiB RAM.
for service in telegram playerok miniapp; do
  "${compose[@]}" build --pull "$service"
done
# Reclaim temporary build layers *before* stopping existing services.
bash "$disk_guard" post-build
"${compose[@]}" up -d --no-build postgres
# Never run two Playerok pollers on the same shop during a deployment.
"${compose[@]}" stop telegram playerok
"${compose[@]}" up -d --no-build telegram playerok miniapp
sleep 5
for service in postgres telegram playerok miniapp; do
  id="$("${compose[@]}" ps -q "$service")"
  if [[ -z "$id" || "$(docker inspect -f '{{.State.Running}}' "$id")" != 'true' ]]; then
    echo "ERROR: $service is not running; inspect docker compose logs on the server." >&2
    exit 1
  fi
done

# The Mini App may be running but not ready to serve HTTP yet.
miniapp_id="$("${compose[@]}" ps -q miniapp)"
ready=false
for attempt in {1..30}; do
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}missing{{end}}' "$miniapp_id")"
  if [[ "$health" == "healthy" ]]; then
    ready=true
    break
  fi
  if [[ "$health" == "unhealthy" ]]; then
    echo "ERROR: Mini App became unhealthy." >&2
    "${compose[@]}" logs --tail 50 miniapp >&2
    exit 1
  fi
  sleep 2
done
if [[ "$ready" != true ]]; then
  echo "ERROR: Mini App did not become healthy within 60 seconds." >&2
  "${compose[@]}" logs --tail 50 miniapp >&2
  exit 1
fi
published_endpoint="$("${compose[@]}" port miniapp 8080)"
if [[ "$published_endpoint" != 127.0.0.1:* ]]; then
  echo "ERROR: Mini App is not published on the expected local interface." >&2
  exit 1
fi
MINIAPP_PUBLISHED_PORT="${published_endpoint##*:}" python3 - <<'PYCHECK'
import json
import os
from urllib.request import urlopen

port = int(os.environ["MINIAPP_PUBLISHED_PORT"])
with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as response:
    payload = json.load(response)
    if response.status != 200 or payload.get("status") != "ok":
        raise SystemExit("Mini App health endpoint returned an unexpected response")
PYCHECK

"${compose[@]}" ps
# Successful deploy is not complete until the transient Docker layers are gone.
bash "$disk_guard" cleanup success
trap - EXIT
printf 'Vendora deployment finished.\n'
