from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from core.ui.app_controller import QtAppController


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


def test_bring_existing_window_to_center_positions_and_focuses_window():
    import win32con

    from main import bring_existing_window_to_center

    with (
        patch("main.win32gui.GetWindowRect", return_value=(100, 100, 740, 600)),
        patch("main.win32api.GetCursorPos", return_value=(500, 500)),
        patch("main.win32api.MonitorFromPoint", return_value=1),
        patch(
            "main.win32api.GetMonitorInfo",
            return_value={"Work": (0, 0, 1920, 1040)},
        ),
        patch("main.win32gui.IsIconic", return_value=False),
        patch("main.win32gui.SetWindowPos") as mock_set_pos,
        patch("main.win32gui.ShowWindow") as mock_show,
        patch("main.win32gui.SetForegroundWindow") as mock_fg,
    ):
        bring_existing_window_to_center(9999)

        mock_show.assert_called_once_with(9999, win32con.SW_SHOW)
        mock_set_pos.assert_called_once_with(
            9999,
            win32con.HWND_TOP,
            640,
            270,
            0,
            0,
            win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        mock_fg.assert_called_once_with(9999)


def test_bring_existing_window_to_center_restores_minimized_window_and_falls_back():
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
