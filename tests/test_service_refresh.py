import subprocess

import pytest

from deploy import service_refresh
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


def test_push_diff_and_unknown_history_fail_safe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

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
        monkeypatch.setenv("DEPLOY_SHA", after)
        monkeypatch.setenv("DEPLOY_EVENT", event)
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setattr(service_refresh, "successful_release", lambda: before)
        service_refresh.main()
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
    # A docs-only push must include application changes from an earlier failed deploy.
    (tmp_path / "docs" / "status.md").write_text("another docs update\n")
    after_failed_deploy = commit()
    assert decision(initial, after_failed_deploy) == "refresh=true"
    assert decision("0" * 40, application) == "refresh=true"
    assert decision("", application) == "refresh=true"
    assert decision(docs, application, "workflow_dispatch") == "refresh=true"


@pytest.mark.parametrize("prior_deploy", ["skipped", "failure", "success"])
def test_release_baseline_requires_successful_production_job(monkeypatch, prior_deploy):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    def api(path):
        if "/workflows/" in path:
            return {
                "workflow_runs": [
                    {"id": 2, "event": "push", "head_sha": "b" * 40},
                    {"id": 1, "event": "workflow_dispatch", "head_sha": "a" * 40},
                ]
            }
        conclusion = prior_deploy if "/runs/2/" in path else "success"
        return {"jobs": [{"name": "Deploy to production", "conclusion": conclusion}]}

    monkeypatch.setattr(service_refresh, "github_get", api)
    expected = "b" if prior_deploy == "success" else "a"
    assert service_refresh.successful_release() == expected * 40


def test_api_failure_requires_full_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_SHA", "a" * 40)
    monkeypatch.setenv("DEPLOY_EVENT", "push")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))

    def unavailable():
        raise OSError("API unavailable")

    monkeypatch.setattr(service_refresh, "successful_release", unavailable)
    service_refresh.main()
    assert (tmp_path / "output").read_text().strip() == "refresh=true"
