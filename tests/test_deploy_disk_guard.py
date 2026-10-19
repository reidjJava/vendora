"""Safety tests for production disk protection. No Docker daemon is used."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "deploy" / "docker-disk-guard.sh"
DEPLOY = ROOT / "deploy" / "remote-deploy.sh"


@pytest.fixture
def mock_host(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    root = tmp_path / "docker-data"
    root.mkdir()
    (bindir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$MOCK_LOG"\n'
        'if [[ "$1" == info ]]; then echo "$MOCK_DOCKER_ROOT"; fi\n'
        'if [[ "$1" == builder && "$2" == prune ]]; then touch "$MOCK_PRUNED"; fi\n',
        encoding="utf-8",
    )
    (bindir / "df").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ -f "$MOCK_PRUNED" ]]; then free="$MOCK_FREE_AFTER"; '
        'else free="$MOCK_FREE_BEFORE"; fi\n'
        'printf "Filesystem 1024-blocks Used Available Capacity Mounted on\\n"\n'
        'printf "mock 16000000 1 %s 1%% /\\n" "$free"\n',
        encoding="utf-8",
    )
    for executable in bindir.iterdir():
        executable.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{bindir}:{env['PATH']}",
        MOCK_DOCKER_ROOT=str(root),
        MOCK_LOG=str(tmp_path / "commands.log"),
        MOCK_PRUNED=str(tmp_path / "pruned"),
        MOCK_FREE_BEFORE=str(5 * 1024 * 1024),
        MOCK_FREE_AFTER=str(5 * 1024 * 1024),
    )
    return tmp_path, env


def run_guard(mock_host, mode, before, after, *args):
    directory, env = mock_host
    env = {**env, "MOCK_FREE_BEFORE": str(before), "MOCK_FREE_AFTER": str(after)}
    result = subprocess.run(
        ["bash", str(GUARD), mode, *args],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    commands = (directory / "commands.log").read_text()
    return result, commands


GIB = 1024 * 1024


def test_scripts_are_valid_bash():
    for path in (GUARD, DEPLOY):
        subprocess.run(["bash", "-n", str(path)], check=True)


def test_preflight_keeps_cache_when_space_is_healthy(mock_host):
    result, commands = run_guard(mock_host, "preflight", 5 * GIB, 5 * GIB)
    assert result.returncode == 0
    assert "builder prune" not in commands


def test_preflight_cleans_unused_build_cache_before_backup(mock_host):
    result, commands = run_guard(mock_host, "preflight", 500000, 5 * GIB)
    assert result.returncode == 0
    assert "builder prune --all --force" in commands
    assert "image prune" not in commands


def test_preflight_refuses_deployment_when_disk_still_full(mock_host):
    result, commands = run_guard(mock_host, "preflight", 500000, 500000)
    assert result.returncode != 0
    assert "insufficient free space" in result.stderr
    assert "builder prune" in commands


def test_post_build_requires_reserve_even_after_cache_cleanup(mock_host):
    result, commands = run_guard(mock_host, "post-build", 500000, 500000)
    assert result.returncode != 0
    assert "before stopping services" in result.stderr
    assert "builder prune" in commands


@pytest.mark.parametrize("outcome,expected_image_prune", [("success", True), ("failure", False)])
def test_cleanup_retains_running_containers_and_never_prunes_volumes(
    mock_host, outcome, expected_image_prune
):
    result, commands = run_guard(mock_host, "cleanup", 5 * GIB, 5 * GIB, outcome)
    assert result.returncode == 0
    assert "builder prune --all --force" in commands
    assert ("image prune --all --force" in commands) == expected_image_prune
    assert "volume" not in commands
    assert "container" not in commands


def test_deploy_refuses_low_disk_before_backup_and_stops():
    script = DEPLOY.read_text(encoding="utf-8")
    assert script.index('bash "$disk_guard" preflight') < script.index("pg_dump")
    assert script.index('bash "$disk_guard" post-build') < script.index("stop telegram playerok")
    assert "trap deployment_cleanup EXIT" in script
    assert "SELECT pg_is_in_recovery()" in script
