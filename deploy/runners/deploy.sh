#!/usr/bin/env bash
# Dedicated deploy VM only. No production credentials are installed on CI.
set -Eeuo pipefail
umask 077
[[ "$(cat /etc/vendora-runner-role)" == deploy && "$(id -u)" -ne 0 ]] || exit 1
test -n "${DEPLOY_HOST:-}" && test -n "${DEPLOY_USER:-}" && test -n "${DEPLOY_PORT:-}"
[[ "$DEPLOY_HOST" =~ ^[a-zA-Z0-9.-]+$ && "$DEPLOY_USER" =~ ^[a-zA-Z0-9_-]+$ ]]
[[ "$DEPLOY_PORT" =~ ^[0-9]+$ ]]
identity="${VENDORA_DEPLOY_IDENTITY_FILE:-$HOME/.ssh/vendora-deploy}"
known_hosts="${VENDORA_DEPLOY_KNOWN_HOSTS_FILE:-$HOME/.ssh/vendora-known-hosts}"
for private_file in "$identity" "$known_hosts"; do
  [[ -f "$private_file" && -r "$private_file" && ! -L "$private_file" ]] || {
    echo 'Missing private deploy identity or pinned host file on deploy VM.' >&2; exit 1;
  }
  [[ "$(stat -c '%u:%a' "$private_file")" == "$(id -u):600" ]] || {
    echo 'Deploy SSH files must belong to the runner user with mode 600.' >&2; exit 1;
  }
done
options=(-p "$DEPLOY_PORT" -o StrictHostKeyChecking=yes
  -i "$identity" -o "UserKnownHostsFile=$known_hosts" -o IdentitiesOnly=yes
  -o BatchMode=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no
  -o PreferredAuthentications=publickey -o ConnectTimeout=20)
case "${1:-}" in
  check)
    ssh "${options[@]}" "$DEPLOY_USER@$DEPLOY_HOST" \
      'test -d /opt/vendora && test -w /opt/vendora && test -s /opt/vendora/.env'
    ;;
  sync)
    # rsync invokes a shell for its transport. All dynamic values are shell-quoted.
    printf -v transport '%q ' ssh "${options[@]}"
    rsync -az --delete --exclude='/.git/' --exclude='/.github/' --exclude='/.env' \
      --exclude='/data/' --exclude='/backups/' --exclude='/.venv/' \
      --exclude='/node_modules/' --exclude='/__pycache__/' \
      --exclude='/.pytest_cache/' --exclude='/.ruff_cache/' \
      -e "$transport" ./ "$DEPLOY_USER@$DEPLOY_HOST:/opt/vendora/"
    ;;
  restart)
    ssh "${options[@]}" "$DEPLOY_USER@$DEPLOY_HOST" \
      'if [ "$(id -u)" -eq 0 ]; then export VENDORA_ALLOW_ROOT_DEPLOY=true; fi; exec bash /opt/vendora/deploy/remote-deploy.sh'
    ;;
  *) echo 'Usage: deploy.sh check|sync|restart' >&2; exit 2 ;;
esac
