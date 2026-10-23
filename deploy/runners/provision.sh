#!/usr/bin/env bash
# Run as administrator on a NEW dedicated Ubuntu 24.04 VM, never on production.
set -Eeuo pipefail
umask 022
role="${1:?Usage: provision.sh ci|deploy}"
[[ "$role" == ci || "$role" == deploy ]] || exit 2
[[ "$(id -u)" == 0 ]] || { echo 'Run using sudo.' >&2; exit 1; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || {
  echo 'This bootstrap supports Ubuntu 24.04 x64 only.' >&2; exit 1;
}
[[ "$(uname -m)" == x86_64 ]] || exit 1
if [[ -e /opt/vendora/.env ]]; then
  echo 'Refusing to provision a Vendora production host.' >&2; exit 1
fi
if [[ -e /etc/vendora-runner-role && "$(cat /etc/vendora-runner-role)" != "$role" ]]; then
  echo 'Refusing to mix CI and deployment roles on one machine.' >&2; exit 1
fi
printf '%s\n' "$role" > /etc/vendora-runner-role
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 update -qq
apt-get install -y -qq ca-certificates curl git openssh-client python3 python3-venv xz-utils
if ! id actions >/dev/null 2>&1; then useradd --create-home --shell /bin/bash actions; fi
install -d -m 755 /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=128M\nRuntimeMaxUse=32M\n' \
  > /etc/systemd/journald.conf.d/vendora-runner.conf
systemctl restart systemd-journald
if [[ "$role" == deploy ]]; then
  apt-get install -y -qq rsync sshpass
  if id -nG actions | tr ' ' '\n' | grep -qxE 'sudo|docker'; then
    echo 'Deploy runner must not belong to sudo/docker.' >&2; exit 1
  fi
  echo 'Deployment VM prerequisites ready.'
  exit 0
fi
apt-get install -y -qq python3.12 python3.12-venv
install -d -m 755 /etc/apt/keyrings
curl -fsSL --retry 3 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
printf '%s\n' \
  'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable' \
  > /etc/apt/sources.list.d/docker.list
apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
usermod -aG docker actions
install -d -m 755 /etc/docker
if [[ ! -e /etc/docker/daemon.json ]]; then
  printf '%s\n' '{"log-driver":"json-file","log-opts":{"max-size":"5m","max-file":"2"}}' \
    > /etc/docker/daemon.json
fi
systemctl enable --now docker
systemctl restart docker
# Official Node LTS archive; integrity is checked against the published digest.
python3 - <<'PY'
import hashlib, json, pathlib, subprocess, tempfile, urllib.request
with urllib.request.urlopen('https://nodejs.org/dist/index.json', timeout=30) as r:
    version = next(x['version'] for x in json.load(r) if x['version'].startswith('v24.') and x['lts'])
name = f'node-{version}-linux-x64.tar.xz'
base = f'https://nodejs.org/dist/{version}/'
with urllib.request.urlopen(base + 'SHASUMS256.txt', timeout=30) as r:
    expected = next(line.split()[0] for line in r.read().decode().splitlines() if line.split()[-1] == name)
with tempfile.TemporaryDirectory(prefix='vendora-node-') as temporary:
    archive = pathlib.Path(temporary) / name
    urllib.request.urlretrieve(base + name, archive)
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise SystemExit('Node archive checksum mismatch')
    pathlib.Path('/opt/node24').mkdir(exist_ok=True)
    subprocess.run(['tar', '-xJf', str(archive), '-C', '/opt/node24', '--strip-components=1'], check=True)
for program in ('node', 'npm', 'npx'):
    link = pathlib.Path('/usr/local/bin') / program
    if not link.exists():
        link.symlink_to(pathlib.Path('/opt/node24/bin') / program)
print('Installed official Node', version)
PY
# OS libraries are installed once by the administrator, never by workflow sudo.
npx --yes playwright@1.56.1 install-deps chromium
runuser -u actions -- sh -c 'cd "$HOME"; exec npx --yes playwright@1.56.1 install chromium'
install -d -m 755 /opt/vendora-runner
cat > /opt/vendora-runner/cleanup.sh <<'CLEANUP'
#!/usr/bin/env bash
set -Eeuo pipefail
[[ "$(cat /etc/vendora-runner-role)" == ci && ! -e /opt/vendora/.env ]] || exit 1
# Keep base images and all volumes; remove only old, unreferenced build data.
docker builder prune --force --filter 'until=168h' --keep-storage 2GB
docker image prune --force --filter 'until=168h'
find /home/actions/actions-runner/_diag -maxdepth 1 -type f -mtime +14 -delete 2>/dev/null || true
CLEANUP
chmod 755 /opt/vendora-runner/cleanup.sh
cat > /etc/systemd/system/vendora-runner-cleanup.service <<'UNIT'
[Unit]
Description=Bound stale Vendora CI cache and diagnostic logs
[Service]
Type=oneshot
User=actions
ExecStart=/opt/vendora-runner/cleanup.sh
UNIT
cat > /etc/systemd/system/vendora-runner-cleanup.timer <<'UNIT'
[Unit]
Description=Daily maintenance of the dedicated Vendora CI machine
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now vendora-runner-cleanup.timer
runuser -u actions -- docker info --format '{{.ServerVersion}}'
node --version
python3.12 --version
echo 'CI VM prerequisites ready.'
