"""Tests for modules.config.Config — pure validation logic.

Uses object.__new__ to bypass __init__ (which requires a real config file and
running qBittorrent instance) and exercises validate_required_sections() directly.
"""

from __future__ import annotations

import os
import time
from unittest.mock import MagicMock

import pytest

from modules.config import Config
from modules.util import Failed


def _make_config(data: dict) -> Config:
    """Construct a Config with minimal state, bypassing __init__."""
    cfg = object.__new__(Config)
    cfg.data = data
    cfg._notify_calls = []
    cfg.notify = lambda text, function=None, critical=True: cfg._notify_calls.append(text)
    return cfg


def _make_nohardlinks_config(nohardlinks) -> Config:
    cfg = _make_config({"nohardlinks": nohardlinks})
    cfg.commands = {"tag_nohardlinks": True}
    return cfg


class TestValidateRequiredSections:
    """validate_required_sections() requires at least one of cat or tracker."""

    def test_valid_cat_section_passes(self):
        """A non-empty 'cat' section satisfies the validator."""
        cfg = _make_config({"cat": {"Movies": "/data/movies"}})
        cfg.validate_required_sections()

    def test_valid_tracker_section_passes(self):
        """A non-empty 'tracker' section satisfies the validator."""
        cfg = _make_config({"tracker": {"tracker1.example": {"tag": ["t1"]}}})
        cfg.validate_required_sections()

    def test_both_sections_present_and_non_empty_passes(self):
        cfg = _make_config(
            {
                "cat": {"Movies": "/data/movies"},
                "tracker": {"tracker1.example": {"tag": ["t1"]}},
            }
        )
        cfg.validate_required_sections()

    def test_tracker_only_with_empty_cat_passes(self):
        """Tracker-only configs are valid when cat is empty (production default injection)."""
        cfg = _make_config(
            {
                "cat": {},
                "tracker": {"tracker1.example": {"tag": ["t1"]}},
            }
        )
        cfg.validate_required_sections()

    def test_cat_only_with_empty_tracker_passes(self):
        """Category-only configs are valid when tracker is empty (production default injection)."""
        cfg = _make_config(
            {
                "cat": {"Movies": "/data/movies"},
                "tracker": {},
            }
        )
        cfg.validate_required_sections()

    def test_both_sections_empty_raises(self):
        cfg = _make_config({"cat": {}, "tracker": {}})
        with pytest.raises(Failed, match="Both"):
            cfg.validate_required_sections()

    def test_both_sections_missing_raises(self):
        cfg = _make_config({})
        with pytest.raises(Failed, match="Both"):
            cfg.validate_required_sections()

    def test_notify_called_before_raise_when_both_empty(self):
        cfg = _make_config({"cat": {}, "tracker": {}})
        with pytest.raises(Failed):
            cfg.validate_required_sections()
        assert len(cfg._notify_calls) == 1
        assert "Both" in cfg._notify_calls[0]


class TestProcessConfigNohardlinks:
    def test_legacy_list_defaults_ignore_category_dir_to_false(self):
        cfg = _make_nohardlinks_config(["Movies"])

        cfg.process_config_nohardlinks()

        assert cfg.nohardlinks["Movies"]["ignore_category_dir"] is False

    @pytest.mark.parametrize("category_config", [None, {}])
    def test_empty_category_defaults_ignore_category_dir_to_false(self, category_config):
        cfg = _make_nohardlinks_config({"Movies": category_config})

        cfg.process_config_nohardlinks()

        assert cfg.nohardlinks["Movies"]["ignore_category_dir"] is False

    def test_explicit_ignore_category_dir_is_preserved(self):
        cfg = _make_nohardlinks_config({"Movies": {"ignore_category_dir": True}})

        cfg.process_config_nohardlinks()

        assert cfg.nohardlinks["Movies"]["ignore_category_dir"] is True

    def test_legacy_list_of_objects_preserves_ignore_category_dir(self):
        cfg = _make_nohardlinks_config([{"Movies": {"ignore_category_dir": True}}])

        cfg.process_config_nohardlinks()

        assert cfg.nohardlinks["Movies"]["ignore_category_dir"] is True

    def test_non_boolean_ignore_category_dir_is_rejected(self):
        cfg = _make_nohardlinks_config({"Movies": {"ignore_category_dir": "true"}})

        with pytest.raises(Failed, match="ignore_category_dir must be a boolean type"):
            cfg.process_config_nohardlinks()


@pytest.mark.parametrize("location", ["Recycle Bin", "Orphaned Data"])
def test_cleanup_notification_lists_only_eligible_files_once(tmp_path, monkeypatch, location):
    root = tmp_path / "cleanup"
    nested = root / "nested"
    nested.mkdir(parents=True)
    eligible = [root / "old-root.mkv", nested / "old-nested.mkv"]
    excluded = [root / "new-root.mkv", nested / "new-nested.mkv"]
    for path in [*eligible, *excluded]:
        path.write_text("test")
    now = time.time()
    for path in eligible:
        os.utime(path, (now - 2 * 86400, now - 2 * 86400))
    for path in excluded:
        os.utime(path, (now, now))
    logger = MagicMock()
    logger.print_line.side_effect = lambda text, *args, **kwargs: [str(text)]
    logger.separator.side_effect = lambda text, *args, **kwargs: [str(text)]
    monkeypatch.setattr("modules.config.logger", logger)
    cfg = _make_config({})
    cfg.commands = {"skip_cleanup": False, "rem_orphaned": True}
    cfg.recyclebin = {"enabled": True, "empty_after_x_days": 1, "split_by_category": False}
    cfg.orphaned = {"empty_after_x_days": 1}
    cfg.recycle_dir = cfg.orphaned_dir = str(root)
    cfg.dry_run = True
    cfg.loglevel = "DRYRUN"
    cfg.send_notifications = MagicMock()

    assert cfg.cleanup_dirs(location) == len(eligible)

    cfg.send_notifications.assert_called_once()
    payload = cfg.send_notifications.call_args.args[0]
    assert sorted(payload["files"]) == sorted(path.name for path in eligible)
    assert "Did not delete 2 files" in payload["body"]
    assert all(path.exists() for path in [*eligible, *excluded])
