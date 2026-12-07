import os
import threading
from pathlib import Path
from unittest.mock import patch

from core.infra.update_preferences import UpdatePreferenceManager


def test_can_check_on_boot_initial(tmp_path):
    mgr = UpdatePreferenceManager(state_file=tmp_path / "updates_state.json")
    assert mgr.can_check_on_boot() is True


def test_can_check_on_boot_rate_limited(tmp_path):
    mgr = UpdatePreferenceManager(
        state_file=tmp_path / "updates_state.json",
        check_interval_hours=24.0,
    )
    now = 1000000.0
    mgr.record_check(timestamp=now)

    # 1 hour later -> should be rate limited
    assert mgr.can_check_on_boot(now=now + 3600.0) is False
    # 25 hours later -> should allow check
    assert mgr.can_check_on_boot(now=now + 25 * 3600.0) is True


def test_should_notify_version_default(tmp_path):
    mgr = UpdatePreferenceManager(state_file=tmp_path / "updates_state.json")
    assert mgr.should_notify_version("v1.2.0") is True


def test_should_notify_version_cooldown(tmp_path):
    mgr = UpdatePreferenceManager(
        state_file=tmp_path / "updates_state.json",
        notification_cooldown_hours=24.0,
    )
    now = 1000000.0
    mgr.record_notification("v1.2.0", timestamp=now)

    # 2 hours later, same version -> should be suppressed
    assert mgr.should_notify_version("v1.2.0", now=now + 7200.0) is False

    # 2 hours later, NEW version -> should NOT be suppressed
    assert mgr.should_notify_version("v1.3.0", now=now + 7200.0) is True

    # 25 hours later, same version -> cooldown expired, allowed again
    assert mgr.should_notify_version("v1.2.0", now=now + 25 * 3600.0) is True


def test_should_notify_version_snoozed(tmp_path):
    mgr = UpdatePreferenceManager(state_file=tmp_path / "updates_state.json")
    now = 1000000.0
    mgr.snooze(hours=24.0, now=now)

    # 2 hours later, still snoozed
    assert mgr.should_notify_version("v1.2.0", now=now + 7200.0) is False

    # 25 hours later, snooze expired
    assert mgr.should_notify_version("v1.2.0", now=now + 25 * 3600.0) is True


def test_should_notify_version_dismissed(tmp_path):
    mgr = UpdatePreferenceManager(state_file=tmp_path / "updates_state.json")
    mgr.dismiss_version("v1.2.0")

    # Dismissed version is suppressed
    assert mgr.should_notify_version("v1.2.0") is False

    # But a newer or different version is NOT suppressed
    assert mgr.should_notify_version("v1.3.0") is True


def test_persistence_across_instances(tmp_path):
    state_file = tmp_path / "updates_state.json"
    mgr1 = UpdatePreferenceManager(state_file=state_file)
    mgr1.record_check(timestamp=123456.0)
    mgr1.record_notification("v0.9.0", timestamp=123456.0)
    mgr1.dismiss_version("v0.9.0")
    mgr1.snooze(hours=12.0, now=100000.0)

    # Instantiate second manager with same file
    mgr2 = UpdatePreferenceManager(state_file=state_file)
    assert mgr2.last_check_timestamp == 123456.0
    assert mgr2.last_notified_timestamp == 123456.0
    assert mgr2.last_notified_version == "v0.9.0"
    assert mgr2.dismissed_version == "v0.9.0"
    assert mgr2.dismissed_until == 100000.0 + 12.0 * 3600.0


def test_corrupt_json_recovery(tmp_path):
    state_file = tmp_path / "updates_state.json"
    state_file.write_text("{invalid json content!@#", encoding="utf-8")

    mgr = UpdatePreferenceManager(state_file=state_file)
    # Should safely load defaults without raising an exception
    assert mgr.last_check_timestamp == 0.0
    assert mgr.dismissed_version is None
    assert mgr.can_check_on_boot() is True


def test_instances_for_same_path_share_module_lock(tmp_path):
    state_file = tmp_path / "updates_state.json"
    mgr1 = UpdatePreferenceManager(state_file=state_file)
    mgr2 = UpdatePreferenceManager(state_file=state_file)
    assert mgr1._lock is mgr2._lock


def test_save_uses_pid_tid_unique_tmp_file_and_cleans_up(tmp_path):
    state_file = tmp_path / "updates_state.json"
    mgr = UpdatePreferenceManager(state_file=state_file)
    seen_sources: list[Path] = []
    orig_replace = Path.replace

    def _spy_replace(self_path: Path, target: Path) -> Path:
        seen_sources.append(self_path)
        return orig_replace(self_path, target)

    with patch.object(Path, "replace", _spy_replace):
        mgr.record_check(timestamp=555.0)

    expected_name = f"updates_state.json.{os.getpid()}.{threading.get_ident()}.tmp"
    assert len(seen_sources) == 1
    assert seen_sources[0].name == expected_name
    assert not seen_sources[0].exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_concurrent_instances_preserve_all_updates(tmp_path):
    state_file = tmp_path / "updates_state.json"
    errors: list[Exception] = []

    def _check_worker() -> None:
        try:
            for i in range(15):
                UpdatePreferenceManager(state_file=state_file).record_check(
                    timestamp=1000.0 + i
                )
        except Exception as exc:
            errors.append(exc)

    def _notify_worker() -> None:
        try:
            for i in range(15):
                UpdatePreferenceManager(state_file=state_file).record_notification(
                    f"v1.0.{i}", timestamp=2000.0 + i
                )
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_check_worker)
    t2 = threading.Thread(target=_notify_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    final_mgr = UpdatePreferenceManager(state_file=state_file)
    assert final_mgr.last_check_timestamp == 1014.0
    assert final_mgr.last_notified_version == "v1.0.14"
    assert final_mgr.last_notified_timestamp == 2014.0
    assert list(tmp_path.glob("*.tmp")) == []
