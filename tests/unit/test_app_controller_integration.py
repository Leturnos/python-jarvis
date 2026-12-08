from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtWidgets import QApplication

from core.ui.app_controller import QtAppController


@pytest.fixture(autouse=True)
def _disable_boot_update_thread():
    with patch.object(QtAppController, "_start_boot_update_check"):
        yield


def test_app_controller_initialization():
    app = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()

    tray_adapter = MagicMock()

    controller = QtAppController(app, ui_adapter, tray_adapter)

    assert controller.voice_overlay is not None
    assert hasattr(controller, "voice_overlay")


def test_tray_menu_has_command_palette_action():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    controller.tray_adapter.mute_until = 0.0
    controller.command_palette = MagicMock()

    assert hasattr(controller, "palette_action")
    assert "Paleta de Comandos" in controller.palette_action.text()

    # Verify _update_menu_states dynamically updates the hotkey label
    with patch(
        "core.ui.app_controller.config",
        {"command_palette": {"key": "ctrl+alt+k"}, "llm": {}},
    ):
        controller._update_menu_states()
        assert "Paleta de Comandos (Ctrl+Alt+K)..." == controller.palette_action.text()

    controller.palette_action.trigger()
    controller.command_palette.show.assert_called_once()


def test_tray_menu_actions_and_labels_in_portuguese():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())

    # Check primary actions
    assert controller.show_action.text() == "Exibir Painel"
    assert "Paleta de Comandos" in controller.palette_action.text()
    assert controller.active_action.text() == "Ouvindo (Ativo)"
    assert controller.suspended_action.text() == "Em Espera (Pausado)"
    assert controller.autostart_action.text() == "Iniciar com o Windows"

    # Check quit action
    quit_actions = [a for a in controller.tray_menu.actions() if a.text() == "Sair"]
    assert len(quit_actions) == 1

    # Check mute submenu and options
    assert controller.mute_menu.title() == "Silenciar por..."
    assert controller.mute_30m.text() == "30 minutos"
    assert controller.mute_1h.text() == "1 hora"
    assert controller.mute_3h.text() == "3 horas"

    # Check provider submenu
    assert controller.provider_menu.title() == "Provedor de IA"


def test_switch_provider_missing_key_notification_in_portuguese():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    controller.tray_adapter.mute_until = 0.0

    with (
        patch(
            "core.ui.app_controller.KeyringManager.validate_provider_key",
            return_value=False,
        ),
        patch("core.ui.app_controller.JarvisNotifier") as mock_notifier_cls,
    ):
        controller._switch_provider("openai")

    mock_notifier_cls.return_value.notify.assert_called_once()
    args, kwargs = mock_notifier_cls.return_value.notify.call_args
    assert args == (
        "Jarvis",
        "Chave de API de OpenAI não configurada. Clique para configurar.",
    )
    assert kwargs["duration"] == 4
    assert kwargs["level"] == "warning"
    assert callable(kwargs["on_click"])

    with patch.object(controller, "show_window"):
        kwargs["on_click"]()
    settings_tab = controller.main_window.settings_tab
    assert controller.main_window.stacked_widget.currentWidget() is settings_tab
    assert settings_tab.sub_stack.currentWidget() is settings_tab.pane_ai_keys
    assert (
        settings_tab.providers[settings_tab.provider_combo.currentIndex()] == "openai"
    )


def test_start_command_palette_skips_keyboard_hook_for_pollable_hotkey():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    with patch("keyboard.add_hotkey") as mock_add_hotkey:
        with patch(
            "core.ui.app_controller.config",
            {"command_palette": {"key": "ctrl+shift+space"}},
        ):
            controller.start_command_palette(MagicMock())
            mock_add_hotkey.assert_not_called()
            assert controller._cp_hotkey == "ctrl+shift+space"


def test_start_command_palette_uses_keyboard_hook_fallback_for_unmapped_key():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    with patch("keyboard.add_hotkey") as mock_add_hotkey:
        with patch(
            "core.ui.app_controller.config",
            {"command_palette": {"key": "ctrl+shift+print screen"}},
        ):
            controller.start_command_palette(MagicMock())
            mock_add_hotkey.assert_called_once_with(
                "ctrl+shift+print screen", controller.command_palette.show
            )


def test_app_controller_onboarding_mode():
    app = QApplication.instance() or QApplication([])
    ui_adapter = MagicMock()
    ui_adapter.wakeword_name = "Hey Jarvis"
    ui_adapter.visual_state_updated.connect = MagicMock()
    tray_adapter = MagicMock()

    with patch("core.ui.app_controller.show_warning") as mock_warning:
        controller = QtAppController(app, ui_adapter, tray_adapter, onboarding=True)

        assert controller.main_window.isVisible() is True
        assert (
            controller.main_window.pivot.currentRouteKey() == "settings"
            or controller.main_window.pivot.currentItem()
            == controller.main_window.pivot.items["settings"]
        )
        assert (
            controller.main_window.stacked_widget.currentWidget()
            == controller.main_window.settings_tab
        )
        mock_warning.assert_called_once()
        args, kwargs = mock_warning.call_args
        assert args[0] == "Bem-vindo ao Jarvis!"
        assert kwargs["parent"] == controller.main_window.settings_tab


def test_quit_app_hides_tray_icon_first():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    call_order: list[str] = []

    controller.tray_icon.hide = MagicMock(
        side_effect=lambda: call_order.append("tray_hide")
    )
    if controller.stop_event is None:
        controller.stop_event = MagicMock()
    controller.stop_event.set = MagicMock(
        side_effect=lambda: call_order.append("stop_event_set")
    )
    controller.voice_overlay.hide = MagicMock(
        side_effect=lambda: call_order.append("voice_overlay_hide")
    )
    controller.main_window.hide = MagicMock(
        side_effect=lambda: call_order.append("main_window_hide")
    )

    with patch("os._exit") as mock_exit:
        controller.quit_app()
        mock_exit.assert_called_once_with(0)

    assert len(call_order) > 0
    assert call_order[0] == "tray_hide"


def test_boot_update_check_suppressed_when_rate_limited():
    app = QApplication.instance() or QApplication([])
    with patch(
        "core.ui.app_controller.config", {"updates": {"check_on_boot": True}, "llm": {}}
    ):
        with patch("core.ui.app_controller.UpdatePreferenceManager") as mock_pref_cls:
            mock_pref = mock_pref_cls.return_value
            mock_pref.can_check_on_boot.return_value = False

            with patch("core.ui.app_controller.UpdateManager") as mock_upd_cls:
                with patch.object(QtAppController, "_start_boot_update_check"):
                    controller = QtAppController(app, MagicMock(), MagicMock())
                    controller._run_boot_update_check()
                    mock_upd_cls.return_value.check_for_updates.assert_not_called()


def test_boot_update_check_does_not_lock_out_when_offline():
    app = QApplication.instance() or QApplication([])
    with patch(
        "core.ui.app_controller.config", {"updates": {"check_on_boot": True}, "llm": {}}
    ):
        with patch("core.ui.app_controller.UpdatePreferenceManager") as mock_pref_cls:
            mock_pref = mock_pref_cls.return_value
            mock_pref.can_check_on_boot.return_value = True

            with patch("core.ui.app_controller.UpdateManager") as mock_upd_cls:
                mock_upd_cls.return_value.check_for_updates.return_value = None
                with patch.object(QtAppController, "_start_boot_update_check"):
                    controller = QtAppController(app, MagicMock(), MagicMock())
                    controller._run_boot_update_check()
                    # Must not record check timestamp on failure so next boot can retry
                    mock_pref.record_check.assert_not_called()


def test_boot_update_check_notifies_user_when_allowed():
    app = QApplication.instance() or QApplication([])
    from core.infra.updater import ReleaseInfo

    info = ReleaseInfo(
        version="v999.0.0",
        title="v999.0.0",
        body="Notas",
        html_url="",
        download_url="https://example.com/asset.zip",
        asset_name="asset.zip",
        asset_size=1024,
        has_update=True,
    )

    with patch(
        "core.ui.app_controller.config", {"updates": {"check_on_boot": True}, "llm": {}}
    ):
        with patch("core.ui.app_controller.UpdatePreferenceManager") as mock_pref_cls:
            mock_pref = mock_pref_cls.return_value
            mock_pref.can_check_on_boot.return_value = True
            mock_pref.should_notify_version.return_value = True

            with patch("core.ui.app_controller.UpdateManager") as mock_upd_cls:
                mock_upd_cls.return_value.check_for_updates.return_value = info
                with patch(
                    "core.ui.app_controller.is_screen_locked", return_value=False
                ):
                    with patch.object(QtAppController, "_start_boot_update_check"):
                        controller = QtAppController(app, MagicMock(), MagicMock())
                        controller._show_update_notification = MagicMock()
                        controller._run_boot_update_check()

                        mock_pref.record_check.assert_called_once()
                        mock_pref.record_notification.assert_called_once_with(
                            "v999.0.0"
                        )
                        controller._show_update_notification.assert_called_once_with(
                            info
                        )


def test_boot_update_check_waits_for_lock_screen_before_notifying():
    app = QApplication.instance() or QApplication([])
    from core.infra.updater import ReleaseInfo

    info = ReleaseInfo(
        version="v999.0.0",
        title="v999.0.0",
        body="Notas",
        html_url="",
        download_url="https://example.com/asset.zip",
        asset_name="asset.zip",
        asset_size=1024,
        has_update=True,
    )

    with patch(
        "core.ui.app_controller.config", {"updates": {"check_on_boot": True}, "llm": {}}
    ):
        with patch("core.ui.app_controller.UpdatePreferenceManager") as mock_pref_cls:
            mock_pref = mock_pref_cls.return_value
            mock_pref.can_check_on_boot.return_value = True
            mock_pref.should_notify_version.return_value = True

            with patch("core.ui.app_controller.UpdateManager") as mock_upd_cls:
                mock_upd_cls.return_value.check_for_updates.return_value = info
                with patch(
                    "core.ui.app_controller.is_screen_locked",
                    side_effect=[True, True, False],
                ) as mock_locked:
                    with patch("core.ui.app_controller.time.sleep") as mock_sleep:
                        with patch.object(QtAppController, "_start_boot_update_check"):
                            controller = QtAppController(app, MagicMock(), MagicMock())
                            controller._show_update_notification = MagicMock()
                            controller._run_boot_update_check()

                            assert mock_locked.call_count == 3
                            assert mock_sleep.call_count >= 2
                            mock_pref.record_notification.assert_called_once_with(
                                "v999.0.0"
                            )
                            controller._show_update_notification.assert_called_once_with(
                                info
                            )


def test_clicking_update_notification_focuses_and_pulses_update_section():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        controller._on_update_tray_message_clicked()

        settings_tab = controller.main_window.settings_tab
        assert settings_tab.sub_stack.currentWidget() == settings_tab.pane_sys_upd
        settings_tab._start_update_pulse()
        assert "#4cc2ff" in settings_tab.check_update_btn.styleSheet()
        if hasattr(settings_tab, "_update_pulse_timer"):
            settings_tab._update_pulse_timer.stop()


def test_app_controller_applies_update_and_quits(tmp_path):
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())

    extracted_dir = tmp_path / "extracted_update"
    extracted_dir.mkdir()

    with patch(
        "core.infra.updater.UpdateManager.apply_update_and_restart"
    ) as mock_apply:
        controller.apply_update_and_restart(extracted_dir)
        mock_apply.assert_called_once_with(
            source_dir=extracted_dir,
            exit_callback=controller.quit_app,
        )


def test_minimized_to_tray_message_routes_through_jarvis_notifier():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        with patch("core.ui.app_controller.JarvisNotifier") as mock_notifier_cls:
            controller._show_minimized_message()
            # Calling twice must only notify once
            controller._show_minimized_message()

        mock_notifier_cls.return_value.notify.assert_called_once_with(
            "Jarvis",
            "O Jarvis continua rodando em segundo plano.",
            duration=3,
            level="info",
        )


def test_quit_app_does_not_trigger_minimized_to_tray_notification():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        with (
            patch("os._exit"),
            patch("core.ui.app_controller.JarvisNotifier") as mock_notifier_cls,
        ):
            controller.quit_app()
            mock_notifier_cls.return_value.notify.assert_not_called()


def test_show_window_centers_main_window_on_screen():
    from PySide6.QtCore import QRect

    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        fake_screen = MagicMock()
        fake_screen.availableGeometry.return_value = QRect(0, 0, 1920, 1040)

        with patch(
            "core.ui.main_window.QGuiApplication.screenAt", return_value=fake_screen
        ):
            controller.main_window.move(10, 10)
            controller.show_window()
            assert (
                controller.main_window.x()
                == (1920 - controller.main_window.width()) // 2
            )
            assert (
                controller.main_window.y()
                == (1040 - controller.main_window.height()) // 2
            )
            controller.main_window.hide()


def test_quit_app_is_idempotent_and_ignores_reentrant_calls():
    import threading

    app = QApplication.instance() or QApplication([])
    stop_event = threading.Event()
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(
            app, MagicMock(), MagicMock(), stop_event=stop_event
        )
        controller.tray_icon.hide = MagicMock()
        controller.main_window.hide = MagicMock()

        with patch("os._exit") as mock_exit:
            controller.quit_app()
            # Re-entrant calls from both main thread and background thread must be ignored
            controller.quit_app()
            worker = threading.Thread(target=controller.quit_app)
            worker.start()
            worker.join(timeout=2.0)

        controller.tray_icon.hide.assert_called_once()
        mock_exit.assert_called_once_with(0)


def test_quit_app_from_background_thread_marshals_to_main_thread():
    import threading

    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        called_threads: list[threading.Thread] = []
        controller.tray_icon.hide = MagicMock(
            side_effect=lambda: called_threads.append(threading.current_thread())
        )
        controller.main_window.hide = MagicMock(
            side_effect=lambda: called_threads.append(threading.current_thread())
        )

        with patch("os._exit") as mock_exit:
            try:
                bg_thread = threading.Thread(target=controller.quit_app)
                bg_thread.start()
                bg_thread.join(timeout=2.0)

                # Background thread must NEVER touch Qt widgets directly
                assert called_threads == []
                mock_exit.assert_not_called()

                # Processing queued Qt signal on main GUI thread performs teardown cleanly
                app.processEvents()

                assert len(called_threads) >= 2
                assert all(t is threading.main_thread() for t in called_threads)
                mock_exit.assert_called_once_with(0)
                assert controller._quit_watchdog is None
            finally:
                if hasattr(controller, "_cancel_quit_watchdog"):
                    controller._cancel_quit_watchdog()


def test_quit_app_skips_keyboard_unhook_when_no_hook_registered():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        with (
            patch("keyboard.unhook_all") as mock_unhook,
            patch("os._exit") as mock_exit,
        ):
            controller.quit_app()
            mock_unhook.assert_not_called()
            mock_exit.assert_called_once_with(0)


def test_quit_app_calls_keyboard_unhook_only_when_hook_registered():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        controller._cp_hook_registered = True
        with (
            patch("keyboard.unhook_all") as mock_unhook,
            patch("os._exit") as mock_exit,
        ):
            controller.quit_app()
            mock_unhook.assert_called_once()
            mock_exit.assert_called_once_with(0)


def test_quit_app_watchdog_guarantees_exit_when_teardown_stalls():
    import threading

    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        controller._QUIT_WATCHDOG_TIMEOUT_SEC = 0.05
        watchdog_fired = threading.Event()

        def fake_exit(code: int) -> None:
            if code == 0:
                watchdog_fired.set()

        def stalled_hide() -> None:
            # Simulate a Win32/Qt teardown hang; unblock once watchdog fires
            watchdog_fired.wait(timeout=2.0)

        controller.main_window.hide = MagicMock(side_effect=stalled_hide)

        with patch("os._exit", side_effect=fake_exit) as mock_exit:
            controller.quit_app()

        assert watchdog_fired.is_set()
        assert mock_exit.call_count >= 1
        assert controller._quit_watchdog is None


def test_restart_application_sets_quitting_and_skips_unused_keyboard_unhook():
    app = QApplication.instance() or QApplication([])
    with patch.object(QtAppController, "_start_boot_update_check"):
        controller = QtAppController(app, MagicMock(), MagicMock())
        controller._cp_poll_timer = MagicMock()

        with (
            patch("keyboard.unhook_all") as mock_unhook,
            patch("core.ui.app_controller.subprocess.Popen") as mock_popen,
            patch("os._exit") as mock_exit,
        ):
            controller.restart_application()
            # Subsequent re-entrant quit_app must be ignored
            controller.quit_app()

            assert controller._is_quitting is True
            mock_unhook.assert_not_called()
            controller._cp_poll_timer.stop.assert_called_once()
            mock_popen.assert_called_once()
            assert "--restart" in mock_popen.call_args[0][0]
            mock_exit.assert_called_once_with(0)
            assert controller._quit_watchdog is None


def test_settings_tab_command_palette_hotkey_rebinds_live():
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    controller.start_command_palette(MagicMock())
    controller.main_window.settings_tab.command_palette_hotkey_changed.emit(
        "ctrl+alt+k"
    )
    assert controller._cp_hotkey == "ctrl+alt+k"


def test_tray_provider_switch_preserves_activation_manager_config_ref(monkeypatch):
    import time

    from core.infra.config import config

    monkeypatch.setitem(
        config.setdefault("llm", {}),
        "active_provider",
        config.get("llm", {}).get("active_provider", "openrouter"),
    )
    app = QApplication.instance() or QApplication([])
    controller = QtAppController(app, MagicMock(), MagicMock())
    va_ref = config["voice_activation"]

    with (
        patch(
            "core.ui.app_controller.KeyringManager.validate_provider_key",
            return_value=True,
        ),
        patch("core.ui.app_controller.LiteLLMProvider") as mock_prov_cls,
        patch("core.ui.app_controller.update_yaml_active_provider"),
        patch("core.ui.app_controller.llm_agent.reinit_provider"),
        patch("core.ui.app_controller.JarvisNotifier"),
    ):
        mock_prov_cls.return_value.test_connection.return_value = True
        controller._switch_provider("gemini")
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)

    assert config["voice_activation"] is va_ref


def test_onboarding_selects_ai_keys_sub_tab():
    from core.shared.constants import DEFAULT_PROVIDER

    app = QApplication.instance() or QApplication([])
    with (
        patch("core.ui.app_controller.config", {"llm": {}}),
        patch("core.ui.app_controller.show_warning") as mock_warn,
    ):
        ctrl = QtAppController(app, MagicMock(), MagicMock(), onboarding=True)
    assert (
        ctrl.main_window.settings_tab.sub_stack.currentWidget()
        is ctrl.main_window.settings_tab.pane_ai_keys
    )
    assert (
        DEFAULT_PROVIDER.capitalize() in mock_warn.call_args[0][1]
        or "OpenRouter" in mock_warn.call_args[0][1]
    )


def test_tray_message_clicked_routes_through_single_shot_callback():
    from core.infra.updater import ReleaseInfo

    app = QApplication.instance() or QApplication([])
    ctrl = QtAppController(app, MagicMock(), MagicMock())
    info = ReleaseInfo(
        version="2.0.0",
        title="Release 2.0",
        body="",
        html_url="",
        download_url="",
        asset_name="",
        asset_size=0,
        has_update=True,
    )
    with (
        patch("core.ui.app_controller.is_screen_locked", return_value=False),
        patch.object(ctrl, "show_window") as mock_show,
    ):
        ctrl.main_window.hide()
        ctrl._show_update_notification(info)
        # Simulating unrelated tray notification must clear update callback
        ctrl._show_minimized_message()
        ctrl.tray_icon.messageClicked.emit()
        app.processEvents()
        mock_show.assert_not_called()


def test_is_physical_hotkey_pressed_ignores_altgr():
    import win32con

    app = QApplication.instance() or QApplication([])
    ctrl = QtAppController(app, MagicMock(), MagicMock())

    # Simulate AltGr (VK_RMENU + VK_LCONTROL) + 'p', without VK_LMENU or VK_RCONTROL
    def fake_key_state(vk: int) -> int:
        if vk in (
            win32con.VK_CONTROL,
            win32con.VK_MENU,
            win32con.VK_LCONTROL,
            win32con.VK_RMENU,
            ord("P"),
        ):
            return 0x8000
        return 0

    with patch("win32api.GetAsyncKeyState", side_effect=fake_key_state):
        assert ctrl._is_physical_hotkey_pressed("ctrl+alt+p") is False


def test_update_notification_does_not_arm_tray_callback_when_window_visible():
    from core.infra.updater import ReleaseInfo

    app = QApplication.instance() or QApplication([])
    ctrl = QtAppController(app, MagicMock(), MagicMock())
    info = ReleaseInfo(
        version="2.0.0",
        title="Release 2.0",
        body="",
        html_url="",
        download_url="",
        asset_name="",
        asset_size=0,
        has_update=True,
    )
    with (
        patch("core.ui.app_controller.is_screen_locked", return_value=False),
        patch("core.ui.app_controller.show_info"),
        patch.object(ctrl.main_window, "isVisible", return_value=True),
    ):
        ctrl._active_tray_click_cb = None
        ctrl._show_update_notification(info)
        assert ctrl._active_tray_click_cb is None


def test_open_api_key_settings_focuses_ai_keys_tab():
    app = QApplication.instance() or QApplication([])
    ctrl = QtAppController(app, MagicMock(), MagicMock())
    with patch.object(ctrl, "show_window") as mock_show:
        ctrl.open_api_key_settings("gemini")
    mock_show.assert_called_once()
    settings_tab = ctrl.main_window.settings_tab
    assert ctrl.main_window.stacked_widget.currentWidget() is settings_tab
    assert settings_tab.sub_stack.currentWidget() is settings_tab.pane_ai_keys
    assert (
        settings_tab.providers[settings_tab.provider_combo.currentIndex()] == "gemini"
    )
