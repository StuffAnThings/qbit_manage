from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from requests.exceptions import JSONDecodeError

from modules.webhooks import Webhooks

STATS = dict.fromkeys(
    [
        "added",
        "deleted",
        "deleted_contents",
        "resumed",
        "rechecked",
        "categorized",
        "tagged",
        "rem_unreg",
        "tagged_tracker_error",
        "untagged_tracker_error",
        "orphaned",
        "tagged_noHL",
        "untagged_noHL",
        "updated_share_limits",
        "cleaned_share_limits",
        "recycle_emptied",
        "orphaned_emptied",
    ],
    0,
)


def _make(dry_run=False):
    config = SimpleNamespace(args={}, commands={"dry_run": dry_run})
    hooks = Webhooks(config, {"run_start": ["https://x"], "run_end": ["https://x"]})
    hooks._request = MagicMock()
    return hooks


def test_run_start_title_is_not_null():
    hooks = _make()
    hooks.start_time_hooks(datetime.now())
    payload = hooks._request.call_args[0][1]
    assert isinstance(payload["title"], str) and payload["title"]


def test_run_start_dry_run_title():
    hooks = _make(dry_run=True)
    hooks.start_time_hooks(datetime.now())
    assert "Dry-" in hooks._request.call_args[0][1]["title"]


def test_run_end_title_is_not_null():
    hooks = _make()
    now = datetime.now()
    hooks.end_time_hooks(now, now, "0:00:01", None, STATS, "done")
    payload = hooks._request.call_args[0][1]
    assert isinstance(payload["title"], str) and payload["title"]


@pytest.mark.parametrize("function,file_key", [("rem_orphaned", "orphaned_files"), ("cleanup_dirs", "files")])
@pytest.mark.parametrize("dry_run", [False, True])
def test_large_apprise_file_notifications_keep_summary(function, file_key, dry_run):
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    files = [f"/downloads/file-{i}.mkv" for i in range(11)]
    summary = f"{'Did not delete' if dry_run else 'Deleted'} 11 files (11 MB) from Orphaned Data."
    payload = {"function": function, "title": "Orphaned files", "body": "\n".join([*files, summary]), file_key: files}
    original = deepcopy(payload)

    hooks.request_and_check("apprise", payload)
    sent = config.post.call_args.kwargs["json"]
    assert summary in sent["body"]
    assert "logs" in sent["body"]
    assert files[0] not in sent["body"]
    assert file_key not in sent
    assert payload == original

    hooks.request_and_check("https://webhook.invalid", payload)
    assert config.post.call_args.kwargs["json"] == original


def test_apprise_summarizes_fewer_files_with_long_paths():
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    files = ["/downloads/" + "x" * 40000]
    payload = {"function": "rem_orphaned", "body": files[0] + "\nNot Deleting 1 Orphaned files", "orphaned_files": files}

    hooks.request_and_check("apprise", payload)

    sent = config.post.call_args.kwargs["json"]
    assert "Not Deleting 1 Orphaned files" in sent["body"]
    assert len(sent["body"]) < 32768


def test_small_apprise_file_notification_preserves_body():
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    payload = {"function": "cleanup_dirs", "body": "Deleted file.mkv\nDeleted 1 file", "files": ["file.mkv"]}

    hooks.request_and_check("apprise", payload)

    assert config.post.call_args.kwargs["json"]["body"] == payload["body"]
    assert "urls" not in payload


@pytest.mark.parametrize(
    "webhook,label", [("apprise", "Apprise"), ("notifiarr", "Notifiarr"), ("https://webhook.invalid/private", "Webhook")]
)
@pytest.mark.parametrize("error_type", ["status", "details", "invalid_json"])
def test_notification_errors_identify_service(monkeypatch, webhook, label, error_type):
    logger = MagicMock()
    monkeypatch.setattr("modules.webhooks.logger", logger)
    hooks = Webhooks(MagicMock(), {}, apprise=MagicMock(), notifiarr=MagicMock())
    response = MagicMock(status_code=424, reason="Failed Dependency")
    response.json.return_value = {"error": "One or more notifications could not be sent"}
    if error_type == "details":
        response.json.return_value = {"result": "error", "details": {"response": "service failed"}}
    elif error_type == "invalid_json":
        response.json.side_effect = JSONDecodeError("invalid", "", 0)
    hooks.request_and_check = MagicMock(return_value=response)

    hooks._request([webhook], {"body": "test"})

    message = logger.error.call_args.args[0]
    assert message.startswith(f"{label} Error: Unable to send notification")
    assert "https://webhook.invalid/private" not in message


@pytest.mark.parametrize("count", [1, 10])
def test_small_apprise_orphan_lists_keep_filenames(count):
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    files = [f"/downloads/file-{i}.mkv" for i in range(count)]
    body = "\n".join([*files, f"Moving {count} Orphaned files to /orphaned"])

    hooks.request_and_check("apprise", {"function": "rem_orphaned", "body": body, "orphaned_files": files})

    assert config.post.call_args.kwargs["json"]["body"] == body


def test_large_apprise_notification_for_other_function_keeps_payload():
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    payload = {"function": "category", "body": "x" * 40000, "files": ["test"] * 11}

    hooks.request_and_check("apprise", payload)

    assert config.post.call_args.kwargs["json"] == dict(payload, urls="test")


def test_apprise_caps_long_cleanup_summary():
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    summary = "Did not delete 11 files from " + "x" * 40000

    hooks.request_and_check("apprise", {"function": "cleanup_dirs", "body": summary, "files": ["test"] * 11})

    sent = config.post.call_args.kwargs["json"]["body"]
    assert sent.startswith("Did not delete 11 files from ")
    assert len(sent) == 32768
    assert "logs" in sent


@pytest.mark.parametrize("character", ["x", "界"])
@pytest.mark.parametrize("body_length", [32768, 32769])
def test_apprise_body_limit_counts_characters(character, body_length):
    config = MagicMock()
    config.post.return_value.status_code = 200
    hooks = Webhooks(config, {}, apprise=SimpleNamespace(api_url="https://apprise.invalid", notify_url="test"))
    summary = "Not Deleting 1 Orphaned files"
    filename = character * (body_length - len(summary) - 1)
    body = f"{filename}\n{summary}"

    hooks.request_and_check("apprise", {"function": "rem_orphaned", "body": body, "orphaned_files": [filename]})

    sent = config.post.call_args.kwargs["json"]["body"]
    if body_length == 32768:
        assert sent == body
    else:
        assert sent.startswith(summary)
        assert "logs" in sent
        assert filename not in sent
