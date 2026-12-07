import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import keyboard
import win32api
import win32con
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon
from qfluentwidgets import Theme, setTheme

from core.activation import is_screen_locked
from core.ai.llm_agent import llm_agent
from core.infra.config import config, load_config, update_yaml_active_provider
from core.infra.keyring_manager import KeyringManager
from core.infra.logger_config import logger
from core.infra.update_preferences import UpdatePreferenceManager
from core.infra.updater import ReleaseInfo, UpdateManager
from core.llm import LiteLLMProvider
from core.runtime.state import JarvisState, state_manager
from core.shared.constants import DEFAULT_MODELS, DEFAULT_PROVIDER
from core.shared.utils import (
    get_resources_dir,
    is_autostart_enabled_check,
    manage_autostart,
)
from core.ui.command_palette_qt import QtCommandPalette
from core.ui.feedback import (
    format_provider_name,
    show_info,
    show_success,
    show_warning,
)
from core.ui.main_window import MainWindow
from core.ui.notifications import (
    JarvisNotifier,
    clear_notification_bridge,
    register_api_settings_callback,
    register_notification_bridge,
)
from core.ui.voice_overlay import VoiceOverlayHUD


class QtAppController(QObject):
    provider_switch_done = Signal(bool, str, int)
    update_available_boot = Signal(object)
    quit_requested = Signal()
    _QUIT_WATCHDOG_TIMEOUT_SEC: float = 2.0

    def __init__(
        self,
        app: QApplication,
        ui_adapter: Any,
        tray_adapter: Any,
        stop_event: threading.Event | None = None,
        onboarding: bool = False,
        first_run: bool = False,
    ) -> None:
        super().__init__()
        self.provider_switch_done.connect(self._on_provider_switch_done)
        self.update_available_boot.connect(self._show_update_notification)
        self.quit_requested.connect(self.quit_app)
        self.app = app
        self.app.setQuitOnLastWindowClosed(False)
        self.tray_adapter = tray_adapter
        self.stop_event = stop_event

        setTheme(Theme.DARK)

        resources_dir = get_resources_dir()
        icon_path = resources_dir / "icon.ico"
        if icon_path.exists():
            app_icon = QIcon(str(icon_path))
            self.app.setWindowIcon(app_icon)
        else:
            app_icon = None

        self.main_window = MainWindow(ui_adapter)
        if app_icon is not None:
            self.main_window.setWindowIcon(app_icon)
        self.main_window.activation_requested.connect(self.show_window)
        self.main_window.settings_tab.restart_requested.connect(
            self.restart_application
        )
        self.main_window.settings_tab.update_restart_requested.connect(
            self.apply_update_and_restart
        )
        self.main_window.settings_tab.provider_changed.connect(
            lambda _: self._update_menu_states()
        )
        self.main_window.settings_tab.autostart_toggled.connect(
            self._on_settings_autostart_toggled
        )
        self.main_window.settings_tab.command_palette_hotkey_changed.connect(
            self.update_command_palette_hotkey
        )
        self.voice_overlay = VoiceOverlayHUD()
        self.command_palette: QtCommandPalette | None = None
        self._cp_hotkey: str = "ctrl+shift+p"
        self._cp_was_pressed: bool = False
        self._cp_hook_registered: bool = False
        self._cp_poll_timer: QTimer | None = None
        self._provider_switch_gen: int = 0
        self._active_tray_click_cb: Callable[[], None] | None = None
        ui_adapter.visual_state_updated.connect(self.voice_overlay.update_from_snapshot)

        self._has_shown_tray_message = False
        self._is_quitting = False
        self._quit_lock = threading.Lock()
        self._quit_watchdog: threading.Timer | None = None
        self.main_window.minimized_to_tray.connect(self._show_minimized_message)

        # Load Stylesheet only on MainWindow to avoid breaking Fluent UI styles globally
        qss_path = resources_dir / "styles.qss"
        if qss_path.exists():
            with open(qss_path, encoding="utf-8") as f:
                self.main_window.setStyleSheet(f.read())

        self._setup_tray()
        register_notification_bridge(
            tray_icon=self.tray_icon,
            parent=self.app,
            on_tray_click_setter=self._set_tray_click_callback,
        )
        register_api_settings_callback(self.open_api_key_settings)

        if onboarding:
            self.show_window()
            self.main_window.pivot.setCurrentItem("settings")
            self.main_window.stacked_widget.setCurrentWidget(
                self.main_window.settings_tab
            )
            self.main_window.settings_tab.sub_pivot.setCurrentItem("ai_keys")
            self.main_window.settings_tab.sub_stack.setCurrentWidget(
                self.main_window.settings_tab.pane_ai_keys
            )
            active_provider = config.get("llm", {}).get(
                "active_provider", DEFAULT_PROVIDER
            )
            prov_label = format_provider_name(active_provider)
            show_warning(
                "Bem-vindo ao Jarvis!",
                f"Configure sua chave de API para {prov_label} para ativar o assistente.",
                parent=self.main_window.settings_tab,
                duration=9000,
            )
        elif first_run:
            self.show_window()
            active_provider = config.get("llm", {}).get(
                "active_provider", DEFAULT_PROVIDER
            )
            prov_label = format_provider_name(active_provider)
            show_success(
                "Bem-vindo ao Jarvis!",
                f"Assistente pronto para uso! Chave de {prov_label} configurada com sucesso.",
                parent=self.main_window.status_tab,
                duration=9000,
            )

        self._start_boot_update_check()

    def start_command_palette(self, dispatcher: Any) -> QtCommandPalette:
        self.command_palette = QtCommandPalette(dispatcher)

        cp_config = config.get("command_palette", {})
        hotkey = cp_config.get("key", "ctrl+shift+p")
        self._cp_hotkey = hotkey
        self._cp_hook_registered = False

        if not self._can_poll_physical_hotkey(hotkey):
            try:
                keyboard.add_hotkey(hotkey, self.command_palette.show)
                self._cp_hook_registered = True
            except Exception as e:
                logger.warning(f"Failed to register keyboard hook for {hotkey}: {e}")

        # Poll physical key state via Win32 GetAsyncKeyState without installing WH_KEYBOARD_LL
        self._cp_poll_timer = QTimer(self)
        self._cp_poll_timer.setInterval(60)
        self._cp_poll_timer.timeout.connect(self._poll_command_palette_hotkey)
        self._cp_poll_timer.start()

        logger.info(f"Qt Command Palette initialized. Hotkey: {hotkey}")
        return self.command_palette

    def update_command_palette_hotkey(self, new_hotkey: str) -> None:
        """Dynamically rebinds the command palette global shortcut and polling key."""
        clean = new_hotkey.strip().lower()
        if not clean or clean == getattr(self, "_cp_hotkey", ""):
            return

        old_hotkey = getattr(self, "_cp_hotkey", "")
        if old_hotkey and getattr(self, "_cp_hook_registered", False):
            try:
                keyboard.remove_hotkey(old_hotkey)
            except Exception:
                pass
            self._cp_hook_registered = False

        self._cp_hotkey = clean
        if not self._can_poll_physical_hotkey(clean):
            try:
                if hasattr(self, "command_palette") and self.command_palette:
                    keyboard.add_hotkey(clean, self.command_palette.show)
                    self._cp_hook_registered = True
            except Exception as e:
                logger.warning(f"Failed to rebind hotkey hook for {clean}: {e}")

    @staticmethod
    def _resolve_physical_vks(hotkey_str: str) -> list[int] | None:
        """Maps a hotkey string to Windows Virtual Key codes, or None if any key is unmapped."""
        vk_map: dict[str, int] = {
            "ctrl": win32con.VK_CONTROL,
            "control": win32con.VK_CONTROL,
            "lctrl": win32con.VK_LCONTROL,
            "rctrl": win32con.VK_RCONTROL,
            "alt": win32con.VK_MENU,
            "menu": win32con.VK_MENU,
            "lalt": win32con.VK_LMENU,
            "ralt": win32con.VK_RMENU,
            "shift": win32con.VK_SHIFT,
            "lshift": win32con.VK_LSHIFT,
            "rshift": win32con.VK_RSHIFT,
            "win": win32con.VK_LWIN,
            "windows": win32con.VK_LWIN,
            "space": win32con.VK_SPACE,
            "tab": win32con.VK_TAB,
            "enter": win32con.VK_RETURN,
            "esc": win32con.VK_ESCAPE,
            "escape": win32con.VK_ESCAPE,
            **{f"f{n}": getattr(win32con, f"VK_F{n}") for n in range(1, 13)},
        }
        parts = [p.strip().lower() for p in hotkey_str.split("+") if p.strip()]
        if not parts:
            return None

        vks: list[int] = []
        for part in parts:
            vk = vk_map.get(part)
            if vk is None and len(part) == 1 and part.isascii() and part.isalnum():
                vk = ord(part.upper())
            if vk is None:
                return None
            vks.append(vk)
        return vks

    def _can_poll_physical_hotkey(self, hotkey_str: str) -> bool:
        """Returns True if every key in hotkey_str can be polled directly via GetAsyncKeyState."""
        return self._resolve_physical_vks(hotkey_str) is not None

    def _is_physical_hotkey_pressed(self, hotkey_str: str) -> bool:
        """Checks if a key combination (e.g., ctrl+shift+p) is physically held down via Win32 API."""
        try:
            vks = self._resolve_physical_vks(hotkey_str)
            if not vks:
                return False
            if not all(bool(win32api.GetAsyncKeyState(vk) & 0x8000) for vk in vks):
                return False
            # Windows ABNT2/AltGr injects LCtrl+RAlt; reject generic ctrl+alt when triggered by AltGr alone
            if win32con.VK_CONTROL in vks and win32con.VK_MENU in vks:
                rmenu = bool(win32api.GetAsyncKeyState(win32con.VK_RMENU) & 0x8000)
                lctrl = bool(win32api.GetAsyncKeyState(win32con.VK_LCONTROL) & 0x8000)
                lmenu = bool(win32api.GetAsyncKeyState(win32con.VK_LMENU) & 0x8000)
                rctrl = bool(win32api.GetAsyncKeyState(win32con.VK_RCONTROL) & 0x8000)
                if rmenu and lctrl and not (lmenu or rctrl):
                    return False
            return True
        except Exception:
            return False

    def _poll_command_palette_hotkey(self) -> None:
        if not self.command_palette:
            return
        pressed = self._is_physical_hotkey_pressed(self._cp_hotkey)
        if pressed and not self._cp_was_pressed:
            self._cp_was_pressed = True
            if not (
                self.command_palette.dialog and self.command_palette.dialog.isVisible()
            ):
                self.command_palette.show()
        elif not pressed:
            self._cp_was_pressed = False

    def _setup_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(self)
        resources_dir = get_resources_dir()
        icon_path = resources_dir / "icon.ico"
        if icon_path.exists():
            self.tray_icon.setIcon(QIcon(str(icon_path)))
        else:
            self.tray_icon.setIcon(
                self.main_window.style().standardIcon(
                    QStyle.StandardPixmap.SP_ComputerIcon
                )
            )

        self.tray_menu = QMenu()
        self.tray_menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.tray_menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.tray_menu.setStyleSheet(
            """
            QMenu {
                background-color: #18191f;
                color: #ededf0;
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 8px;
                padding: 6px;
            }
            QMenu::item {
                padding: 6px 24px 6px 12px;
                border-radius: 6px;
            }
            QMenu::item:selected {
                background-color: rgba(0, 120, 212, 0.28);
                color: #ffffff;
            }
            QMenu::separator {
                height: 1px;
                background-color: rgba(255, 255, 255, 0.08);
                margin: 5px 8px;
            }
            """
        )
        self.tray_menu.aboutToShow.connect(self._update_menu_states)

        # Dashboard Action
        self.show_action = QAction("Exibir Painel", self)
        self.show_action.triggered.connect(self.show_window)
        self.tray_menu.addAction(self.show_action)

        # Command Palette Action
        self.palette_action = QAction("Paleta de Comandos...", self)
        self.palette_action.triggered.connect(self._open_command_palette)
        self.tray_menu.addAction(self.palette_action)

        self.tray_menu.addSeparator()

        # State Actions
        self.active_action = QAction("Ouvindo (Ativo)", self)
        self.active_action.setCheckable(True)
        self.active_action.triggered.connect(lambda: self.tray_adapter.set_mute(0))
        self.tray_menu.addAction(self.active_action)

        self.suspended_action = QAction("Em Espera (Pausado)", self)
        self.suspended_action.setCheckable(True)
        self.suspended_action.triggered.connect(self._set_suspended)
        self.tray_menu.addAction(self.suspended_action)

        # Disable for Submenu
        self.mute_menu = self.tray_menu.addMenu("Silenciar por...")

        self.mute_30m = QAction("30 minutos", self)
        self.mute_30m.setCheckable(True)
        self.mute_30m.triggered.connect(lambda: self.tray_adapter.set_mute(30))
        self.mute_menu.addAction(self.mute_30m)

        self.mute_1h = QAction("1 hora", self)
        self.mute_1h.setCheckable(True)
        self.mute_1h.triggered.connect(lambda: self.tray_adapter.set_mute(60))
        self.mute_menu.addAction(self.mute_1h)

        self.mute_3h = QAction("3 horas", self)
        self.mute_3h.setCheckable(True)
        self.mute_3h.triggered.connect(lambda: self.tray_adapter.set_mute(180))
        self.mute_menu.addAction(self.mute_3h)

        self.tray_menu.addSeparator()

        # LLM Provider Submenu
        self.provider_menu = self.tray_menu.addMenu("Provedor de IA")
        self.provider_actions = {}
        for prov in ["gemini", "openai", "anthropic", "deepseek", "openrouter"]:
            label = format_provider_name(prov)
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked, p=prov: self._switch_provider(p))
            self.provider_menu.addAction(action)
            self.provider_actions[prov] = action

        self.tray_menu.addSeparator()

        # Autostart Action
        self.autostart_action = QAction("Iniciar com o Windows", self)
        self.autostart_action.setCheckable(True)
        self.autostart_action.triggered.connect(self._toggle_autostart)
        self.tray_menu.addAction(self.autostart_action)

        self.tray_menu.addSeparator()

        # Quit Action
        quit_action = QAction("Sair", self)
        quit_action.triggered.connect(self.quit_app)
        self.tray_menu.addAction(quit_action)

        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.messageClicked.connect(self._on_tray_message_clicked)
        self.tray_icon.show()

    def _update_menu_states(self) -> None:
        """Refreshes the checkmarks in the tray menu before showing it."""
        current_state = state_manager.get_state()

        # Active vs Suspended
        is_suspended = current_state in (
            JarvisState.SLEEPING,
            JarvisState.SUSPENDED,
        )
        is_muted = current_state == JarvisState.MUTED

        self.active_action.setChecked(not is_suspended and not is_muted)
        self.suspended_action.setChecked(is_suspended)

        # Mute durations
        def get_mute_checked(minutes: int) -> bool:
            if self.tray_adapter.mute_until == 0.0:
                return False
            remaining = self.tray_adapter.mute_until - time.time()
            return bool((minutes - 5) * 60 < remaining <= (minutes + 5) * 60)

        self.mute_30m.setChecked(get_mute_checked(30))
        self.mute_1h.setChecked(get_mute_checked(60))
        self.mute_3h.setChecked(get_mute_checked(180))

        # Autostart
        is_auto = is_autostart_enabled_check()
        self.autostart_action.setChecked(is_auto)
        if hasattr(self, "main_window") and hasattr(self.main_window, "settings_tab"):
            self.main_window.settings_tab.set_autostart_state(is_auto)

        # LLM Provider
        active_provider = config.get("llm", {}).get("active_provider", DEFAULT_PROVIDER)
        for prov, action in self.provider_actions.items():
            action.setChecked(prov == active_provider)

        # Command Palette Action Label
        cp_key = config.get("command_palette", {}).get("key", "ctrl+shift+p")
        formatted_hotkey = "+".join(p.strip().capitalize() for p in cp_key.split("+"))
        self.palette_action.setText(f"Paleta de Comandos ({formatted_hotkey})...")

    def _open_command_palette(self) -> None:
        if hasattr(self, "command_palette") and self.command_palette:
            self.command_palette.show()

    def _set_suspended(self) -> None:
        if hasattr(self.tray_adapter, "mute_until"):
            self.tray_adapter.mute_until = 0.0
        state_manager.set_state(JarvisState.SLEEPING)

    def _toggle_autostart(self) -> None:
        new_state = not is_autostart_enabled_check()
        manage_autostart(enable=new_state)
        self.autostart_action.setChecked(new_state)
        if hasattr(self, "main_window") and hasattr(self.main_window, "settings_tab"):
            self.main_window.settings_tab.set_autostart_state(new_state)

    def _on_settings_autostart_toggled(self, checked: bool) -> None:
        self.autostart_action.setChecked(checked)

    def _switch_provider(self, provider: str) -> None:
        prov_label = format_provider_name(provider)
        # Pre-check existence
        if not KeyringManager.validate_provider_key(provider):
            JarvisNotifier().notify(
                "Jarvis",
                f"Chave de API de {prov_label} não configurada. Clique para configurar.",
                duration=4,
                level="warning",
                on_click=partial(self.open_api_key_settings, provider),
            )
            self._update_menu_states()
            return

        # Read latest config without clearing in-memory dicts referenced by ActivationManager
        current_config = load_config()
        self._provider_switch_gen += 1
        switch_gen = self._provider_switch_gen

        # Run 1-token completion test in background
        def run_test() -> None:
            llm_config = current_config.get("llm", {})
            model_name = llm_config.get("providers", {}).get(provider, {}).get(
                "model", ""
            ) or DEFAULT_MODELS.get(provider, "")
            try:
                test_provider = LiteLLMProvider(provider=provider, model=model_name)
                success = test_provider.test_connection()
            except Exception as e:
                logger.error(f"Failed to create test provider or run check: {e}")
                success = False
            self.provider_switch_done.emit(success, provider, switch_gen)

        threading.Thread(target=run_test, daemon=True).start()

    def _on_provider_switch_done(
        self, success: bool, provider: str, gen: int = 0
    ) -> None:
        if gen and gen != self._provider_switch_gen:
            return
        prov_label = format_provider_name(provider)
        if success:
            config["llm"]["active_provider"] = provider
            update_yaml_active_provider(provider)
            llm_agent.reinit_provider()
            if (
                hasattr(self.main_window, "settings_tab")
                and self.main_window.settings_tab
            ):
                if provider in self.main_window.settings_tab.providers:
                    idx = self.main_window.settings_tab.providers.index(provider)
                    self.main_window.settings_tab.provider_combo.setCurrentIndex(idx)
            JarvisNotifier().notify(
                "Jarvis",
                f"Provedor alterado para {prov_label}.",
                duration=3,
                level="success",
            )
        else:
            JarvisNotifier().notify(
                "Jarvis",
                f"Falha na conexão ou chave inválida para {prov_label}. Clique para configurar.",
                duration=5,
                level="warning",
                on_click=partial(self.open_api_key_settings, provider),
            )
        self._update_menu_states()

    def show_window(self) -> None:
        if self.main_window.isMinimized():
            self.main_window.showNormal()
            self.main_window.center_on_screen()
        else:
            self.main_window.center_on_screen()
            self.main_window.show()
        self.main_window.raise_()
        self.main_window.activateWindow()

    def _show_minimized_message(self) -> None:
        if getattr(self, "_is_quitting", False):
            return
        if hasattr(self, "tray_icon") and not self._has_shown_tray_message:
            self._active_tray_click_cb = None
            JarvisNotifier().notify(
                "Jarvis",
                "O Jarvis continua rodando em segundo plano.",
                duration=3,
                level="info",
            )
            self._has_shown_tray_message = True

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.main_window.isVisible() and not self.main_window.isMinimized():
                self.main_window.hide()
            else:
                self.show_window()

    @staticmethod
    def _force_exit() -> None:
        os._exit(0)

    def _ensure_quit_watchdog(self) -> None:
        """Starts a fail-safe daemon timer so teardown stalls never leave a zombie process."""
        if self._quit_watchdog is None:
            watchdog = threading.Timer(
                self._QUIT_WATCHDOG_TIMEOUT_SEC,
                self._force_exit,
            )
            watchdog.daemon = True
            self._quit_watchdog = watchdog
            watchdog.start()

    def _cancel_quit_watchdog(self) -> None:
        with self._quit_lock:
            watchdog = self._quit_watchdog
            self._quit_watchdog = None
        if watchdog is not None:
            watchdog.cancel()

    def _unhook_keyboard_if_registered(self) -> None:
        """Unhooks keyboard only when a fallback hook was actually registered.

        Calling ``keyboard.unhook_all()`` unconditionally starts ``keyboard``'s
        listener thread and builds Win32 scan-code tables right during shutdown.
        """
        if not getattr(self, "_cp_hook_registered", False):
            return
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self._cp_hook_registered = False

    def quit_app(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            with self._quit_lock:
                if self._is_quitting:
                    return
                self._ensure_quit_watchdog()
            self.quit_requested.emit()
            return

        with self._quit_lock:
            if self._is_quitting:
                return
            self._is_quitting = True
            self._ensure_quit_watchdog()

        logger.info("Quitting Jarvis application from tray menu...")
        try:
            if hasattr(self, "tray_icon") and self.tray_icon:
                self.tray_icon.hide()
        except Exception:
            pass
        clear_notification_bridge()

        try:
            if hasattr(self, "_cp_poll_timer") and self._cp_poll_timer:
                self._cp_poll_timer.stop()
        except Exception:
            pass

        try:
            if self.stop_event:
                self.stop_event.set()
        except Exception:
            pass

        self._unhook_keyboard_if_registered()

        try:
            if hasattr(self, "voice_overlay") and self.voice_overlay:
                self.voice_overlay.hide()
                self.voice_overlay.close()
        except Exception:
            pass

        try:
            if (
                hasattr(self, "command_palette")
                and self.command_palette
                and self.command_palette.dialog
            ):
                self.command_palette.dialog.hide()
                self.command_palette.dialog.close()
        except Exception:
            pass

        try:
            if hasattr(self, "main_window") and self.main_window:
                self.main_window.hide()
                self.main_window.close()
        except Exception:
            pass

        self._cancel_quit_watchdog()
        # Unconditionally force process termination
        os._exit(0)

    def restart_application(self) -> None:
        """Safely restarts the current Jarvis application process."""
        with self._quit_lock:
            if self._is_quitting:
                return
            self._is_quitting = True
            self._ensure_quit_watchdog()

        logger.info("Restarting Jarvis application process...")
        try:
            if hasattr(self, "tray_icon") and self.tray_icon:
                self.tray_icon.hide()
        except Exception:
            pass
        clear_notification_bridge()

        try:
            if hasattr(self, "_cp_poll_timer") and self._cp_poll_timer:
                self._cp_poll_timer.stop()
        except Exception:
            pass

        try:
            if self.stop_event:
                self.stop_event.set()
        except Exception:
            pass

        self._unhook_keyboard_if_registered()

        args = [a for a in sys.argv if a != "--restart"]
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, *args[1:], "--restart"]
        else:
            cmd = [sys.executable, *args, "--restart"]

        try:
            subprocess.Popen(cmd, close_fds=True)
        except Exception as e:
            logger.error(f"Failed to spawn restarted process: {e}")
            self._cancel_quit_watchdog()
            os.execv(sys.executable, [sys.executable] + sys.argv)
            return

        self._cancel_quit_watchdog()
        os._exit(0)

    def apply_update_and_restart(self, extracted_dir: Path) -> None:
        """Applies a downloaded binary update via UpdateManager and exits cleanly."""
        logger.info(f"Applying binary update from {extracted_dir} and exiting...")
        app = QApplication.instance()
        if app:
            app.processEvents()

        updater = UpdateManager()
        updater.apply_update_and_restart(
            source_dir=extracted_dir,
            exit_callback=self.quit_app,
        )

    def _start_boot_update_check(self) -> None:
        """Starts a background thread to check for updates on startup if enabled."""
        check_on_boot = config.get("updates", {}).get("check_on_boot", True)
        if not check_on_boot:
            return
        threading.Thread(target=self._run_boot_update_check, daemon=True).start()

    def _run_boot_update_check(self) -> None:
        """Runs the boot update check with interval rate-limiting and user snooze enforcement."""
        try:
            if self._is_quitting or (self.stop_event and self.stop_event.is_set()):
                return
            pref_mgr = UpdatePreferenceManager()
            if not pref_mgr.can_check_on_boot():
                logger.debug(
                    "Boot update check skipped: rate limited by check interval."
                )
                return

            updater = UpdateManager()
            info = updater.check_for_updates()
            if not info:
                # Network not ready or GitHub unreachable on early boot; do not lock out future boots
                logger.debug("Boot update check: GitHub unreachable or offline.")
                return

            # Record check timestamp only on successful query response
            pref_mgr.record_check()

            # Prime the Settings tab UI thread-safely via Qt signal
            if hasattr(self, "main_window") and hasattr(
                self.main_window, "settings_tab"
            ):
                try:
                    self.main_window.settings_tab.update_checked.emit(info)
                except Exception as e:
                    logger.debug(
                        f"Could not prime settings tab with boot release info: {e}"
                    )

            if not info.has_update:
                return

            if not pref_mgr.should_notify_version(info.version):
                logger.info(
                    f"Update {info.version} available but notification suppressed by user preference."
                )
                return

            if not self._wait_until_screen_unlocked():
                return

            pref_mgr.record_notification(info.version)
            self.update_available_boot.emit(info)
        except Exception as e:
            logger.debug(f"Boot update check failed silently: {e}")

    def _wait_until_screen_unlocked(
        self, poll_interval: float = 2.0, post_unlock_delay: float = 1.5
    ) -> bool:
        """Waits while the Windows workstation is locked before showing a boot update notification.

        Returns True once unlocked, or False if the application is stopping.
        """
        was_locked = False
        while is_screen_locked():
            if not was_locked:
                logger.info(
                    "Screen is locked during boot update check; waiting for unlock before notifying..."
                )
                was_locked = True
            if self.stop_event and self.stop_event.is_set():
                return False
            time.sleep(poll_interval)

        if was_locked and post_unlock_delay > 0:
            time.sleep(post_unlock_delay)
        return True

    def _show_update_notification(self, info: ReleaseInfo) -> None:
        """Shows unobtrusive tray balloon or JarvisToast notification when an update is available."""
        if is_screen_locked():
            logger.info(
                "Screen is locked; deferring update notification until desktop is unlocked."
            )
            QTimer.singleShot(2000, lambda: self._show_update_notification(info))
            return

        # Ensure Settings tab is updated with release info
        if hasattr(self, "main_window") and hasattr(self.main_window, "settings_tab"):
            try:
                self.main_window.settings_tab._on_update_check_finished(info)
            except Exception as e:
                logger.debug(f"Could not update settings tab on notification: {e}")

        if (
            hasattr(self, "main_window")
            and self.main_window
            and self.main_window.isVisible()
        ):
            show_info(
                f"Nova Versão {info.version} Disponível",
                f"{info.title}. Acesse Configurações → Sistema para atualizar.",
                parent=self.main_window,
                duration=9000,
            )
        else:
            if hasattr(self, "tray_icon") and self.tray_icon:
                self._active_tray_click_cb = self._on_update_tray_message_clicked
            JarvisNotifier().notify(
                f"Jarvis — Nova Versão {info.version}",
                "Uma nova versão está disponível. Clique para abrir as configurações e atualizar.",
                duration=8,
                level="info",
                on_click=self._on_update_tray_message_clicked,
            )

    def _set_tray_click_callback(self, callback: Callable[[], None] | None) -> None:
        self._active_tray_click_cb = callback

    def open_api_key_settings(self, provider: str | None = None) -> None:
        """Opens Settings > AI sub-tab and focuses the API key input field."""
        self.show_window()
        self.main_window.pivot.setCurrentItem("settings")
        self.main_window.stacked_widget.setCurrentWidget(self.main_window.settings_tab)
        settings_tab = self.main_window.settings_tab
        if hasattr(settings_tab, "sub_pivot") and hasattr(settings_tab, "pane_ai_keys"):
            try:
                settings_tab.sub_pivot.setCurrentItem("ai_keys")
                settings_tab.sub_stack.setCurrentWidget(settings_tab.pane_ai_keys)
            except Exception:
                pass
        if (
            provider
            and hasattr(settings_tab, "providers")
            and hasattr(settings_tab, "provider_combo")
            and provider in settings_tab.providers
        ):
            settings_tab.provider_combo.setCurrentIndex(
                settings_tab.providers.index(provider)
            )
        if hasattr(settings_tab, "api_key_input"):
            settings_tab.api_key_input.setFocus()

    def _on_tray_message_clicked(self) -> None:
        cb = self._active_tray_click_cb
        self._active_tray_click_cb = None
        if callable(cb):
            cb()

    def _on_update_tray_message_clicked(self) -> None:
        """Navigates to Settings > System tab, scrolls to bottom, and highlights the update card."""
        self.show_window()
        self.main_window.pivot.setCurrentItem("settings")
        self.main_window.stacked_widget.setCurrentWidget(self.main_window.settings_tab)
        if hasattr(self.main_window.settings_tab, "focus_update_section"):
            try:
                self.main_window.settings_tab.focus_update_section()
                return
            except Exception as e:
                logger.debug(f"Could not focus update section: {e}")

        if hasattr(self.main_window.settings_tab, "sub_pivot"):
            try:
                self.main_window.settings_tab.sub_pivot.setCurrentItem("sys_upd")
                self.main_window.settings_tab.sub_stack.setCurrentWidget(
                    self.main_window.settings_tab.pane_sys_upd
                )
            except Exception:
                pass
