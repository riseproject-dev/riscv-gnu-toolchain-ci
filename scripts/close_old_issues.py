import argparse
import os
import re
import time
from datetime import datetime, timedelta, timezone
from functools import cache

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


DEFAULT_PRECOMMIT_REPOSITORY = os.environ.get(
    "PRECOMMIT_REPOSITORY", "riseproject-dev/gcc-precommit-ci"
)
BOT = "github-actions[bot]"
PROTECTED_LABELS = {"new-regressions", "bisect", "staging"}
TERMINAL_STATES = {"committed", "superseded"}
TIMEOUT = 30
reads = requests.Session()
reads.mount(
    "https://",
    HTTPAdapter(
        max_retries=Retry(
            total=3,
            backoff_factor=1,
            allowed_methods={"GET"},
            status_forcelist=(429, 500, 502, 503, 504),
        )
    ),
)


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Archive finished Patch Status reports"
    )
    parser.add_argument("-token", default=os.environ.get("GH_TOKEN"))
    parser.add_argument("-repo", default=DEFAULT_PRECOMMIT_REPOSITORY)
    parser.add_argument(
        "--dry-run", action="store_true", help="List candidates without closing them"
    )
    args = parser.parse_args()
    if not args.token:
        parser.error("set GH_TOKEN or pass -token")
    return args


def headers(token):
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def pages(url, token, params):
    while url:
        response = reads.get(
            url, headers=headers(token), params=params, timeout=TIMEOUT
        )
        response.raise_for_status()
        yield from response.json()
        url = response.links.get("next", {}).get("url")
        params = None


def get_issues(token: str, repo: str = DEFAULT_PRECOMMIT_REPOSITORY):
    url = f"https://api.github.com/repos/{repo}/issues"
    return [
        issue
        for issue in pages(url, token, {"per_page": 100, "state": "open"})
        if "pull_request" not in issue
    ]


def get_patch_state(patch_id):
    response = reads.get(
        f"https://patchwork.sourceware.org/api/1.3/patches/{patch_id}/", timeout=TIMEOUT
    )
    if response.status_code in (404, 410):
        print(f"Patchwork patch {patch_id} is unavailable.")
        return None
    response.raise_for_status()
    return response.json()["state"]


def close_issue(
    issue_number: int, token: str, repo: str = DEFAULT_PRECOMMIT_REPOSITORY
):
    url = f"https://api.github.com/repos/{repo}/issues/{issue_number}"
    response = requests.patch(
        url, json={"state": "closed"}, headers=headers(token), timeout=TIMEOUT
    )
    response.raise_for_status()


def protected(issue):
    return (
        issue["locked"]
        or issue["assignees"]
        or any(label["name"] in PROTECTED_LABELS for label in issue["labels"])
    )


def archive_reports(repo, token, *, dry_run=False):
    api = f"https://api.github.com/repos/{repo}"
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    patch_state = cache(get_patch_state)

    @cache
    def finished(run_id):
        response = reads.get(
            f"{api}/actions/runs/{run_id}", headers=headers(token), timeout=TIMEOUT
        )
        if response.status_code in (404, 410):
            print(f"Actions run {run_id} is unavailable.")
            return False
        response.raise_for_status()
        return response.json()["status"] == "completed"

    # Finish enumerating every page before closing anything. Closing an issue
    # while iterating the open collection would move later page boundaries.
    issues = get_issues(token, repo)
    candidates = {}
    for issue in issues:
        if issue["user"]["login"] != BOT or not issue["title"].startswith(
            "Patch Status "
        ):
            continue
        created = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        if created > cutoff or protected(issue):
            continue
        body = issue["body"] or ""
        patch = re.search(r"^Patch id: ([0-9]+)\s*$", body, re.MULTILINE)
        run = re.search(
            rf"^Logs can be found in the associated Github Actions run: "
            rf"https://github\.com/{re.escape(repo)}/actions/runs/([0-9]+)\s*$",
            body,
            re.MULTILINE | re.IGNORECASE,
        )
        if not patch or not run:
            continue
        state = patch_state(patch[1])
        if state not in TERMINAL_STATES or not finished(run[1]):
            continue
        number = issue["number"]
        if issue["comments"] and any(
            (comment.get("user") or {}).get("login") != BOT
            for comment in pages(
                f"{api}/issues/{number}/comments", token, {"per_page": 100}
            )
        ):
            continue
        candidates[number] = (issue, patch[1], run[1])
        print(f"Candidate #{number}: Patchwork {patch[1]} is {state}.")

    print(f"Scanned {len(issues)} open issues; {len(candidates)} archive candidates.")
    if dry_run:
        return
    patch_state.cache_clear()
    finished.cache_clear()
    for number, (snapshot, patch_id, run_id) in candidates.items():
        response = reads.get(
            f"{api}/issues/{number}", headers=headers(token), timeout=TIMEOUT
        )
        response.raise_for_status()
        current = response.json()
        if (
            current["state"] != "open"
            or protected(current)
            or patch_state(patch_id) not in TERMINAL_STATES
            or not finished(run_id)
            or any(
                current[key] != snapshot[key]
                for key in ("updated_at", "comments", "body")
            )
        ):
            print(f"Kept #{number}: changed during the scan.")
            continue
        close_issue(number, token, repo)
        print(f"Closed #{number}.")
        # Pace writes when a nightly run catches up on a backlog.
        time.sleep(1)


def main():
    args = parse_arguments()
    archive_reports(args.repo, args.token, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
