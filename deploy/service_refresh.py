"""Decide whether a push changes running services; unknown inputs require refresh."""

import os
import re
import subprocess
from pathlib import Path


def requires_refresh(paths):
    safe_prefixes = ("docs/", "tests/", ".github/", "deploy/observability/")
    safe_files = {"README.md", "compose.observability.yaml", "deploy/service_refresh.py"}
    return any(path not in safe_files and not path.startswith(safe_prefixes) for path in paths)


def main():
    before, after = os.getenv("PREVIOUS_SHA", ""), os.getenv("DEPLOY_SHA", "")
    refresh = True
    if os.getenv("DEPLOY_EVENT") == "push" and all(
        re.fullmatch(r"[a-f0-9]{40}", value) for value in (before, after)
    ):
        result = subprocess.run(
            ["git", "diff", "--name-only", "--no-renames", "-z", before, after, "--"],
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            paths = result.stdout.decode("utf-8", errors="replace").split("\0")
            refresh = requires_refresh([path for path in paths if path])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"refresh={str(refresh).lower()}\n")
    print("Service refresh required:", refresh)


if __name__ == "__main__":
    main()
