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

# Never initialize PostgreSQL over an existing volume with an unknown owner.
container_id="$("${compose[@]}" ps -aq postgres)"
if [[ -n "$container_id" ]]; then
  if [[ "$(docker inspect -f '{{.State.Running}}' "$container_id")" != "true" ]]; then
    echo "ERROR: existing PostgreSQL container is stopped; back it up manually first." >&2
    exit 1
  fi
  stamp="$(date -u +'%Y%m%d-%H%M%S')"
  mkdir -p data/backups
  backup_dir="$(mktemp -d "data/backups/${stamp}-XXXXXXXX")"
  echo 'Backing up current PostgreSQL and encrypted configuration...'
  "${compose[@]}" exec -T postgres pg_dump -U postgres -d playerok --format=custom > "$backup_dir/database.dump.part"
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
"${compose[@]}" build --pull telegram playerok miniapp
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
"${compose[@]}" ps
printf 'Vendora deployment finished.\n'
