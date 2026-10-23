#!/usr/bin/env bash
# Dedicated deploy VM only. No production credentials are installed on CI.
set -Eeuo pipefail
umask 077
[[ "$(cat /etc/vendora-runner-role)" == deploy && "$(id -u)" -ne 0 ]] || exit 1
test -n "${DEPLOY_HOST:-}" && test -n "${DEPLOY_USER:-}" && test -n "${DEPLOY_PORT:-}"
[[ "$DEPLOY_HOST" =~ ^[a-zA-Z0-9.-]+$ && "$DEPLOY_USER" =~ ^[a-zA-Z0-9_-]+$ ]]
[[ "$DEPLOY_PORT" =~ ^[0-9]+$ ]]
test -n "${SSH_KNOWN_HOSTS:-}" && test -n "${SSHPASS:-}"
temporary="$(mktemp -d "${RUNNER_TEMP:-/tmp}/vendora-ssh.XXXXXXXX")"
trap 'rm -rf -- "$temporary"' EXIT
printf '%s\n' "$SSH_KNOWN_HOSTS" > "$temporary/known_hosts"
chmod 600 "$temporary/known_hosts"
password_args=(-e)
options=(-p "$DEPLOY_PORT" -o StrictHostKeyChecking=yes
  -o "UserKnownHostsFile=$temporary/known_hosts" -o PubkeyAuthentication=no
  -o PreferredAuthentications=password,keyboard-interactive
  -o NumberOfPasswordPrompts=1 -o ConnectTimeout=20)
case "${1:-}" in
  check)
    sshpass "${password_args[@]}" ssh "${options[@]}" "$DEPLOY_USER@$DEPLOY_HOST" \
      'test -d /opt/vendora && test -w /opt/vendora && test -s /opt/vendora/.env'
    ;;
  sync)
    # rsync invokes a shell for its transport. All dynamic values are shell-quoted.
    printf -v transport '%q ' sshpass "${password_args[@]}" ssh "${options[@]}"
    rsync -az --delete --exclude='/.git/' --exclude='/.github/' --exclude='/.env' \
      --exclude='/data/' --exclude='/backups/' --exclude='/.venv/' \
      --exclude='/node_modules/' --exclude='/__pycache__/' \
      --exclude='/.pytest_cache/' --exclude='/.ruff_cache/' \
      -e "$transport" ./ "$DEPLOY_USER@$DEPLOY_HOST:/opt/vendora/"
    ;;
  restart)
    sshpass "${password_args[@]}" ssh "${options[@]}" "$DEPLOY_USER@$DEPLOY_HOST" \
      'if [ "$(id -u)" -eq 0 ]; then export VENDORA_ALLOW_ROOT_DEPLOY=true; fi; exec bash /opt/vendora/deploy/remote-deploy.sh'
    ;;
  *) echo 'Usage: deploy.sh check|sync|restart' >&2; exit 2 ;;
esac
