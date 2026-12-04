from datetime import datetime, timezone
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import close_old_issues as closer


REPO = "riseproject-dev/gcc-precommit-ci"
API = f"https://api.github.com/repos/{REPO}"
PATCH = "https://patchwork.sourceware.org/api/1.3/patches/99/"


def report(number, **fields):
    return {
        "number": number,
        "title": "Patch Status 1-RISC-V-1",
        "state": "open",
        "body": f"Logs can be found in the associated Github Actions run: https://github.com/{REPO}/actions/runs/42\nPatch id: 99\n",
        "created_at": "2020-01-01T00:00:00Z",
        "updated_at": "2020-01-02T00:00:00Z",
        "comments": 0,
        "labels": [],
        "assignees": [],
        "locked": False,
        "user": {"login": closer.BOT},
        **fields,
    }


def response(data, next_url=None):
    return Mock(
        json=lambda: data, links={"next": {"url": next_url}} if next_url else {}
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_preview_and_apply_use_all_pages_and_preserve_human_tracking(
    monkeypatch, dry_run, capsys
):
    recent = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    calls = []
    closed = []

    def get(url, **kwargs):
        calls.append(url)
        if url == PATCH:
            assert "headers" not in kwargs
            return response({"state": "committed"})
        assert kwargs["headers"]["Authorization"] == "token credential"
        if url == API + "/issues":
            return response(
                [report(9, created_at=recent), report(8, pull_request={})],
                API + "/issues?page=2",
            )
        if url == API + "/issues?page=2":
            assert kwargs["params"] is None
            return response(
                [
                    report(7, assignees=[{"login": "owner"}]),
                    report(6, labels=[{"name": "new-regressions"}]),
                    report(5, comments=101),
                    report(4),
                    report(3),
                    report(2, title="Manual incident"),
                    report(1, body="Patch id: 99\nNo trusted run link"),
                ]
            )
        if url == API + "/actions/runs/42":
            return response({"status": "completed"})
        if url == API + "/issues/5/comments":
            return response([{"user": {"login": closer.BOT}}] * 100, url + "?page=2")
        if url == API + "/issues/5/comments?page=2":
            return response([{"user": {"login": "maintainer"}}])
        if url == API + "/issues/4":
            return response(report(4))
        if url == API + "/issues/3":
            return response(report(3, assignees=[{"login": "new-owner"}]))
        pytest.fail(url)

    monkeypatch.setattr(closer.reads, "get", get)
    monkeypatch.setattr(closer, "close_issue", lambda n, *args: closed.append(n))
    closer.archive_reports(REPO, "credential", dry_run=dry_run)
    assert "2 archive candidates" in capsys.readouterr().out
    assert closed == ([] if dry_run else [4])
    assert (
        calls.count(PATCH)
        == calls.count(API + "/actions/runs/42")
        == (1 if dry_run else 2)
    )
    assert (API + "/issues/4" in calls) == (not dry_run)


@pytest.mark.parametrize(
    "patch_state,run_state", [("accepted", "completed"), ("superseded", "in_progress")]
)
def test_keeps_nonterminal_patches_and_unfinished_runs(
    monkeypatch, patch_state, run_state
):
    monkeypatch.setattr(closer, "get_issues", lambda *args: [report(1)])
    monkeypatch.setattr(closer, "get_patch_state", lambda *args: patch_state)
    get = Mock(return_value=response({"status": run_state}))
    monkeypatch.setattr(closer.reads, "get", get)
    close = Mock()
    monkeypatch.setattr(closer, "close_issue", close)
    closer.archive_reports(REPO, "credential")
    assert get.call_count == (patch_state == "superseded")
    close.assert_not_called()


def test_failed_write_is_reported(monkeypatch):
    denied = response({"message": "forbidden"})
    denied.raise_for_status.side_effect = requests.HTTPError("403")
    monkeypatch.setattr(closer.requests, "patch", lambda *args, **kwargs: denied)
    with pytest.raises(requests.HTTPError, match="403"):
        closer.close_issue(1, "credential", REPO)


@pytest.mark.parametrize("missing", ["patch", "run"])
def test_deleted_source_is_kept_without_aborting(monkeypatch, missing):
    gone = response({})
    gone.status_code = 404
    gone.raise_for_status.side_effect = requests.HTTPError("404")
    monkeypatch.setattr(closer, "get_issues", lambda *args: [report(1)])
    monkeypatch.setattr(
        closer.reads,
        "get",
        lambda url, **kwargs: (
            gone
            if url != PATCH or missing == "patch"
            else response({"state": "superseded"})
        ),
    )
    close = Mock()
    monkeypatch.setattr(closer, "close_issue", close)
    closer.archive_reports(REPO, "credential")
    close.assert_not_called()
