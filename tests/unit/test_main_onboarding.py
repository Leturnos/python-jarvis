from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from core.ui.app_controller import QtAppController


@pytest.fixture(autouse=True)
def _disable_boot_update_thread():
    with patch.object(QtAppController, "_start_boot_update_check"):
        yield


def test_onboarding_mode_triggers_settings_tab_focus():
    app = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()
    tray_adapter = MagicMock()

    with patch("core.ui.app_controller.show_warning") as mock_warning:
        with patch(
            "core.ui.app_controller.config", {"llm": {"active_provider": "gemini"}}
        ):
            controller = QtAppController(app, ui_adapter, tray_adapter, onboarding=True)

            assert controller.main_window.isVisible() is True
            assert (
                controller.main_window.stacked_widget.currentWidget()
                == controller.main_window.settings_tab
            )
            mock_warning.assert_called_once()
            args, kwargs = mock_warning.call_args
            assert "Gemini" in args[1]
            assert kwargs["parent"] == controller.main_window.settings_tab


def test_first_run_with_existing_key_shows_welcome_success():
    app = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()
    tray_adapter = MagicMock()

    with patch("core.ui.app_controller.show_success") as mock_success:
        with patch(
            "core.ui.app_controller.config", {"llm": {"active_provider": "gemini"}}
        ):
            controller = QtAppController(
                app, ui_adapter, tray_adapter, onboarding=False, first_run=True
            )

            assert controller.main_window.isVisible() is True
            mock_success.assert_called_once()
            args, kwargs = mock_success.call_args
            assert args[0] == "Bem-vindo ao Jarvis!"
            assert "Gemini" in args[1]
            assert kwargs["parent"] == controller.main_window.status_tab


def test_bring_existing_window_to_center_posts_native_activate_message():
    from core.shared.constants import JARVIS_ACTIVATE_MESSAGE_NAME
    from main import bring_existing_window_to_center

    with (
        patch("main.win32process.GetWindowThreadProcessId", return_value=(1, 4321)),
        patch("main.ctypes.windll.user32.AllowSetForegroundWindow") as mock_allow_fg,
        patch("main.win32gui.RegisterWindowMessage", return_value=0xC123) as mock_reg,
        patch("main.win32gui.PostMessage") as mock_post,
        patch("main.win32gui.ShowWindow") as mock_show,
        patch("main.win32gui.SetWindowPos") as mock_set_pos,
    ):
        bring_existing_window_to_center(9999)

        mock_reg.assert_called_once_with(JARVIS_ACTIVATE_MESSAGE_NAME)
        mock_allow_fg.assert_called_once_with(4321)
        mock_post.assert_called_once_with(9999, 0xC123, 0, 0)
        # Must NOT bypass Qt visibility with raw cross-process ShowWindow/SetWindowPos
        mock_show.assert_not_called()
        mock_set_pos.assert_not_called()


def test_bring_existing_window_to_center_falls_back_when_post_message_fails():
    import win32con

    from main import bring_existing_window_to_center

    state = {"restored": False}

    def fake_show(_hwnd: int, cmd: int) -> bool:
        if cmd == win32con.SW_RESTORE:
            state["restored"] = True
        return True

    def fake_get_rect(_hwnd: int) -> tuple[int, int, int, int]:
        if not state["restored"]:
            return (-32000, -32000, -31840, -31972)
        return (0, 0, 640, 500)

    with (
        patch("main.win32gui.RegisterWindowMessage", return_value=0xC123),
        patch("main.win32gui.PostMessage", side_effect=OSError("post failed")),
        patch("main.win32gui.GetWindowRect", side_effect=fake_get_rect),
        patch("main.win32api.GetCursorPos", side_effect=RuntimeError("no cursor")),
        patch(
            "main.win32api.GetSystemMetrics",
            side_effect=lambda m: 1920 if m == win32con.SM_CXSCREEN else 1080,
        ),
        patch("main.win32gui.IsIconic", return_value=True),
        patch("main.win32gui.SetWindowPos") as mock_set_pos,
        patch("main.win32gui.ShowWindow", side_effect=fake_show) as mock_show,
        patch("main.win32gui.SetForegroundWindow") as mock_fg,
    ):
        bring_existing_window_to_center(8888)

        mock_show.assert_called_once_with(8888, win32con.SW_RESTORE)
        mock_set_pos.assert_called_once_with(
            8888,
            win32con.HWND_TOP,
            640,
            290,
            0,
            0,
            win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        mock_fg.assert_called_once_with(8888)


def test_main_window_native_activate_message_wakes_hidden_window():
    import ctypes
    import ctypes.wintypes

    app = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()
    tray_adapter = MagicMock()

    controller = QtAppController(app, ui_adapter, tray_adapter)
    controller.main_window.hide()
    app.processEvents()
    assert controller.main_window.isVisible() is False

    msg = ctypes.wintypes.MSG()
    msg.message = controller.main_window._activate_msg_id
    assert msg.message != 0

    handled, result = controller.main_window.nativeEvent(
        b"windows_generic_MSG", ctypes.addressof(msg)
    )
    assert handled is True
    assert result == 0

    app.processEvents()
    assert controller.main_window.isVisible() is True
    controller.main_window.hide()


def test_run_controller_loop_skips_quit_app_on_normal_stop():
    import threading

    from main import run_controller_loop

    stop_event = threading.Event()
    controller = MagicMock()
    controller.start.side_effect = stop_event.set
    app_controller = MagicMock()

    run_controller_loop(controller, stop_event, app_controller)

    controller.start.assert_called_once()
    app_controller.quit_app.assert_not_called()


def test_run_controller_loop_calls_quit_app_on_unexpected_crash():
    import threading

    from main import run_controller_loop

    stop_event = threading.Event()
    controller = MagicMock()
    controller.start.side_effect = RuntimeError("backend crash")
    app_controller = MagicMock()

    run_controller_loop(controller, stop_event, app_controller)

    controller.start.assert_called_once()
    app_controller.quit_app.assert_called_once()


def test_resolve_startup_api_key_does_not_overwrite_keyring_with_stale_env(
    tmp_path, monkeypatch
):
    from main import _resolve_startup_api_key

    (tmp_path / ".env").write_text("GEMINI_API_KEY=stale_env_key\n", encoding="utf-8")
    monkeypatch.setattr("main.get_app_root", lambda: tmp_path)
    monkeypatch.setattr(
        "main.KeyringManager.get_secret",
        staticmethod(lambda _s, _u: "fresh_keyring_key"),
    )
    set_mock = MagicMock(return_value=True)
    monkeypatch.setattr("main.KeyringManager.set_secret", set_mock)

    onboarding = _resolve_startup_api_key("gemini")
    assert onboarding is False
    set_mock.assert_not_called()


def test_resolve_startup_api_key_migrates_env_when_keyring_empty(tmp_path, monkeypatch):
    from main import _resolve_startup_api_key

    (tmp_path / ".env").write_text("GEMINI_API_KEY=env_key_123\n", encoding="utf-8")
    monkeypatch.setattr("main.get_app_root", lambda: tmp_path)
    monkeypatch.setattr(
        "main.KeyringManager.get_secret", staticmethod(lambda _s, _u: None)
    )
    set_mock = MagicMock(return_value=True)
    monkeypatch.setattr("main.KeyringManager.set_secret", set_mock)

    onboarding = _resolve_startup_api_key("gemini")
    assert onboarding is False
    set_mock.assert_called_once_with("python-jarvis", "GEMINI_API_KEY", "env_key_123")


def test_bring_existing_window_to_center_skips_post_message_for_console_fallback():
    import win32con

    from main import bring_existing_window_to_center

    with (
        patch("main.win32gui.PostMessage") as mock_post,
        patch("main.win32gui.IsIconic", return_value=False),
        patch("main.win32gui.GetWindowRect", return_value=(0, 0, 640, 480)),
        patch("main.win32api.GetCursorPos", side_effect=RuntimeError("no cursor")),
        patch(
            "main.win32api.GetSystemMetrics",
            side_effect=lambda m: 1920 if m == win32con.SM_CXSCREEN else 1080,
        ),
        patch("main.win32gui.ShowWindow") as mock_show,
        patch("main.win32gui.SetWindowPos") as mock_pos,
        patch("main.win32gui.SetForegroundWindow") as mock_fg,
    ):
        bring_existing_window_to_center(7777, use_qt_message=False)

    mock_post.assert_not_called()
    mock_show.assert_called_once_with(7777, win32con.SW_SHOW)
    mock_pos.assert_called_once()
    mock_fg.assert_called_once_with(7777)


def test_main_closes_audio_and_tts_when_wakeword_model_missing(tmp_path, monkeypatch):
    import sys

    import main

    mock_pa = MagicMock()
    mock_stream = MagicMock()
    mock_tts = MagicMock()
    mock_mutex = MagicMock()

    monkeypatch.setattr(sys, "argv", ["main.py"])
    monkeypatch.setattr(main, "get_app_root", lambda: tmp_path)
    monkeypatch.setattr(main.os, "chdir", lambda _p: None)
    monkeypatch.setattr(main, "is_first_run", lambda: False)
    monkeypatch.setattr(main, "_resolve_startup_api_key", lambda _p: False)
    monkeypatch.setattr(main, "CreateMutex", lambda *_a: mock_mutex)
    monkeypatch.setattr(main, "GetLastError", lambda: 0)
    monkeypatch.setattr(main, "TTSEngine", lambda _cfg: mock_tts)
    monkeypatch.setattr(main, "WindowManager", MagicMock)
    monkeypatch.setattr(main, "StepExecutor", MagicMock)
    monkeypatch.setattr(main, "PlanBuilder", MagicMock)
    monkeypatch.setattr(main, "AudioCueManager", MagicMock)
    monkeypatch.setattr(main, "ActionDispatcher", MagicMock)
    monkeypatch.setattr(
        main, "try_open_audio_stream", lambda _cfg: (mock_pa, mock_stream)
    )
    monkeypatch.setattr(main, "load_wakeword_model", lambda _cfg: (None, []))
    monkeypatch.setattr(main, "QApplication", MagicMock())
    monkeypatch.setattr(main.QMessageBox, "critical", MagicMock())

    with patch("main.terminate_pyaudio") as mock_term_pa:
        with pytest.raises(SystemExit) as exc_info:
            main.main()
        assert exc_info.value.code == 1
        mock_term_pa.assert_called_once_with(mock_pa)

    mock_stream.stop_stream.assert_called_once()
    mock_stream.close.assert_called_once()
    mock_tts.stop.assert_called_once()


def test_main_passes_trim_uses_mutex_close_and_sets_console_restype(
    tmp_path, monkeypatch
):
    import ctypes
    import sys

    import main

    mock_mutex_1 = MagicMock()
    mock_mutex_2 = MagicMock()
    mock_app = MagicMock()
    mock_app.exec.return_value = 0
    mock_get_console = MagicMock(return_value=0)
    mock_mem_monitor_cls = MagicMock()
    fake_cfg = {
        "llm": {"active_provider": "gemini"},
        "runtime": {
            "memory_monitor": {
                "interval_seconds": 30,
                "threshold_mb": 400.0,
                "enable_working_set_trim": False,
            }
        },
    }

    monkeypatch.setattr(sys, "argv", ["main.py", "--restart", "--hidden"])
    monkeypatch.setattr(main, "config", fake_cfg)
    monkeypatch.setattr(main, "get_app_root", lambda: tmp_path)
    monkeypatch.setattr(main.os, "chdir", lambda _p: None)
    monkeypatch.setattr(main, "is_first_run", lambda: False)
    monkeypatch.setattr(main, "_resolve_startup_api_key", lambda _p: False)
    monkeypatch.setattr(
        main, "CreateMutex", MagicMock(side_effect=[mock_mutex_1, mock_mutex_2])
    )
    monkeypatch.setattr(main, "GetLastError", MagicMock(side_effect=[183, 0]))
    monkeypatch.setattr(main, "ERROR_ALREADY_EXISTS", 183)
    monkeypatch.setattr(main.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        main.ctypes.windll.kernel32, "GetConsoleWindow", mock_get_console
    )
    monkeypatch.setattr(main, "TTSEngine", MagicMock())
    monkeypatch.setattr(main, "WindowManager", MagicMock)
    monkeypatch.setattr(main, "StepExecutor", MagicMock)
    monkeypatch.setattr(main, "PlanBuilder", MagicMock)
    monkeypatch.setattr(main, "AudioCueManager", MagicMock)
    monkeypatch.setattr(main, "ActionDispatcher", MagicMock)
    monkeypatch.setattr(main, "try_open_audio_stream", lambda _cfg: (None, None))
    monkeypatch.setattr(
        main, "load_wakeword_model", lambda _cfg: (MagicMock(), ["hey_jarvis"])
    )
    monkeypatch.setattr(main, "QApplication", MagicMock(return_value=mock_app))
    monkeypatch.setattr(main, "JarvisUIAdapter", MagicMock())
    monkeypatch.setattr(main, "JarvisNotifier", MagicMock())
    monkeypatch.setattr(main, "JarvisTrayAdapter", MagicMock())
    monkeypatch.setattr(main, "init_security_dialog_manager", MagicMock())
    monkeypatch.setattr(main.qdarktheme, "setup_theme", MagicMock())
    monkeypatch.setattr(main, "QtAppController", MagicMock())
    monkeypatch.setattr(main, "JarvisController", MagicMock())
    monkeypatch.setattr(main, "MemoryMonitor", mock_mem_monitor_cls)
    monkeypatch.setattr(main, "command_worker", MagicMock())
    monkeypatch.setattr(main, "run_controller_loop", MagicMock())
    monkeypatch.setattr(main.os, "_exit", MagicMock())

    with patch.object(
        main.ctypes.windll.kernel32, "CloseHandle", MagicMock()
    ) as mock_close_handle:
        main.main()
        mock_close_handle.assert_not_called()

    mock_mutex_1.Close.assert_called_once()
    assert mock_get_console.restype == ctypes.c_void_p
    mock_mem_monitor_cls.assert_called_once_with(
        interval_seconds=30,
        threshold_mb=400.0,
        enable_trim=False,
    )
