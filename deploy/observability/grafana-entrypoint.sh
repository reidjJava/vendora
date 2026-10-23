#!/bin/sh
# The bot's .env remains authoritative after Grafana's first-run bootstrap.
set -eu

: "${GF_SECURITY_ADMIN_PASSWORD:?Set GRAFANA_ADMIN_PASSWORD in the bot .env}"

if [ -s "${GF_PATHS_DATA:-/var/lib/grafana}/grafana.db" ]; then
  # Run before the server starts, against the existing persistent SQLite database.
  # stdin keeps the password out of the CLI's arguments and startup output.
  printf '%s\n' "$GF_SECURITY_ADMIN_PASSWORD" |
    grafana cli --homepath "${GF_PATHS_HOME:-/usr/share/grafana}" \
      --config "${GF_PATHS_CONFIG:-/etc/grafana/grafana.ini}" \
      admin reset-admin-password --password-from-stdin >/dev/null
fi

exec /run.sh "$@"
