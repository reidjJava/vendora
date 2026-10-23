"""Install a verified runner in a dedicated VM. Registration token arrives on stdin."""

import argparse
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("ci", "deploy"))
    parser.add_argument("--repository", default="reidjJava/vendora")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--release-metadata", type=Path)
    options = parser.parse_args()
    if os.geteuid() != 0 or Path("/opt/vendora/.env").exists():
        raise SystemExit("Use sudo on a dedicated runner VM, never on production")
    if Path("/etc/vendora-runner-role").read_text().strip() != options.role:
        raise SystemExit("Runner role mismatch")
    directory = Path("/home/actions/actions-runner")
    if (directory / ".runner").exists():
        raise SystemExit("Runner already registered; refusing to replace it")
    request = urllib.request.Request(
        "https://api.github.com/repos/actions/runner/releases/latest",
        headers={"User-Agent": "vendora-runner-bootstrap"},
    )
    if options.release_metadata:
        release = json.loads(options.release_metadata.read_text())
    else:
        with urllib.request.urlopen(request, timeout=30) as response:
            release = json.load(response)
    version = release["tag_name"].removeprefix("v")
    asset = next(
        a for a in release["assets"] if a["name"] == f"actions-runner-linux-x64-{version}.tar.gz"
    )
    expected = asset.get("digest", "").removeprefix("sha256:")
    if not re.fullmatch("[a-f0-9]{64}", expected):
        raise SystemExit("Runner release has no SHA256 digest; refusing installation")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vendora-runner-") as temporary:
        archive = Path(temporary) / asset["name"]
        urllib.request.urlretrieve(asset["browser_download_url"], archive)
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise SystemExit("Runner archive checksum mismatch")
        with tarfile.open(archive) as stream:
            stream.extractall(directory, filter="data")
    subprocess.run([str(directory / "bin/installdependencies.sh")], check=True)
    shutil.chown(directory, user="actions", group="actions")
    for root, directories, files in os.walk(directory):
        for name in [*directories, *files]:
            shutil.chown(Path(root) / name, user="actions", group="actions")
    if options.prepare_only:
        print(json.dumps({"role": options.role, "version": version, "registered": False}))
        return
    token = sys.stdin.read().strip()
    if not token or "\n" in token:
        raise SystemExit("Pass one registration token on stdin")
    account = pwd.getpwnam("actions")
    environment = {
        **os.environ,
        "HOME": account.pw_dir,
        "ACTIONS_RUNNER_INPUT_TOKEN": token,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    result = subprocess.run(
        [
            str(directory / "config.sh"),
            "--unattended",
            "--url",
            f"https://github.com/{options.repository}",
            "--name",
            f"vendora-{options.role}-01",
            "--labels",
            f"vendora-{options.role}",
            "--work",
            "_work",
        ],
        cwd=directory,
        env=environment,
        user="actions",
        group="actions",
        extra_groups=["docker"] if options.role == "ci" else [],
        text=True,
        capture_output=True,
    )
    token_free_output = (result.stdout + result.stderr).replace(token, "[redacted]")
    del environment["ACTIONS_RUNNER_INPUT_TOKEN"]
    del token
    print(token_free_output)
    result.check_returncode()
    subprocess.run([str(directory / "svc.sh"), "install", "actions"], cwd=directory, check=True)
    service = (directory / ".service").read_text().strip()
    override = Path("/etc/systemd/system") / (service + ".d")
    override.mkdir(exist_ok=True)
    (override / "restart.conf").write_text(
        "[Service]\nRestart=always\nRestartSec=10s\nKillMode=control-group\nTimeoutStopSec=300\n"
    )
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", service], check=True)
    subprocess.run(["systemctl", "is-active", service], check=True)
    print(json.dumps({"role": options.role, "version": version, "service": service}))


if __name__ == "__main__":
    main()
