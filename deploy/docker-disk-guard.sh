#!/usr/bin/env bash
# Bound Docker cache growth on the small production VPS without touching volumes.
set -Eeuo pipefail

mode="${1:-}"
docker_root="$(docker info --format '{{.DockerRootDir}}')"
if [[ -z "$docker_root" || ! -d "$docker_root" ]]; then
  echo "ERROR: cannot locate Docker data directory; refusing deployment." >&2
  exit 1
fi

# 3 GiB for the backup and new images, 1 GiB even after building.
preflight_kib=$((3 * 1024 * 1024))
post_build_kib=$((1 * 1024 * 1024))

available_kib() {
  local available
  available="$(df -Pk "$1" | awk 'NR == 2 { print $4 }')"
  if [[ ! "$available" =~ ^[0-9]+$ ]]; then
    echo "ERROR: could not measure free space at $1." >&2
    return 1
  fi
  printf '%s\n' "$available"
}

check_space() {
  local needed_kib="$1" label="$2" available disk
  local enough=true
  # Backups and Docker may live on different filesystems. Check both.
  for disk in "$docker_root" "$PWD"; do
    available="$(available_kib "$disk")" || return 1
    printf 'Disk check (%s) path=%s free=%s MiB minimum=%s MiB\n' \
      "$label" "$disk" "$((available / 1024))" "$((needed_kib / 1024))"
    if (( available < needed_kib )); then
      enough=false
    fi
  done
  [[ "$enough" == true ]]
}

case "$mode" in
  preflight)
    if ! check_space "$preflight_kib" "before backup"; then
      echo 'Low disk space: pruning unused Docker build cache before deployment.'
      docker builder prune --all --force
      if ! check_space "$preflight_kib" "after safe cleanup"; then
        echo 'ERROR: insufficient free space. Existing services were not stopped.' >&2
        exit 1
      fi
    fi
    ;;
  post-build)
    # A completed build may leave many GiB of transient BuildKit layers.
    docker builder prune --all --force
    if ! check_space "$post_build_kib" "before stopping services"; then
      echo 'ERROR: insufficient free space before stopping services (after image build). Running services unchanged.' >&2
      exit 1
    fi
    ;;
  cleanup)
    # Never remove Docker volumes, containers, or the application's backups.
    docker builder prune --all --force
    if [[ "${2:-failure}" == success ]]; then
      # Keep only images actually referenced by containers on successful deploys.
      docker image prune --all --force
    fi
    # A final low-space warning must remain visible in deploy logs.
    if ! check_space "$post_build_kib" "after deployment"; then
      echo 'ERROR: free space remains critically low; increase the VPS disk.' >&2
      exit 1
    fi
    ;;
  *)
    echo 'Usage: docker-disk-guard.sh preflight|post-build|cleanup [success|failure]' >&2
    exit 2
    ;;
esac
