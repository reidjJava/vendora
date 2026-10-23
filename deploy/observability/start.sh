#!/usr/bin/env bash
# Explicit opt-in startup. Vendora application deployments never run this file.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

if [[ ! -f .env ]]; then
  echo "ERROR: missing server .env" >&2
  exit 1
fi
if ! grep -Eq '^GRAFANA_ADMIN_PASSWORD=.{16,}$' .env; then
  echo "ERROR: set a unique GRAFANA_ADMIN_PASSWORD (16+ chars) in .env" >&2
  exit 1
fi
if [[ ! -S /var/run/docker.sock ]]; then
  echo "ERROR: Docker socket unavailable" >&2
  exit 1
fi

# All five monitoring containers together allow up to 1376 MiB, in addition
# to the production app. Refuse startup before touching containers on tiny VPSes.
# Check both total host RAM and currently available RAM (including reclaimable
# cache). A configured swapfile is not a substitute for sufficient physical RAM.
mem_total_kb="$(awk '$1 == "MemTotal:" {print $2}' /proc/meminfo)"
mem_available_kb="$(awk '$1 == "MemAvailable:" {print $2}' /proc/meminfo)"
if [[ ! "$mem_total_kb" =~ ^[0-9]+$ ]] || [[ ! "$mem_available_kb" =~ ^[0-9]+$ ]]; then
  echo "ERROR: cannot determine available host RAM; refusing to start observability." >&2
  exit 1
fi
if (( mem_total_kb < 3 * 1024 * 1024 || mem_available_kb < 1536 * 1024 )); then
  printf 'ERROR: insufficient RAM for observability (total %s MiB, available %s MiB). Require at least 3072 MiB total and 1536 MiB available; use a separate monitoring host or increase VPS resources.\n' \
    "$((mem_total_kb / 1024))" "$((mem_available_kb / 1024))" >&2
  exit 1
fi

docker_root="$(docker info --format '{{.DockerRootDir}}')"
for dir in "$PWD" "$docker_root"; do
  free_kb="$(df -Pk "$dir" | awk 'NR == 2 {print $4}')"
  if [[ ! "$free_kb" =~ ^[0-9]+$ ]] || (( free_kb < 4 * 1024 * 1024 )); then
    echo "ERROR: less than 4 GiB free at $dir; do not start observability on a full VPS." >&2
    exit 1
  fi
done
compose=(docker compose --project-name vendora -f compose.yaml -f compose.observability.yaml --env-file .env)
"${compose[@]}" config --quiet
"${compose[@]}" up -d grafana loki alloy prometheus node-exporter
echo "Grafana is bound only to 127.0.0.1; open via SSH tunnel."
