"""Tests for RemoveUnregistered module.

Tests cover:
- check_for_unregistered_torrents_in_bhd() — BHD-specific detection
- is_within_grace() — grace period bypass logic
- check_max_limit_and_delete() — deletion rate limiting
- remove_previous_errors() — untag recovery
- Tracker status detection (WORKING, NOT_WORKING, UNREGISTERED, TRACKER_DOWN)
- Dry-run suppression
- Cross-seed safety (don't delete content when sibling torrent exists)
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from qbittorrentapi import APIConnectionError

from modules.core.remove_unregistered import BHD_TRACKER_DOMAIN
from modules.qbittorrent import Qbt
from modules.util import TorrentMessages
from modules.util import list_in_text
from tests.factories import FakeConfig
from tests.factories import FakeQbtManager
from tests.factories import FakeTorrent
from tests.factories import _Tracker
from tests.factories import make_remove_unregistered

# Tracker URLs used by tests. Generic .example domains for the non-special
# tracker path. The BHD-specific path requires the literal domain that
# production matches against — imported by symbol so this test file never
# spells out the real tracker name in source.
_GENERIC_TRACKER_URL = "http://tracker1.example/announce"
_BHD_TRACKER_URL = f"http://{BHD_TRACKER_DOMAIN}/announce"


def _make_qbt(torrents=None, config=None, torrentinfo=None):
    """Helper to construct FakeQbtManager for remove_unregistered tests."""
    cfg = config or FakeConfig()
    return FakeQbtManager(torrents=torrents or [], config=cfg, torrentinfo=torrentinfo or {})


def _calls_of(torrent, name):
    """Extract all calls of a given name from torrent.calls."""
    return [c for c in torrent.calls if c[0] == name]


# ── is_within_grace ──────────────────────────────────────────────────────────


def test_is_within_grace_when_grace_disabled():
    """Grace is disabled (0 or None), should return (False, 0.0)."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    t = FakeTorrent(added_on=int(time.time()) - 100)
    is_grace, age = ru.is_within_grace(t)
    assert is_grace is False
    assert age == 0.0


def test_is_within_grace_when_torrent_within_window():
    """Torrent added recently (< grace window), should return (True, age_minutes)."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 60})
    qbt = _make_qbt(config=cfg)
    ru = make_remove_unregistered(qbt)
    # Torrent added 30 minutes ago
    added_on = int(time.time()) - 30 * 60
    t = FakeTorrent(added_on=added_on)
    is_grace, age = ru.is_within_grace(t)
    assert is_grace is True
    assert 29 < age < 31


def test_is_within_grace_when_torrent_outside_window():
    """Torrent older than grace window, should return (False, age_minutes)."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 30})
    qbt = _make_qbt(config=cfg)
    ru = make_remove_unregistered(qbt)
    # Torrent added 60 minutes ago
    added_on = int(time.time()) - 60 * 60
    t = FakeTorrent(added_on=added_on)
    is_grace, age = ru.is_within_grace(t)
    assert is_grace is False
    assert 59 < age < 61


def test_is_within_grace_no_added_on_field():
    """Torrent has no added_on attribute, should return (False, 0.0)."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    t = FakeTorrent()
    delattr(t, "added_on")
    is_grace, age = ru.is_within_grace(t)
    assert is_grace is False
    assert age == 0.0


def test_is_within_grace_invalid_added_on_value():
    """Torrent has non-numeric added_on, should return (False, 0.0)."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    t = FakeTorrent(added_on="not_a_timestamp")
    is_grace, age = ru.is_within_grace(t)
    assert is_grace is False
    assert age == 0.0


# ── check_for_unregistered_torrents_in_bhd ──────────────────────────────────


def test_bhd_check_detects_unregistered_in_bhd_tracker():
    """BHD tracker with a BHD deletion reason is detected."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    tracker = {"url": _BHD_TRACKER_URL}
    # BHD deletion reason from TorrentMessages.UNREGISTERED_MSGS_BHD
    msg_up = "TRUMPED"
    result = ru.check_for_unregistered_torrents_in_bhd(tracker, msg_up, "hash123")
    assert result is True


def test_bhd_check_with_colon_in_message():
    """Message with colon suffix (e.g. 'TRUMPED: Internal: ...') is stripped."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    tracker = {"url": _BHD_TRACKER_URL}
    # Real-world BHD TRUMPED messages embed a link to the duplicating torrent;
    # the colon-suffix path is the codepath under test, the URL itself is illustrative.
    msg_up = "TRUMPED: Internal: https://example.com/torrent/12345"
    result = ru.check_for_unregistered_torrents_in_bhd(tracker, msg_up, "hash123")
    assert result is True


def test_bhd_check_non_bhd_tracker_returns_false():
    """Non-BHD tracker always returns False."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    tracker = {"url": "http://tracker1.example/announce"}
    msg_up = "UNREGISTERED"
    result = ru.check_for_unregistered_torrents_in_bhd(tracker, msg_up, "hash123")
    assert result is False


def test_bhd_check_bhd_tracker_invalid_message():
    """BHD tracker with non-unregistered message returns False."""
    qbt = _make_qbt()
    ru = make_remove_unregistered(qbt)
    tracker = {"url": _BHD_TRACKER_URL}
    msg_up = "TRACKER_DOWN"
    result = ru.check_for_unregistered_torrents_in_bhd(tracker, msg_up, "hash123")
    assert result is False


# ── check_max_limit_and_delete ───────────────────────────────────────────────


def test_max_limit_disabled_allows_deletion():
    """When max_torrents=0 (disabled), deletion proceeds."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_max_torrents": 0})
    qbt = _make_qbt(config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    ru.t_msg = "UNREGISTERED"
    ru.t_status = [3]
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1")
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}
    # Should call del_unregistered
    with patch.object(ru, "del_unregistered") as mock_del:
        ru.check_max_limit_and_delete("UNREGISTERED", tracker, t)
        assert mock_del.called


def test_max_limit_not_reached_allows_deletion():
    """When tracker deletion count < max_torrents, deletion proceeds."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_max_torrents": 5})
    qbt = _make_qbt(config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    ru.t_msg = "UNREGISTERED"
    ru.t_status = [3]
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1")
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}
    with patch.object(ru, "del_unregistered") as mock_del:
        ru.check_max_limit_and_delete("UNREGISTERED", tracker, t)
        assert mock_del.called
        assert ru.tracker_del_count["tracker1.example"] == 1


def test_max_limit_reached_skips_deletion():
    """When tracker deletion count >= max_torrents, deletion is skipped."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_max_torrents": 2})
    qbt = _make_qbt(config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.tracker_del_count["tracker1.example"] = 2  # Already at limit
    ru.t_name = "Torrent.NAME.2"
    ru.t_cat = "Test"
    ru.t_msg = "UNREGISTERED"
    ru.t_status = [3]
    t = FakeTorrent(name="Torrent.NAME.2", hash="hash2")
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}
    with patch.object(ru, "del_unregistered") as mock_del:
        ru.check_max_limit_and_delete("UNREGISTERED", tracker, t)
        assert not mock_del.called
        # Count should not increment
        assert ru.tracker_del_count["tracker1.example"] == 2


# ── remove_previous_errors ───────────────────────────────────────────────────


def test_remove_previous_errors_untagged_working_torrent():
    """A torrent with error tag but now-working tracker gets untagged."""
    cfg = FakeConfig(settings={**FakeConfig().settings})
    t = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        tags="TrackerError",
        trackers=[_Tracker(url="http://tracker1.example/announce", status=2)],
    )
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)

    ru.remove_previous_errors()

    # Should call remove_tags
    assert any(c[0] == "remove_tags" for c in t.calls)
    assert "TrackerError" not in t.tags
    assert ru.stats_untagged == 1


def test_remove_previous_errors_dry_run_suppresses_remove_tags():
    """In dry-run mode, remove_tags is NOT called."""
    cfg = FakeConfig(
        settings={**FakeConfig().settings},
        dry_run=True,
    )
    t = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        tags="TrackerError",
        trackers=[_Tracker(url="http://tracker1.example/announce", status=2)],
    )
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)

    ru.remove_previous_errors()

    # Should NOT call remove_tags
    assert not any(c[0] == "remove_tags" for c in t.calls)
    # But should still increment stats
    assert ru.stats_untagged == 1


def test_remove_previous_errors_untagged_even_with_broken_tracker():
    """Torrent with error tag gets untagged regardless of tracker status.

    remove_previous_errors() iterates torrentvalid only.  We explicitly place
    the torrent there (via the torrentvalid kwarg) to show that belonging to
    torrentvalid — not tracker health — is what drives un-tagging.
    """
    cfg = FakeConfig(settings={**FakeConfig().settings})
    t = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        tags="TrackerError",
        trackers=[_Tracker(url="http://tracker1.example/announce", status=4)],  # NOT_WORKING
    )
    # Explicitly place t in torrentvalid so the test doesn't rely on the
    # "everything is in everything" default that issue #4 fixed.
    qbt = _make_qbt(torrents=[t], config=cfg)
    qbt._torrentvalid_override = [t]
    ru = make_remove_unregistered(qbt)

    ru.remove_previous_errors()

    # Torrent in torrentvalid gets untagged regardless of tracker status
    assert any(c[0] == "remove_tags" for c in t.calls)
    assert ru.stats_untagged == 1


def test_remove_previous_errors_filters_by_hashes():
    """When hashes are specified, only those torrents are processed."""
    cfg = FakeConfig(settings={**FakeConfig().settings})
    t1 = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        tags="TrackerError",
        trackers=[_Tracker(url="http://tracker1.example/announce", status=2)],
    )
    t2 = FakeTorrent(
        name="Torrent.NAME.2",
        hash="hash2",
        tags="TrackerError",
        trackers=[_Tracker(url="http://tracker1.example/announce", status=2)],
    )
    qbt = _make_qbt(torrents=[t1, t2], config=cfg)
    ru = make_remove_unregistered(qbt, hashes=["hash1"])

    ru.remove_previous_errors()

    # Only t1 should be processed
    assert ru.stats_untagged == 1


# ── del_unregistered (cross-seed detection) ──────────────────────────────────


@pytest.mark.parametrize(("sharing", "with_content"), [({"hash2"}, False), (set(), True)])
def test_del_unregistered_keeps_content_while_another_torrent_uses_it(sharing, with_content):
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1", category="Test")
    qbt = _make_qbt(torrents=[t], config=FakeConfig())
    qbt.file_sharing_map[t.hash] = sharing
    ru = make_remove_unregistered(qbt)
    ru.t_name = t.name
    ru.t_cat = "Test"

    ru.del_unregistered("UNREGISTERED", {"url": "tracker1.example", "tag": [], "notifiarr": None}, t)

    [(_, attr)] = qbt.tor_delete_recycle_calls
    assert attr["torrents_deleted_and_contents"] is with_content
    assert (ru.stats_deleted_contents, ru.stats_deleted) == ((1, 0) if with_content else (0, 1))


def test_del_unregistered_no_cross_seed_deletes_content():
    """No cross-seed → always delete .torrent AND content."""
    cfg = FakeConfig(settings={**FakeConfig().settings})
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1", category="Test")
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.qbt.cross_seed_map[t.hash] = False
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    ru.t_msg = ["UNREGISTERED"]
    ru.t_status = [2]  # working
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}

    ru.del_unregistered("UNREGISTERED", tracker, t)

    # Should delete content
    assert ru.stats_deleted_contents == 1
    assert len(ru.qbt.tor_delete_recycle_calls) == 1
    _, attr = ru.qbt.tor_delete_recycle_calls[0]
    assert attr["torrents_deleted_and_contents"] is True


def test_del_unregistered_dry_run_suppresses_delete():
    """In dry-run mode, tor_delete_recycle is NOT called."""
    cfg = FakeConfig(settings={**FakeConfig().settings}, dry_run=True)
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1", category="Test")
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    ru.t_msg = ["UNREGISTERED"]
    ru.t_status = [4]
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}

    ru.del_unregistered("UNREGISTERED", tracker, t)

    # Should NOT call tor_delete_recycle
    assert len(ru.qbt.tor_delete_recycle_calls) == 0
    # But should still increment stats
    assert ru.stats_deleted_contents == 1


# ── tag_tracker_error (error tagging) ────────────────────────────────────────


def test_tag_tracker_error_adds_tag():
    """Torrent with tracker error gets the error tag added."""
    cfg = FakeConfig(settings={**FakeConfig().settings})
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1", category="Test", tags="")
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}

    ru.tag_tracker_error("TRACKER_DOWN", tracker, t)

    assert any(c[0] == "add_tags" for c in t.calls)
    assert ru.stats_tagged == 1


def test_tag_tracker_error_dry_run_suppresses_add_tags():
    """In dry-run mode, add_tags is NOT called."""
    cfg = FakeConfig(settings={**FakeConfig().settings}, dry_run=True)
    t = FakeTorrent(name="Torrent.NAME.1", hash="hash1", category="Test", tags="")
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    tracker = {"url": "tracker1.example", "tag": [], "notifiarr": None}

    ru.tag_tracker_error("TRACKER_DOWN", tracker, t)

    # Should NOT call add_tags
    assert not any(c[0] == "add_tags" for c in t.calls)
    # But should still increment stats
    assert ru.stats_tagged == 1


# ── Integration-style scenarios ──────────────────────────────────────────────


def test_full_flow_remove_unregistered_no_cross_seed():
    """Full flow: unregistered torrent with no cross-seed is deleted with content."""
    cfg = FakeConfig(
        settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0},
        commands={"rem_unregistered": True, "tag_tracker_error": False},
    )
    t = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[_Tracker(url="http://tracker1.example/announce", status=4, msg="UNREGISTERED")],
    )
    qbt = _make_qbt(torrents=[t], config=cfg, torrentinfo={"Torrent.NAME.1": {"msg": ["UNREGISTERED"], "status": [4]}})
    ru = make_remove_unregistered(qbt)
    ru.t_name = "Torrent.NAME.1"
    ru.t_cat = "Test"
    ru.t_msg = "UNREGISTERED"
    ru.t_status = [4]

    with patch.object(ru, "del_unregistered") as mock_del:
        ru.check_max_limit_and_delete("UNREGISTERED", {"url": "tracker1.example", "tag": [], "notifiarr": None}, t)
        assert mock_del.called


def _make_issue_qbt(torrent, *, config):
    """Build a FakeQbtManager where *torrent* is the sole torrentissue entry.

    process_torrent_issues() reads Category/msg/status out of torrentinfo keyed by
    name, so mirror the torrent's own trackers into that structure.
    """
    torrentinfo = {
        torrent.name: {
            "Category": torrent.category,
            "msg": [(t.msg or "").upper() for t in torrent.trackers],
            "status": [t.status for t in torrent.trackers],
        }
    }
    return _make_qbt(torrents=[torrent], config=config, torrentinfo=torrentinfo)


# ── process_torrent_issues (multi-tracker detection) ─────────────────────────


def test_process_issues_detects_unregistered_when_not_last_tracker():
    """Unregistered tracker anywhere in the list is detected, not just the last one.

    Regression for #1358: a torrent whose unregistered tracker is followed by
    another failing tracker was previously missed because only the last tracker
    was evaluated.
    """
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    t = FakeTorrent(
        name="Sugar.2024.S01",
        hash="hashsugar",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=4, msg="some other tracker error"),
            _Tracker(url="http://b.example/announce", status=4, msg="err: unregistered torrent"),
        ],
    )
    cfg.commands["tag_tracker_error"] = False
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert mock_del.called
    assert "UNREGISTERED" in mock_del.call_args[0][0].upper()
    assert not qbt.config.notify_calls  # no swallowed exception


def test_process_issues_none_msg_earlier_tracker_still_detects():
    """A failing tracker with a None message before an unregistered one must not
    abort detection or crash. Regression for #1358 None-msg handling."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.NoneMsg",
        hash="hnonemsg",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=4, msg=None),
            _Tracker(url="http://b.example/announce", status=4, msg="err: unregistered torrent"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert mock_del.called
    assert "UNREGISTERED" in mock_del.call_args[0][0].upper()
    assert not qbt.config.notify_calls  # no swallowed exception


def test_process_issues_single_unregistered_still_deletes():
    """The basic single-tracker unregistered case still triggers deletion."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.Single",
        hash="hsingle",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[_Tracker(url="http://a.example/announce", status=4, msg="Unregistered torrent")],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert mock_del.called
    assert not qbt.config.notify_calls


def test_process_issues_deletes_despite_host_not_found_sibling():
    """Reporter's exact case: 'Host not found' + 'unregistered' still deletes.

    A permanent authoritative DNS failure is not a temporary outage, so it must
    not defer the removal.
    """
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.HostNotFound",
        hash="hhnf",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=4, msg="Host not found (authoritative)"),
            _Tracker(url="http://b.example/announce", status=4, msg="err: unregistered torrent"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert mock_del.called
    assert not qbt.config.notify_calls


def test_process_issues_deletes_when_sibling_tracker_times_out():
    """A failed sibling tracker (e.g. timed out) does not block detection.

    A single-snapshot message cannot distinguish a temporary outage from a
    permanently-dead host, so message-based reachability is NOT used to defer.
    Grace, max_torrents and the recyclebin remain the safety net.
    """
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.Timeout",
        hash="htimeout",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=4, msg="Connection timed out"),
            _Tracker(url="http://b.example/announce", status=4, msg="Unregistered torrent"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert mock_del.called
    assert not qbt.config.notify_calls


def test_process_issues_defers_when_tracker_still_updating():
    """A tracker still UPDATING is inconclusive, so removal is deferred."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.Updating",
        hash="hupdating",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=3, msg=""),  # UPDATING
            _Tracker(url="http://b.example/announce", status=4, msg="Unregistered torrent"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert not mock_del.called
    assert not qbt.config.notify_calls


def test_process_issues_skips_when_any_tracker_working():
    """A working tracker means the torrent is alive; never removed."""
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.Working",
        hash="hworking",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=2, msg=""),  # WORKING
            _Tracker(url="http://b.example/announce", status=4, msg="Unregistered torrent"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with patch.object(ru, "check_max_limit_and_delete") as mock_del:
        ru.process_torrent_issues()

    assert not mock_del.called
    assert not qbt.config.notify_calls


def test_process_issues_bhd_scan_defers_get_tags_until_match():
    """get_tags() is only called once, for the matched tracker.

    A non-BHD, non-unregistered failing tracker scanned before the BHD match
    must not trigger a get_tags() lookup of its own.
    """
    cfg = FakeConfig(settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 0})
    cfg.commands["tag_tracker_error"] = False
    t = FakeTorrent(
        name="T.BhdScan",
        hash="hbhdscan",
        category="Test",
        added_on=int(time.time()) - 3600,
        trackers=[
            _Tracker(url="http://a.example/announce", status=4, msg="Connection timed out"),
            _Tracker(url=_BHD_TRACKER_URL, status=4, msg="Dead"),
        ],
    )
    qbt = _make_issue_qbt(t, config=cfg)
    qbt._torrentissue_override = [t]
    ru = make_remove_unregistered(qbt)

    with (
        patch.object(ru, "check_max_limit_and_delete") as mock_del,
        patch.object(qbt, "get_tags", wraps=qbt.get_tags) as mock_get_tags,
    ):
        ru.process_torrent_issues()

    assert mock_del.called
    assert mock_get_tags.call_count == 1


def test_grace_period_blocks_deletion():
    """Grace period prevents deletion of recently added torrent."""
    cfg = FakeConfig(
        settings={**FakeConfig().settings, "rem_unregistered_grace_minutes": 60},
        commands={"rem_unregistered": True},
    )
    t = FakeTorrent(
        name="Torrent.NAME.1",
        hash="hash1",
        category="Test",
        added_on=int(time.time()) - 300,  # 5 minutes ago
        trackers=[_Tracker(url="http://tracker1.example/announce", status=4, msg="UNREGISTERED")],
    )
    qbt = _make_qbt(torrents=[t], config=cfg)
    ru = make_remove_unregistered(qbt)

    skip, age = ru.is_within_grace(t)
    assert skip is True
    assert 4 < age < 6


def test_unregistered_message_list_entries_are_detected():
    """Entries from UNREGISTERED_MSGS should match via list_in_text."""
    for msg_up in TorrentMessages.UNREGISTERED_MSGS:
        assert list_in_text(msg_up, TorrentMessages.UNREGISTERED_MSGS)


def _remove_from_shared_files(others, *, max_torrents=0, hashes=None, delete_errors=0, listed_first=False):
    """Run removal on an unregistered torrent whose files other torrents, under other names, also use.

    others is a list of (status, message). Returns the (hash, deleted with content) pairs in call order.
    """
    cfg = FakeConfig()
    cfg.settings.update({"rem_unregistered_grace_minutes": 0, "rem_unregistered_max_torrents": max_torrents})
    cfg.commands["tag_tracker_error"] = False
    files = [SimpleNamespace(name="shared.bin")]
    group = [
        FakeTorrent(
            name=f"release {i}", hash=f"hash{i}", trackers=[_Tracker(url=_GENERIC_TRACKER_URL, status=s, msg=m)], files=files
        )
        for i, (s, m) in enumerate([(4, "UNREGISTERED"), *others])
    ]
    qbt = FakeQbtManager(
        torrents=group,
        config=cfg,
        torrentissue=[t for t in group if t.trackers[0].status != 2],
        torrentinfo={t.name: {"Category": t.category, "msg": [], "status": []} for t in group},
    )
    # qBittorrent may list the other torrents first, which makes one of them the original owner of the file.
    for torrent in reversed(group) if listed_first else group:
        Qbt.add_torrent_files(qbt, torrent.hash, torrent.files, torrent.save_path)
    forget = Qbt.remove_torrent_files.__get__(qbt)
    calls = []

    def delete_recycle(torrent, attr):
        calls.append((torrent.hash, attr["torrents_deleted_and_contents"]))
        if len(calls) <= delete_errors:
            raise APIConnectionError("timeout")
        forget(torrent)  # tor_delete_recycle drops the torrent from the file map once the delete succeeded

    sharing = Qbt.get_file_sharing_hashes.__get__(qbt)
    with (
        patch.multiple(qbt, create=True, tor_delete_recycle=delete_recycle, get_file_sharing_hashes=sharing),
        patch("modules.qbittorrent.logger"),
        patch("modules.qbit_error_handler.time.sleep"),
    ):
        make_remove_unregistered(qbt, hashes=hashes).rem_unregistered()
    return calls


@pytest.mark.parametrize("other", [(2, ""), (4, "Tracker is down."), (1, ""), (4, "Passkey not found")])
def test_removal_keeps_files_another_torrent_uses(other):
    assert _remove_from_shared_files([other]) == [("hash0", False)]


def test_removal_keeps_files_of_a_torrent_whose_delete_failed():
    """Both delete attempts for the first torrent fail, so it stays and the second must not take the files."""
    calls = _remove_from_shared_files([(4, "UNREGISTERED")], delete_errors=2)

    assert calls == [("hash0", False), ("hash0", False), ("hash1", False)]


def test_removal_keeps_files_of_the_torrent_listed_before_it():
    assert _remove_from_shared_files([(2, "")], listed_first=True) == [("hash0", False)]


def test_removal_keeps_files_when_only_a_later_file_is_shared():
    cfg = FakeConfig()
    files = [SimpleNamespace(name="own.bin"), SimpleNamespace(name="shared.bin")]
    pack = FakeTorrent(name="pack", hash="pack", files=files)
    episode = FakeTorrent(name="episode", hash="episode", files=files[1:])
    qbt = FakeQbtManager(torrents=[pack, episode], config=cfg)
    for torrent in (pack, episode):
        Qbt.add_torrent_files(qbt, torrent.hash, torrent.files, torrent.save_path)

    assert Qbt.get_file_sharing_hashes(qbt, pack) == {"episode"}


def test_removing_every_sharing_torrent_deletes_the_files_with_the_last_one():
    others = [(4, "UNREGISTERED"), (4, "UNREGISTERED")]

    assert _remove_from_shared_files(others) == [("hash0", False), ("hash1", False), ("hash2", True)]


@pytest.mark.parametrize("limits", [{"max_torrents": 1}, {"hashes": ["hash0"]}])
def test_removal_keeps_files_of_an_unregistered_torrent_that_stays(limits):
    assert _remove_from_shared_files([(4, "UNREGISTERED")], **limits) == [("hash0", False)]


def test_retry_after_failed_delete_keeps_files_another_torrent_uses():
    assert _remove_from_shared_files([(2, "")], delete_errors=1) == [("hash0", False), ("hash0", False)]
