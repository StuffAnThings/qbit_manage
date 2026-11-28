"""A failing scheduled run must not kill the scheduler thread, and health must expose scheduler state."""

from __future__ import annotations

import asyncio
import sys
import threading
from datetime import datetime
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from modules.scheduler import Scheduler
from modules.util import Failed
from modules.web_api import WebAPI


def _scheduler_with_callback(callback):
    sched = object.__new__(Scheduler)
    sched.lock = threading.Lock()
    sched.stop_event = threading.Event()
    sched.next_run = datetime.now() - timedelta(seconds=1)
    sched._callback = callback
    sched._calculate_next_run = lambda: datetime.now() - timedelta(seconds=1)
    return sched


def test_scheduler_loop_survives_system_exit_from_callback():
    calls = []

    def callback():
        calls.append(1)
        if len(calls) == 1:
            raise SystemExit(1)
        sched.stop_event.set()

    sched = _scheduler_with_callback(callback)
    thread = threading.Thread(target=sched._scheduler_loop, daemon=True)
    thread.start()
    thread.join(timeout=5)

    assert len(calls) == 2


def test_scheduler_is_alive_reflects_thread_state():
    sched = object.__new__(Scheduler)
    sched._scheduler_thread = None
    assert sched.is_alive() is False

    done = threading.Thread(target=lambda: None)
    done.start()
    done.join()
    sched._scheduler_thread = done
    assert sched.is_alive() is False

    stop = threading.Event()
    live = threading.Thread(target=stop.wait, daemon=True)
    live.start()
    sched._scheduler_thread = live
    assert sched.is_alive() is True
    stop.set()


@pytest.fixture
def qbm(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["qbit_manage.py"])
    monkeypatch.setenv("QBT_CONFIG_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "qbit_manage", raising=False)
    import qbit_manage

    monkeypatch.setattr(qbit_manage, "run", False)
    monkeypatch.setattr(qbit_manage, "is_running", MagicMock(value=False), raising=False)
    monkeypatch.setattr(qbit_manage, "is_running_lock", MagicMock(), raising=False)
    monkeypatch.setattr(qbit_manage, "next_scheduled_run_info_shared", {}, raising=False)
    monkeypatch.setattr(qbit_manage, "web_api_queue", MagicMock(), raising=False)
    return qbit_manage


def test_non_failed_exception_in_run_releases_flag_and_records_result(qbm, monkeypatch):
    monkeypatch.setattr(qbm, "Config", MagicMock(side_effect=RuntimeError("boom")))

    with pytest.raises(RuntimeError):
        qbm.start()

    assert qbm.is_running.value is False
    assert qbm.next_scheduled_run_info_shared["last_run_result"] == "failed"
    assert "last_run" in qbm.next_scheduled_run_info_shared


def test_failed_run_records_failed_result(qbm, monkeypatch):
    monkeypatch.setattr(qbm, "Config", MagicMock(side_effect=Failed("bad config")))

    qbm.start()

    assert qbm.is_running.value is False
    assert qbm.next_scheduled_run_info_shared["last_run_result"] == "failed"


def _health_api(tmp_path, shared):
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "config.yml").write_text("x: 1")
    api = object.__new__(WebAPI)
    for name, value in {
        "config_path": tmp_path,
        "logs_path": tmp_path / "logs",
        "web_api_queue": MagicMock(qsize=lambda: 0),
        "is_running_lock": MagicMock(),
        "next_scheduled_run_info": shared,
    }.items():
        object.__setattr__(api, name, value)
    return api


def test_health_reports_last_run(tmp_path):
    shared = {
        "scheduler_alive": True,
        "scheduler_heartbeat": datetime.now().isoformat(),
        "last_run": "2026-10-12T10:00:00",
        "last_run_result": "success",
    }
    health = asyncio.run(_health_api(tmp_path, shared).health_check())

    assert health["status"] != "unhealthy"
    assert health["application"]["last_run"] == "2026-10-12T10:00:00"
    assert health["application"]["last_run_result"] == "success"
    assert health["application"]["scheduler_alive"] is True


def test_health_unhealthy_when_scheduler_thread_dead(tmp_path):
    shared = {"scheduler_alive": False, "scheduler_heartbeat": datetime.now().isoformat()}
    health = asyncio.run(_health_api(tmp_path, shared).health_check())

    assert health["status"] == "unhealthy"
    assert "Scheduler is not running" in health["issues"]


def test_health_unhealthy_when_heartbeat_stale(tmp_path):
    stale = (datetime.now() - timedelta(minutes=10)).isoformat()
    shared = {"scheduler_alive": True, "scheduler_heartbeat": stale}
    health = asyncio.run(_health_api(tmp_path, shared).health_check())

    assert health["status"] == "unhealthy"
    assert "Scheduler heartbeat is stale" in health["issues"]


def test_schedule_save_keeps_settings_file_0600(tmp_path):
    import os

    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    sched.settings_file.write_text("authentication: {}\n")
    os.chmod(sched.settings_file, 0o600)
    sched._persist_schedule_file("interval", 30)
    assert sched.settings_file.stat().st_mode & 0o777 == 0o600


def test_legacy_migration_writes_settings_file_0600(tmp_path):
    (tmp_path / "schedule.yml").write_text("type: interval\nvalue: 30\n")
    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    assert sched.settings_file.stat().st_mode & 0o777 == 0o600


def test_legacy_migration_acquires_settings_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from modules import util

    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    sched.legacy_schedule_file.write_text("type: interval\nvalue: 30\n", encoding="utf-8")

    events = []
    real_lock = util.settings_lock

    @contextmanager
    def tracked_lock(path):
        events.append(("enter", path))
        with real_lock(path):
            yield
        events.append(("exit", path))

    monkeypatch.setattr(util, "settings_lock", tracked_lock)
    assert sched._migrate_legacy_schedule_file(suppress_logging=True) is True
    assert events == [("enter", sched.settings_file), ("exit", sched.settings_file)]
    assert not sched.legacy_schedule_file.exists()


def test_legacy_migration_preserves_existing_authentication(tmp_path):
    from modules.util import YAML

    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    sched.settings_file.write_text(
        "authentication:\n  mode: local\n  username: admin\n  password_hash: secret-hash\n",
        encoding="utf-8",
    )
    sched.legacy_schedule_file.write_text("type: interval\nvalue: 45\ndisabled: false\n", encoding="utf-8")

    assert sched._migrate_legacy_schedule_file(suppress_logging=True) is True

    migrated = YAML(str(sched.settings_file)).data
    assert migrated["authentication"] == {"mode": "local", "username": "admin", "password_hash": "secret-hash"}
    assert migrated["schedule"]["type"] == "interval"
    assert migrated["schedule"]["value"] == 45
    assert migrated["schedule"]["disabled"] is False
    assert not sched.legacy_schedule_file.exists()


def test_legacy_migration_does_not_overwrite_existing_schedule(tmp_path):
    from modules.util import YAML

    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    sched.settings_file.write_text(
        'authentication:\n  mode: local\nschedule:\n  type: cron\n  value: "0 * * * *"\n',
        encoding="utf-8",
    )
    sched.legacy_schedule_file.write_text("type: interval\nvalue: 45\n", encoding="utf-8")

    assert sched._migrate_legacy_schedule_file(suppress_logging=True) is True

    data = YAML(str(sched.settings_file)).data
    assert data["authentication"] == {"mode": "local"}
    assert data["schedule"] == {"type": "cron", "value": "0 * * * *"}
    assert not sched.legacy_schedule_file.exists()


def test_legacy_migration_refuses_to_overwrite_unreadable_settings_file(tmp_path):
    sched = Scheduler(config_dir=str(tmp_path), suppress_logging=True)
    corrupt_content = "authentication: [\nunterminated\n"
    sched.settings_file.write_text(corrupt_content, encoding="utf-8")
    sched.legacy_schedule_file.write_text("type: interval\nvalue: 30\n", encoding="utf-8")

    assert sched._migrate_legacy_schedule_file(suppress_logging=True) is False
    assert sched.settings_file.read_text(encoding="utf-8") == corrupt_content
    assert sched.legacy_schedule_file.exists()
