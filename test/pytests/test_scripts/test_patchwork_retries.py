from pathlib import Path
import sys
from unittest.mock import Mock, call

import pytest
import requests

sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts"))
import check_patch_checks
import create_patches_files
import riscv_patch_scope as scope


def reply(status, delay=None, data=b"[]"):
    response = requests.Response()
    response.status_code = status
    response._content = data
    if delay is not None:
        response.headers["Retry-After"] = delay
    return response


@pytest.fixture
def client(monkeypatch):
    get = Mock()
    sleep = Mock()
    monkeypatch.setattr(scope.requests, "get", get)
    monkeypatch.setattr(scope.time, "sleep", sleep)
    return get, sleep


def test_retry_same_poll_page_and_parameters(client):
    get, sleep = client
    get.side_effect = [reply(429, "39"), reply(503, "bad"), reply(200)]
    assert list(create_patches_files.window_patches("start", "end")) == []
    assert get.call_args_list == [get.call_args] * 3
    assert get.call_args.kwargs["params"]["since"] == "start"
    assert sleep.call_args_list == [call(39), call(10)]


def test_detail_honors_http_date(client, monkeypatch):
    get, sleep = client
    monkeypatch.setattr(scope.time, "time", lambda: 0)
    get.side_effect = [
        reply(429, "Thu, 01 Jan 1970 00:02:00 GMT"),
        reply(200, data=b'{"id":42}'),
    ]
    assert scope.patch_detail(42) == {"id": 42}
    sleep.assert_called_once_with(120)


@pytest.mark.parametrize("status,delay", [(403, None), (404, None), (429, "3600")])
def test_permanent_errors_and_long_limits_stop_discovery(client, status, delay):
    get, sleep = client
    get.return_value = reply(status, delay)
    with pytest.raises(requests.HTTPError):
        check_patch_checks.make_api_request("checks")
    sleep.assert_not_called()
    assert get.call_count == 1


def test_second_page_limit_cannot_advance_recovery(client, tmp_path, monkeypatch):
    get, sleep = client
    monkeypatch.setenv("PATCHWORK_CHECK_USERNAME", "rise-ci")
    monkeypatch.chdir(tmp_path)
    first = reply(200)
    first.headers["Link"] = '<https://example.org/page2>; rel="next"'
    get.side_effect = [first] + [reply(429)] * 4
    with pytest.raises(requests.HTTPError):
        check_patch_checks.get_patches("start", "end")
    assert get.call_count == 5
    assert sleep.call_args_list == [call(5), call(10), call(20)]
    assert not Path("patch_numbers_to_run.txt").exists()
