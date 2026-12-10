"""A torrent removed from qBittorrent while a step is working through its list.

Each step must skip it without a notification or a write, and still process the next torrent.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tests.factories import FakeConfig
from tests.factories import FakeQbtManager
from tests.factories import FakeTorrent
from tests.factories import make_category
from tests.factories import make_group_config
from tests.factories import make_recheck
from tests.factories import make_remove_unregistered
from tests.factories import make_removed_torrent
from tests.factories import make_share_limits
from tests.factories import make_tag_nohardlinks
from tests.factories import make_tags


@pytest.fixture(autouse=True)
def quiet_logger(monkeypatch, fake_logger):
    # Patched by name: importing these at module level would bind the real logger before conftest can replace it.
    for module in ("qbittorrent", "core.category", "core.recheck", "core.tag_nohardlinks", "core.tags"):
        monkeypatch.setattr(f"modules.{module}.logger", fake_logger)


def pair(**kwargs):
    """A removed torrent followed by one that is still there."""
    return (
        make_removed_torrent(name="Removed", hash="hashremoved", **kwargs),
        FakeTorrent(name="Kept", hash="hashkept", **kwargs),
    )


def manager(torrents, **config):
    return FakeQbtManager(
        torrents=torrents,
        config=FakeConfig(**config),
        torrentinfo={t.name: {"Category": "", "msg": [], "status": [], "is_complete": True} for t in torrents},
    )


def assert_skipped_quietly(qbt, removed):
    assert qbt.config.notify_calls == []
    assert removed.calls == []


def test_tags_skips_removed_torrent():
    removed, kept = pair(private=True)
    qbt = manager([removed, kept])

    make_tags(qbt).tags()

    assert_skipped_quietly(qbt, removed)
    assert [name for name, _ in kept.calls] == ["add_tags"]


def test_category_skips_removed_torrent():
    removed, kept = pair()
    qbt = manager([removed, kept])
    # The save-path fallback notifies and edits the config, so the removed torrent must not reach it.
    qbt.get_category = MagicMock(return_value=["movies"])

    make_category(qbt).category()

    assert_skipped_quietly(qbt, removed)
    qbt.get_category.assert_called_once_with(kept.save_path)
    assert kept.category == "movies"


def test_category_change_skips_removed_torrent():
    removed, kept = pair(category="old")
    qbt = manager([removed, kept], cat_change={"old": "new"})

    make_category(qbt).change_categories()

    assert_skipped_quietly(qbt, removed)
    assert kept.category == "new"


def test_recheck_skips_removed_torrent():
    removed, kept = pair(state="pausedUP")
    qbt = manager([removed, kept])
    qbt.config.commands["recheck"] = True

    make_recheck(qbt).recheck()

    assert_skipped_quietly(qbt, removed)
    assert [name for name, _ in kept.calls] == ["resume"]


def test_tag_nohardlinks_skips_removed_torrent(monkeypatch):
    removed, kept = pair(category="tv")
    qbt = manager([removed, kept], nohardlinks={"tv": {}})
    checker = MagicMock()
    checker.return_value.nohardlink.return_value = True
    monkeypatch.setattr("modules.util.CheckHardLinks", checker)

    make_tag_nohardlinks(qbt).tag_nohardlinks()

    assert_skipped_quietly(qbt, removed)
    assert [name for name, _ in kept.calls] == ["add_tags"]


def test_share_limits_update_skips_removed_torrent():
    removed, kept = pair()
    qbt = manager([removed, kept])

    make_share_limits(qbt).update_share_limits_for_group("group", make_group_config(max_ratio=5.0), [removed, kept])

    assert_skipped_quietly(qbt, removed)
    assert kept.ratio_limit == 5.0


def test_share_limits_cleanup_skips_removed_torrent():
    removed, kept = pair()
    qbt = manager([removed, kept])
    share_limits = make_share_limits(qbt)
    share_limits.tdel_dict = {t.hash: {"torrent": t, "content_path": t.content_path, "body": []} for t in (removed, kept)}

    share_limits.cleanup_torrents_for_group("group", 1)

    assert_skipped_quietly(qbt, removed)
    assert [torrent for torrent, _ in qbt.tor_delete_recycle_calls] == [kept]


def test_untag_tracker_error_skips_removed_torrent():
    removed, kept = pair(tags="TrackerError")
    qbt = manager([removed, kept])

    make_remove_unregistered(qbt).remove_previous_errors()

    assert_skipped_quietly(qbt, removed)
    assert [name for name, _ in kept.calls] == ["remove_tags"]


def test_tracker_issues_skips_removed_torrent(monkeypatch):
    handler_logger = MagicMock()
    monkeypatch.setattr("modules.qbit_error_handler.logger", handler_logger)
    removed = make_removed_torrent(name="Removed", hash="hashremoved")
    qbt = manager([removed])

    make_remove_unregistered(qbt).process_torrent_issues()

    assert_skipped_quietly(qbt, removed)
    handler_logger.warning.assert_not_called()
