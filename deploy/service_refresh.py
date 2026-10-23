"""Decide whether a push changes running services; unknown inputs require refresh."""

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path


def requires_refresh(paths):
    safe_prefixes = ("docs/", "tests/", ".github/", "deploy/observability/")
    safe_files = {"README.md", "compose.observability.yaml", "deploy/service_refresh.py"}
    return any(path not in safe_files and not path.startswith(safe_prefixes) for path in paths)


def github_get(path):
    request = urllib.request.Request(
        "https://api.github.com" + path,
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "User-Agent": "Vendora-service-refresh",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def successful_release():
    repository = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository")
    prefix = f"/repos/{repository}/actions"
    runs = github_get(prefix + "/workflows/ci-cd.yml/runs?branch=main&status=success&per_page=20")[
        "workflow_runs"
    ]
    for run in runs:
        if run["event"] not in {"push", "workflow_dispatch"}:
            continue
        jobs = github_get(prefix + f"/runs/{run['id']}/jobs?per_page=100")["jobs"]
        if any(
            job["name"] == "Deploy to production" and job["conclusion"] == "success" for job in jobs
        ):
            return run["head_sha"]
    return ""


def main():
    after = os.getenv("DEPLOY_SHA", "")
    refresh = True
    if os.getenv("DEPLOY_EVENT") == "push" and re.fullmatch(r"[a-f0-9]{40}", after):
        try:
            before = successful_release()
            if re.fullmatch(r"[a-f0-9]{40}", before):
                ancestor = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", before, after],
                    capture_output=True,
                    check=False,
                )
                result = subprocess.run(
                    ["git", "diff", "--name-only", "--no-renames", "-z", before, after, "--"],
                    capture_output=True,
                    check=False,
                )
                if ancestor.returncode == result.returncode == 0:
                    paths = result.stdout.decode("utf-8", errors="replace").split("\0")
                    refresh = requires_refresh([path for path in paths if path])
        except (KeyError, ValueError, OSError, urllib.error.URLError):
            print("Cannot verify last successful deployment; using full service refresh.")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"refresh={str(refresh).lower()}\n")
    print("Service refresh required:", refresh)


if __name__ == "__main__":
    main()
