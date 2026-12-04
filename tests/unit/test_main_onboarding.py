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
