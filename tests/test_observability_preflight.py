"""Exercise the monitoring memory gate without launching monitoring containers."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

START = Path(__file__).resolve().parents[1] / "deploy" / "observability" / "start.sh"
pytestmark = pytest.mark.skipif(
    os.name != "posix" or not Path("/var/run/docker.sock").is_socket(),
    reason="Startup preflight requires the Linux Docker socket prerequisite",
)


@pytest.mark.parametrize(
    "total_mib,available_mib,allowed",
    [
        (955, 300, False),
        (2048, 2048, False),
        (4096, 1024, False),
        (3072, 1536, True),
        (8192, 4096, True),
        (None, 4096, False),
    ],
)
def test_memory_gate_runs_before_docker_calls(tmp_path, total_mib, available_mib, allowed):
    project = tmp_path / "project"
    script = project / "deploy" / "observability" / "start.sh"
    script.parent.mkdir(parents=True)
    shutil.copyfile(START, script)
    (project / ".env").write_text("GRAFANA_ADMIN_PASSWORD=ci-only-test-password-123456789\n")
    binary = tmp_path / "bin"
    binary.mkdir()
    docker_root = tmp_path / "docker-root"
    docker_root.mkdir()
    log = tmp_path / "docker-calls"
    (binary / "awk").write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "if sys.argv[-1] == '/proc/meminfo':\n"
        "    key = 'MOCK_TOTAL' if 'MemTotal:' in sys.argv[1] else 'MOCK_AVAILABLE'\n"
        "    print(os.environ[key])\n"
        "else:\n"
        "    os.execv('/usr/bin/awk', ['/usr/bin/awk', *sys.argv[1:]])\n"
    )
    (binary / "docker").write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$*" >> "$MOCK_LOG"\n'
        'if [[ "$1" == info ]]; then printf \'%s\\n\' "$MOCK_DOCKER_ROOT"; fi\n'
    )
    (binary / "df").write_text(
        "#!/usr/bin/env bash\n"
        "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
        "printf 'mock 16000000 1 6291456 1%% /\\n'\n"
    )
    for executable in binary.iterdir():
        executable.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{binary}:{os.environ['PATH']}",
        "MOCK_LOG": str(log),
        "MOCK_DOCKER_ROOT": str(docker_root),
        "MOCK_TOTAL": str(total_mib * 1024) if total_mib is not None else "",
        "MOCK_AVAILABLE": str(available_mib * 1024),
    }
    result = subprocess.run(
        ["bash", str(script)], env=environment, capture_output=True, text=True, timeout=10
    )
    if allowed:
        assert result.returncode == 0, result.stderr
        assert "up -d grafana loki alloy prometheus node-exporter" in log.read_text()
    else:
        assert result.returncode != 0
        assert "RAM" in result.stderr
        assert not log.exists(), "Unsafe memory must block even Docker inspection/config calls"
