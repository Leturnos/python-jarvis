import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from core.infra.updater import ReleaseInfo
from core.shared.errors import SecurityError
from core.ui.main_window import MainWindow


def _create_settings_tab():
    _ = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()
    window = MainWindow(ui_adapter)
    return window, window.settings_tab


def test_check_updates_does_not_record_check_when_offline():
    _, tab = _create_settings_tab()
    with (
        patch.object(tab.update_mgr, "check_for_updates", return_value=None),
        patch.object(tab.pref_mgr, "record_check") as mock_record,
    ):
        tab._check_updates_sync()

    mock_record.assert_not_called()
    assert "sem conexão" in tab.update_status_label.text()


def test_check_updates_records_check_when_info_present():
    _, tab = _create_settings_tab()
    release = ReleaseInfo(
        version="v1.0.0",
        title="v1.0.0",
        body="",
        html_url="",
        download_url="",
        asset_name="",
        asset_size=0,
        has_update=False,
    )
    with (
        patch.object(tab.update_mgr, "check_for_updates", return_value=release),
        patch.object(tab.pref_mgr, "record_check") as mock_record,
    ):
        tab._check_updates_sync()

    mock_record.assert_called_once()


def test_concurrent_update_checked_does_not_clobber_active_download(tmp_path: Path):
    _, tab = _create_settings_tab()
    initial_release = ReleaseInfo(
        version="v2.0.0",
        title="v2.0.0",
        body="Release",
        html_url="",
        download_url="https://github.com/Leturnos/python-jarvis/releases/download/v2.0.0/Jarvis.zip",
        asset_name="Jarvis.zip",
        asset_size=1024,
        has_update=True,
        checksum_url="https://github.com/Leturnos/python-jarvis/releases/download/v2.0.0/SHA256SUMS.txt",
    )
    competing_release = ReleaseInfo(
        version="v1.0.0",
        title="v1.0.0",
        body="",
        html_url="",
        download_url="",
        asset_name="",
        asset_size=0,
        has_update=False,
    )

    tab._on_update_check_finished(initial_release)
    assert tab._latest_release is initial_release

    download_started = threading.Event()
    allow_finish = threading.Event()
    captured_releases: list[ReleaseInfo] = []
    extracted_dir = tmp_path / "extracted"
    extracted_dir.mkdir()

    def _blocking_download(release: ReleaseInfo, progress_callback=None) -> Path:
        captured_releases.append(release)
        download_started.set()
        allow_finish.wait(timeout=5.0)
        return tmp_path / "update.zip"

    received_restart_paths: list[Path] = []
    tab.update_restart_requested.connect(lambda p: received_restart_paths.append(p))

    with (
        patch.object(
            tab.update_mgr, "download_and_verify", side_effect=_blocking_download
        ),
        patch.object(tab.update_mgr, "extract_archive", return_value=extracted_dir),
    ):
        tab._download_and_apply_update()
        assert download_started.wait(timeout=2.0)
        assert tab._is_downloading_update is True

        # Simulate concurrent boot/background update_checked signal arriving mid-download
        tab.update_checked.emit(competing_release)
        tab.update_checked.emit(None)
        QApplication.processEvents()

        # Active download state and _latest_release must remain untouched
        assert tab._latest_release is initial_release
        assert not tab.check_update_btn.isEnabled()
        assert not tab.apply_update_btn.isEnabled()

        allow_finish.set()

        # Pump Qt event loop until worker emits update_download_finished
        for _ in range(50):
            QApplication.processEvents()
            if received_restart_paths:
                break
            threading.Event().wait(0.02)

    assert captured_releases == [initial_release]
    assert received_restart_paths == [extracted_dir]
    assert tab._is_downloading_update is False


def test_update_failed_resets_is_downloading_update_flag():
    _, tab = _create_settings_tab()
    tab._is_downloading_update = True
    with patch("core.ui.tabs.settings_tab.show_error"):
        tab._on_update_failed("Erro simulado")
    assert tab._is_downloading_update is False
    assert tab.check_update_btn.isEnabled()
    assert tab.apply_update_btn.isEnabled()


def test_concurrent_check_failure_does_not_clobber_active_download(tmp_path: Path):
    _, tab = _create_settings_tab()
    initial_release = ReleaseInfo(
        version="v2.0.0",
        title="v2.0.0",
        body="Release",
        html_url="",
        download_url="https://github.com/Leturnos/python-jarvis/releases/download/v2.0.0/Jarvis.zip",
        asset_name="Jarvis.zip",
        asset_size=1024,
        has_update=True,
        checksum_url="https://github.com/Leturnos/python-jarvis/releases/download/v2.0.0/SHA256SUMS.txt",
    )
    tab._on_update_check_finished(initial_release)
    assert not tab.apply_update_btn.isHidden()

    check_started = threading.Event()
    allow_check_fail = threading.Event()
    download_started = threading.Event()
    allow_download_finish = threading.Event()
    extracted_dir = tmp_path / "extracted"
    extracted_dir.mkdir()

    def _failing_check() -> ReleaseInfo | None:
        check_started.set()
        allow_check_fail.wait(timeout=5.0)
        raise SecurityError("Metadata check failed")

    def _blocking_download(release: ReleaseInfo, progress_callback=None) -> Path:
        download_started.set()
        allow_download_finish.wait(timeout=5.0)
        return tmp_path / "update.zip"

    received_restart_paths: list[Path] = []
    tab.update_restart_requested.connect(lambda p: received_restart_paths.append(p))

    with (
        patch.object(tab.update_mgr, "check_for_updates", side_effect=_failing_check),
        patch.object(
            tab.update_mgr, "download_and_verify", side_effect=_blocking_download
        ),
        patch.object(tab.update_mgr, "extract_archive", return_value=extracted_dir),
        patch("core.ui.tabs.settings_tab.show_error") as mock_show_error,
    ):
        tab._on_check_update_clicked()
        assert check_started.wait(timeout=2.0)

        # User starts download while background check is still in flight
        tab._download_and_apply_update()
        assert download_started.wait(timeout=2.0)
        assert tab._is_downloading_update is True
        assert not tab.update_progress_bar.isHidden()

        # Now the in-flight check fails with an exception
        allow_check_fail.set()
        for _ in range(30):
            QApplication.processEvents()
            threading.Event().wait(0.01)

        # Active download must NOT be clobbered by the check failure
        assert tab._is_downloading_update is True
        assert not tab.apply_update_btn.isEnabled()
        assert not tab.check_update_btn.isEnabled()
        assert not tab.update_progress_bar.isHidden()
        assert tab._latest_release is initial_release
        mock_show_error.assert_not_called()

        allow_download_finish.set()
        for _ in range(50):
            QApplication.processEvents()
            if received_restart_paths:
                break
            threading.Event().wait(0.02)

    assert received_restart_paths == [extracted_dir]
    assert tab._is_downloading_update is False


def test_update_check_failed_when_idle_reenables_check_button_only():
    _, tab = _create_settings_tab()
    tab.check_update_btn.setEnabled(False)
    with patch("core.ui.tabs.settings_tab.show_error") as mock_show_error:
        tab.update_check_failed.emit("Erro de rede")
        QApplication.processEvents()
    assert tab.check_update_btn.isEnabled()
    assert "Erro de rede" in tab.update_status_label.text()
    mock_show_error.assert_called_once()
