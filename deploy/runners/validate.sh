#!/usr/bin/env bash
# Isolated application tests on the dedicated CI VM; never contacts Playerok.
set -Eeuo pipefail
[[ "$(id -u)" -ne 0 && "$(cat /etc/vendora-runner-role)" == ci ]] || exit 1
[[ ! -e .env ]] || { echo 'Refusing to test a checkout with runtime secrets.' >&2; exit 1; }
export PATH="$PWD/.venv/bin:$PATH"
project="vendora-ci-local-$(id -u)-$(date +%s)-$$"
cleanup() {
  local status=$?
  trap - EXIT
  docker compose -p "$project" -f compose.test.yaml down -v --remove-orphans || status=1
  exit "$status"
}
trap cleanup EXIT
python -m ruff check .
python -m ruff format --check .
for file in deploy/runners/*.sh deploy/remote-deploy.sh deploy/docker-disk-guard.sh deploy/observability/start.sh; do
  bash -n "$file"
done
POSTGRES_PASSWORD=test POSTGRES_APP_PASSWORD=test INVENTORY_KEY=test TELEGRAM_BOT_TOKEN=test \
  GRAFANA_ADMIN_PASSWORD=ci-only-not-a-production-password \
  docker compose -f compose.yaml -f compose.observability.yaml config --quiet
python -m json.tool deploy/observability/grafana/dashboards/vendora.json >/dev/null
for file in shopbot/miniapp/static/*.js; do node --check "$file"; done
npm install --no-save --package-lock=false playwright@1.56.1
npx playwright install chromium
timeout --signal=TERM --kill-after=5s 180s node --test --test-concurrency=1 tests/browser/*.test.cjs
TEST_POSTGRES_PORT="$(python - <<'PY'
import socket
with socket.socket() as connection:
    connection.bind(('127.0.0.1', 0))
    print(connection.getsockname()[1])
PY
)"
export TEST_POSTGRES_PORT
docker compose -p "$project" -f compose.test.yaml up -d --wait --wait-timeout 90
export TEST_DATABASE_URL="postgresql://shopbot:test-app-only@127.0.0.1:$TEST_POSTGRES_PORT/playerok"
python -m pytest -q
echo 'Standalone validation passed; no GitHub job or production operation was invoked.'
