"""Read the successful push verdict for the exact public main commit."""

import json
import re
import sys
from urllib.request import Request, urlopen

REPO = "ArtemPak289/Job-Hunter"


def verified(sha: str) -> bool:
    if not re.fullmatch("[0-9a-f]{40}", sha):
        return False
    request = Request(
        f"https://api.github.com/repos/{REPO}/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha={sha}&per_page=1",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "JobHunter-VM"},
    )
    with urlopen(request, timeout=20) as response:
        runs = json.load(response)["workflow_runs"]
    if not runs:
        return False
    run = runs[0]
    return (
        run["head_sha"] == sha
        and run["head_branch"] == "main"
        and run["event"] == "push"
        and run["head_repository"]["full_name"] == REPO
        and run["status"] == "completed"
        and run["conclusion"] == "success"
    )


if __name__ == "__main__":
    print("ready" if verified(sys.argv[1]) else "waiting")
