import os
import subprocess
import sys
from pathlib import Path

import pytest

from deploy.service_refresh import requires_refresh


@pytest.mark.parametrize(
    "paths,expected",
    [
        (["docs/DEPLOYMENT.md", "tests/test_new.py"], False),
        (["compose.observability.yaml", "deploy/observability/start.sh"], False),
        ([".github/workflows/ci-cd.yml", "deploy/service_refresh.py"], False),
        (["shopbot/playerok/service.py", "docs/README.md"], True),
        (["requirements/runtime.txt"], True),
        (["compose.yaml"], True),
        (["Dockerfile"], True),
        (["deploy/remote-deploy.sh"], True),
        (["unexpected-file"], True),
    ],
)
def test_service_changes_require_refresh(paths, expected):
    assert requires_refresh(paths) is expected


def test_push_diff_and_unknown_history_fail_safe(tmp_path):
    script = Path(__file__).resolve().parents[1] / "deploy" / "service_refresh.py"

    def git(*arguments):
        return subprocess.run(
            ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *arguments],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def commit():
        git("add", ".")
        git("commit", "-qm", "test fixture")
        return git("rev-parse", "HEAD")

    def decision(before, after, event="push"):
        output = tmp_path / ".git" / "decision-output"
        output.write_text("")
        subprocess.run(
            [sys.executable, str(script)],
            cwd=tmp_path,
            env={
                **os.environ,
                "PREVIOUS_SHA": before,
                "DEPLOY_SHA": after,
                "DEPLOY_EVENT": event,
                "GITHUB_OUTPUT": str(output),
            },
            check=True,
            capture_output=True,
        )
        return output.read_text().strip()

    git("init", "-q")
    (tmp_path / "application.py").write_text("original\n")
    initial = commit()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "status.md").write_text("operational\n")
    docs = commit()
    assert decision(initial, docs) == "refresh=false"
    (tmp_path / "application.py").write_text("updated\n")
    application = commit()
    assert decision(docs, application) == "refresh=true"
    (tmp_path / "application.py").rename(tmp_path / "docs" / "application.py")
    moved = commit()
    assert decision(application, moved) == "refresh=true"
    assert decision("0" * 40, application) == "refresh=true"
    assert decision(docs, application, "workflow_dispatch") == "refresh=true"
