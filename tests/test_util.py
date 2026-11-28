"""Tests for pure-function helpers in modules/util.py.

No conftest dependency needed — these functions are stateless and have no I/O.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from modules.util import branch_from_version
from modules.util import check
from modules.util import format_stats_summary
from modules.util import get_list
from modules.util import guess_branch
from modules.util import human_readable_size
from modules.util import is_tag_in_torrent
from modules.util import list_in_text
from modules.util import load_json
from modules.util import monitor_web_process
from modules.util import parse_size_to_bytes
from modules.util import parse_version
from modules.util import path_replace
from modules.util import save_json
from modules.util import trunc_val


class TestBranchFromVersion:
    def test_develop_version(self):
        assert branch_from_version("4.12.1-develop8") == "develop"

    def test_release_version(self):
        assert branch_from_version("4.12.1") == "master"

    def test_invalid_version(self):
        assert branch_from_version("4.12.1-beta1") is None


# ── get_list ─────────────────────────────────────────────────────────────────


class TestGetList:
    def test_none_returns_none(self):
        assert get_list(None) is None

    def test_list_passthrough(self):
        assert get_list(["a", "b"]) == ["a", "b"]

    def test_list_lower(self):
        assert get_list(["Foo", " BAR "], lower=True) == ["foo", "bar"]

    def test_list_upper(self):
        assert get_list(["foo", " bar "], upper=True) == ["FOO", "BAR"]

    def test_dict_wraps_in_list(self):
        d = {"key": "val"}
        assert get_list(d) == [d]

    def test_string_split_on_comma(self):
        assert get_list("a,b,c") == ["a", "b", "c"]

    def test_string_split_strips_whitespace(self):
        assert get_list("a , b , c") == ["a", "b", "c"]

    def test_string_lower(self):
        assert get_list("Foo,BAR", lower=True) == ["foo", "bar"]

    def test_string_upper(self):
        assert get_list("foo,bar", upper=True) == ["FOO", "BAR"]

    def test_string_no_split(self):
        # split=False → returns the entire string as a single-element list
        assert get_list("a,b,c", split=False) == ["a,b,c"]

    def test_int_list_valid(self):
        assert get_list("1,2,3", int_list=True) == [1, 2, 3]

    def test_int_list_invalid_returns_empty(self):
        assert get_list("a,b,c", int_list=True) == []

    def test_empty_string_split(self):
        # "".split(",") → [""], so result is [""]
        assert get_list("") == [""]

    def test_integer_input_converted_to_string(self):
        # Integers are converted via str() before splitting
        assert get_list(42) == ["42"]


# ── is_tag_in_torrent ─────────────────────────────────────────────────────────


class TestIsTagInTorrent:
    def test_exact_match_string_found(self):
        assert is_tag_in_torrent("foo", "foo, bar") is True

    def test_exact_match_string_not_found(self):
        assert is_tag_in_torrent("baz", "foo, bar") is False

    def test_exact_match_list_input_all_present(self):
        assert is_tag_in_torrent(["foo", "bar"], "foo, bar, baz") is True

    def test_exact_match_list_input_one_missing(self):
        assert is_tag_in_torrent(["foo", "missing"], "foo, bar") is False

    def test_substring_match_string_found(self):
        # "foo" is a substring of "foobar"
        result = is_tag_in_torrent("foo", "foobar, baz", exact=False)
        assert "foobar" in result

    def test_substring_match_string_not_found(self):
        result = is_tag_in_torrent("xyz", "foo, bar", exact=False)
        assert result == []

    def test_substring_match_list_found(self):
        result = is_tag_in_torrent(["foo", "ba"], "foobar, baz", exact=False)
        # "foobar" matches "foo"; "baz" matches "ba"
        assert "foobar" in result
        assert "baz" in result

    def test_empty_string_tag_exact(self):
        # empty string is in the split list → True
        assert is_tag_in_torrent("", "") is True

    def test_exact_match_with_list_tags_exact_false(self):
        # substring match is case-sensitive; "Min" is in "MinSeedTimeNotReached"
        result = is_tag_in_torrent(["Min"], "MinSeedTimeNotReached", exact=False)
        assert "MinSeedTimeNotReached" in result


# ── list_in_text ──────────────────────────────────────────────────────────────


class TestListInText:
    def test_single_word_found_any(self):
        assert list_in_text("hello world", {"hello"}) is True

    def test_single_word_not_found_any(self):
        assert list_in_text("hello world", {"missing"}) is False

    def test_phrase_with_space_found(self):
        # Words with spaces use `in` (substring) not word-equality
        assert list_in_text("hello world", {"hello world"}) is True

    def test_phrase_not_found(self):
        assert list_in_text("hello world", {"foo bar"}) is False

    def test_match_all_all_present(self):
        assert list_in_text("hello world", {"hello", "world"}, match_all=True) is True

    def test_match_all_phrase_both_present(self):
        # Both phrases present in text
        assert list_in_text("hello world foo bar", {"hello world", "foo bar"}, match_all=True) is True

    def test_match_all_empty_search_set(self):
        # Empty set — all() of empty iterable is vacuously True, short-circuits to True
        assert list_in_text("hello world", set(), match_all=True) is True

    def test_match_all_missing_word(self):
        # 'foo' does not contain 'hello' or 'world' — must return False (regression for vacuous-truth bug)
        assert list_in_text("foo", {"hello", "world"}, match_all=True) is False

    def test_match_all_partial_words_missing(self):
        # Only one of the required words is present — must return False
        assert list_in_text("hello foo", {"hello", "world"}, match_all=True) is False

    def test_list_input_converted(self):
        # accepts list too
        assert list_in_text("hello world", ["hello"]) is True

    def test_empty_search_list_returns_false(self):
        # empty set — no element found
        assert list_in_text("hello world", set()) is False


# ── trunc_val ─────────────────────────────────────────────────────────────────


class TestTruncVal:
    def test_default_num_3(self):
        url = "http://tracker.example.com/announce/SECRET"
        result = trunc_val(url, "/")
        # joins first 3 parts: "http:" + "" + "tracker.example.com"
        assert result == "http://tracker.example.com"

    def test_num_2(self):
        result = trunc_val("a/b/c/d", "/", num=2)
        assert result == "a/b"

    def test_num_1(self):
        result = trunc_val("a/b/c", "/", num=1)
        assert result == "a"

    def test_delimiter_not_in_string(self):
        # No "/" → split returns ["hello"], [:3] is still ["hello"]
        result = trunc_val("hello", "/")
        assert result == "hello"

    def test_empty_string(self):
        result = trunc_val("", "/")
        assert result == ""

    def test_custom_delimiter(self):
        result = trunc_val("a:b:c:d", ":", num=2)
        assert result == "a:b"


# ── parse_version ─────────────────────────────────────────────────────────────


class TestParseVersion:
    def test_master_version_no_build(self):
        full, base, build = parse_version("4.1.2")
        assert full == "4.1.2"
        assert base == "4.1.2"
        assert build == 0

    def test_develop_version_with_build(self):
        full, base, build = parse_version("4.1.2-develop10", text="develop")
        assert full == "4.1.2-develop10"
        assert base == "4.1.2"
        assert build == 10

    def test_text_substitution(self):
        # the text param replaces the literal "develop" in the version string
        full, base, build = parse_version("4.0.0-develop5", text="develop")
        assert build == 5

    def test_zero_build_number(self):
        full, base, build = parse_version("4.1.0-develop0", text="develop")
        assert build == 0

    def test_custom_text_label(self):
        full, base, build = parse_version("1.2.3-beta7", text="beta")
        assert base == "1.2.3"
        assert build == 7


# ── guess_branch ──────────────────────────────────────────────────────────────


class TestGuessBranch:
    def test_git_branch_takes_priority(self):
        # If git_branch is set, always return it regardless of other args
        assert guess_branch(("1.0.0", "1.0.0", 0), "develop", "my-branch") == "my-branch"

    def test_env_version_develop_returns_develop(self):
        # No git_branch, env_version is "develop"
        result = guess_branch(("1.0.0", "1.0.0", 0), "develop", None)
        assert result == "develop"

    def test_master_branch_when_build_zero(self):
        # No git_branch, not develop, build=0 → "master"
        result = guess_branch(("1.0.0", "1.0.0", 0), "master", None)
        assert result == "master"


# ── format_stats_summary ──────────────────────────────────────────────────────


class TestFormatStatsSummary:
    """format_stats_summary needs a tiny fake config with tracker_error_tag / nohardlinks_tag."""

    class _FakeCfg:
        tracker_error_tag = "TrackerError"
        nohardlinks_tag = "NoHL"

    cfg = _FakeCfg()

    def test_empty_stats_returns_empty_list(self):
        assert format_stats_summary({}, self.cfg) == []

    def test_zero_values_omitted(self):
        stats = {"tagged": 0, "deleted": 0}
        assert format_stats_summary(stats, self.cfg) == []

    def test_tagged_shows_in_output(self):
        lines = format_stats_summary({"tagged": 3}, self.cfg)
        assert len(lines) == 1
        assert "3" in lines[0]

    def test_tagged_tracker_error_uses_config_tag(self):
        lines = format_stats_summary({"tagged_tracker_error": 2}, self.cfg)
        assert any("TrackerError" in line for line in lines)

    def test_untagged_tracker_error_uses_config_tag(self):
        lines = format_stats_summary({"untagged_tracker_error": 1}, self.cfg)
        assert any("TrackerError" in line for line in lines)

    def test_tagged_nohl_uses_config_tag(self):
        lines = format_stats_summary({"tagged_noHL": 5}, self.cfg)
        assert any("NoHL" in line for line in lines)

    def test_untagged_nohl_uses_config_tag(self):
        lines = format_stats_summary({"untagged_noHL": 1}, self.cfg)
        assert any("NoHL" in line for line in lines)

    def test_rem_unreg_display_key(self):
        lines = format_stats_summary({"rem_unreg": 2}, self.cfg)
        assert any("Unregistered Torrents Removed" in line for line in lines)

    def test_deleted_contents_display_key(self):
        lines = format_stats_summary({"deleted_contents": 1}, self.cfg)
        assert any("Contents Deleted" in line for line in lines)

    def test_executed_commands_listed(self):
        lines = format_stats_summary({"executed_commands": ["share_limits", "category"]}, self.cfg)
        assert any("Executed Commands" in line for line in lines)
        assert any("share_limits" in line for line in lines)

    def test_executed_commands_empty_not_shown(self):
        lines = format_stats_summary({"executed_commands": []}, self.cfg)
        assert lines == []

    def test_multiple_stats_all_output(self):
        stats = {"tagged": 1, "deleted": 2, "categorized": 3}
        lines = format_stats_summary(stats, self.cfg)
        assert len(lines) == 3

    def test_config_without_tracker_error_tag_attr(self):
        """Config without tracker_error_tag falls back to generic title-cased key."""

        class _MinimalCfg:
            pass

        lines = format_stats_summary({"tagged_tracker_error": 1}, _MinimalCfg())
        assert len(lines) == 1
        # Shouldn't crash; falls back to title-cased key
        assert "1" in lines[0]

    def test_updated_share_limits_display_key(self):
        lines = format_stats_summary({"updated_share_limits": 4}, self.cfg)
        assert any("Share Limits Updated" in line for line in lines)

    def test_float_stat_shown(self):
        lines = format_stats_summary({"ratio": 1.5}, self.cfg)
        assert len(lines) == 1


# ── human_readable_size ──────────────────────────────────────────────────────


class TestHumanReadableSize:
    def test_bytes(self):
        assert human_readable_size(0) == "0.000B"
        assert human_readable_size(512) == "512.000B"

    def test_kibibytes(self):
        result = human_readable_size(1024)
        assert "KiB" in result
        assert result == "1.000KiB"

    def test_mebibytes(self):
        result = human_readable_size(1024**2)
        assert "MiB" in result
        assert result == "1.000MiB"

    def test_gibibytes(self):
        result = human_readable_size(1024**3)
        assert result == "1.000GiB"

    def test_tebibytes(self):
        result = human_readable_size(1024**4)
        assert result == "1.000TiB"

    def test_custom_decimal_places(self):
        result = human_readable_size(1536, decimal_places=1)
        assert "KiB" in result
        assert result == "1.5KiB"

    def test_large_value(self):
        # 2.5 TiB
        result = human_readable_size(int(2.5 * 1024**4))
        assert "TiB" in result


# ── parse_size_to_bytes ──────────────────────────────────────────────────────


class TestParseSizeToBytes:
    def test_none_returns_none(self):
        assert parse_size_to_bytes(None) is None

    def test_empty_string_returns_none(self):
        assert parse_size_to_bytes("") is None
        assert parse_size_to_bytes("   ") is None

    def test_integer_passthrough(self):
        assert parse_size_to_bytes(1024) == 1024
        assert parse_size_to_bytes(0) == 0

    def test_float_passthrough(self):
        assert parse_size_to_bytes(1024.5) == 1024

    def test_megabytes(self):
        assert parse_size_to_bytes("200MB") == 200 * 1024**2

    def test_gigabytes(self):
        assert parse_size_to_bytes("1.5GB") == int(1.5 * 1024**3)

    def test_mebibytes(self):
        assert parse_size_to_bytes("750MiB") == 750 * 1024**2

    def test_plain_number_string(self):
        assert parse_size_to_bytes("2048") == 2048

    def test_kilobytes(self):
        assert parse_size_to_bytes("100KB") == 100 * 1024

    def test_terabytes(self):
        assert parse_size_to_bytes("1TB") == 1024**4

    def test_invalid_string_returns_none(self):
        assert parse_size_to_bytes("invalid") is None
        assert parse_size_to_bytes("abc123") is None

    def test_case_insensitive(self):
        assert parse_size_to_bytes("100mb") == 100 * 1024**2
        assert parse_size_to_bytes("100MB") == 100 * 1024**2


# ── path_replace ─────────────────────────────────────────────────────────────


class TestPathReplace:
    def test_basic_replacement(self):
        result = path_replace("/data/torrents/file.txt", "/data/", "/mnt/remote/")
        # normpath removes trailing slashes
        assert "mnt" in result
        assert "torrents" in result
        assert "file.txt" in result

    def test_empty_path_returns_path(self):
        assert path_replace("", "/old/", "/new/") == ""
        assert path_replace(None, "/old/", "/new/") is None

    def test_empty_old_path_returns_path(self):
        assert path_replace("/data/file.txt", "", "/new/") == "/data/file.txt"

    def test_no_match_returns_original(self):
        result = path_replace("/data/file.txt", "/other/", "/new/")
        assert result == "/data/file.txt"

    def test_replacement_with_empty_new_path(self):
        result = path_replace("/data/torrents/file.txt", "/data/", "")
        assert "torrents" in result
        assert "file.txt" in result

    def test_list_inputs_uses_first_element(self):
        result = path_replace(["/data/file.txt"], ["/data/"], ["/mnt/"])
        assert "mnt" in result
        assert "file.txt" in result


# ── save_json / load_json ───────────────────────────────────────────────────


class TestSaveLoadJson:
    def test_long_filename_keeps_extension_and_round_trips(self, tmp_path):
        """A filename over 255 characters is truncated to one path that both save and load use."""
        dest = tmp_path / ("A" * 300 + ".json")
        save_json({"torrent_name": "x"}, str(dest))
        saved = list(tmp_path.iterdir())
        assert len(saved) == 1
        assert saved[0].suffix == ".json"
        assert len(saved[0].name) == 255
        assert load_json(str(dest)) == {"torrent_name": "x"}

    def test_load_ignores_directory_length(self, tmp_path):
        """Only the filename is limited, so a short name in a deep directory loads from where it was saved."""
        deep_dir = tmp_path / ("d" * 200) / ("e" * 200)
        deep_dir.mkdir(parents=True)
        dest = deep_dir / "backup.json"
        save_json({"torrent_name": "x"}, str(dest))
        assert dest.is_file()
        assert load_json(str(dest)) == {"torrent_name": "x"}


# ── check.check_for_attribute ───────────────────────────────────────────────


class _FakeConfig:
    def __init__(self, config_path):
        self.config_path = config_path


class TestCheckForAttributeSubparentSave:
    def test_missing_top_level_parent_does_not_raise(self, tmp_path):
        """Regression test for qbit_manage#1327: a subparent write under a
        parent key absent from the on-disk YAML (e.g. no top-level `tracker:`
        section) must not raise KeyError when persisting the generated value."""
        config_file = tmp_path / "config.yml"
        config_file.write_text("qbt:\n  host: localhost:8080\n", encoding="utf-8")

        checker = check(_FakeConfig(str(config_file)))
        result = checker.check_for_attribute(
            {},
            "tag",
            parent="tracker",
            subparent="example.com",
            default="example",
            var_type="list",
            do_print=False,
        )

        assert result == "example"
        saved = config_file.read_text(encoding="utf-8")
        assert "tracker:" in saved
        assert "example.com:" in saved

    def test_existing_parent_without_subparent_key(self, tmp_path):
        """Same regression, but `tracker:` already exists with a sibling
        subparent key — the new subparent must be added alongside it."""
        config_file = tmp_path / "config.yml"
        config_file.write_text("qbt:\n  host: localhost:8080\ntracker:\n  other.com:\n    tag: [other]\n", encoding="utf-8")

        checker = check(_FakeConfig(str(config_file)))
        result = checker.check_for_attribute(
            {},
            "tag",
            parent="tracker",
            subparent="example.com",
            default="example",
            var_type="list",
            do_print=False,
        )

        assert result == "example"
        saved = config_file.read_text(encoding="utf-8")
        assert "example.com:" in saved
        assert "other.com:" in saved


class TestCheckForAttributeSubparentPreservesExisting:
    def test_new_attribute_on_existing_subparent_is_added_not_replaced(self, tmp_path):
        """A second attribute on an already-configured subparent must be added
        alongside the existing one, not replace it."""
        config_file = tmp_path / "config.yml"
        config_file.write_text("tracker:\n  passthepopcorn:\n    tag: PassThePopcorn\n", encoding="utf-8")

        checker = check(_FakeConfig(str(config_file)))
        checker.check_for_attribute(
            {}, "cat", parent="tracker", subparent="passthepopcorn", default="AutoCat", var_type="str", do_print=False
        )

        saved = config_file.read_text(encoding="utf-8")
        assert "tag: PassThePopcorn" in saved
        assert "cat: AutoCat" in saved

    def test_already_set_attribute_is_not_overwritten(self, tmp_path):
        """Regression test: a subparent attribute that's already configured
        (e.g. a user-customized tracker tag) must survive a later
        check_for_attribute call for that same attribute, not get silently
        reset back to the computed default."""
        config_file = tmp_path / "config.yml"
        config_file.write_text("tracker:\n  passthepopcorn:\n    tag: PassThePopcorn\n", encoding="utf-8")

        checker = check(_FakeConfig(str(config_file)))
        checker.check_for_attribute(
            {},
            "tag",
            parent="tracker",
            subparent="passthepopcorn",
            default="OVERWRITTEN-DEFAULT",
            var_type="str",
            do_print=False,
        )

        saved = config_file.read_text(encoding="utf-8")
        assert "tag: PassThePopcorn" in saved
        assert "OVERWRITTEN-DEFAULT" not in saved


class _FakeWebProcess:
    def __init__(self, alive: bool, exitcode: int | None = 1):
        self._alive = alive
        self.exitcode = exitcode
        self.joined = False

    def is_alive(self) -> bool:
        return self._alive

    def join(self) -> None:
        self.joined = True


class _CapturingLogger:
    def __init__(self):
        self.critical_messages = []

    def critical(self, msg: str) -> None:
        self.critical_messages.append(msg)


class TestMonitorWebProcess:
    def test_none_or_alive_process_does_not_exit(self):
        log = _CapturingLogger()
        assert monitor_web_process(None, True, False, log) == (False, False)
        assert monitor_web_process(_FakeWebProcess(alive=True), True, False, log) == (False, False)
        assert log.critical_messages == []

    def test_dead_process_in_non_desktop_logs_once_without_exiting(self):
        proc = _FakeWebProcess(alive=False, exitcode=1)
        log = _CapturingLogger()

        should_exit, logged = monitor_web_process(proc, False, False, log)
        assert (should_exit, logged) == (False, True)
        assert proc.joined is False
        assert len(log.critical_messages) == 1
        assert "exit code: 1" in log.critical_messages[0]

        should_exit_again, logged_again = monitor_web_process(proc, False, logged, log)
        assert (should_exit_again, logged_again) == (False, True)
        assert len(log.critical_messages) == 1

    def test_dead_process_in_desktop_joins_and_requests_exit(self):
        proc = _FakeWebProcess(alive=False, exitcode=2)
        log = _CapturingLogger()

        should_exit, logged = monitor_web_process(proc, True, False, log)
        assert (should_exit, logged) == (True, True)
        assert proc.joined is True
        assert len(log.critical_messages) == 1
        assert "exit code: 2" in log.critical_messages[0]
