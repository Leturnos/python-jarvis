import ctypes
import os
import queue
import sys
import threading
import time
from typing import Any

import qdarktheme
import win32api
import win32con
import win32gui
import win32process
from dotenv import dotenv_values
from PySide6.QtWidgets import QApplication, QMessageBox
from win32api import GetLastError
from win32event import CreateMutex
from winerror import ERROR_ALREADY_EXISTS

from core.audio.audio_cues import AudioCueManager
from core.audio.audio_engine import (
    load_wakeword_model,
    try_open_audio_stream,
)
from core.audio.portaudio_lock import terminate_pyaudio
from core.audio.tts_engine import TTSEngine
from core.controller import JarvisController
from core.execution.dispatcher import ActionDispatcher
from core.execution.plan_builder import PlanBuilder
from core.execution.step_executor import StepExecutor
from core.execution.window_manager import WindowManager
from core.execution.worker import command_worker
from core.infra.config import config
from core.infra.first_run import is_first_run, mark_first_run_completed
from core.infra.keyring_manager import KeyringManager
from core.infra.logger_config import logger
from core.media.cv_matcher import TemplateMatcher
from core.media.spotify_automator import SpotifyAutomator
from core.runtime.monitor import MemoryMonitor
from core.shared.constants import JARVIS_ACTIVATE_MESSAGE_NAME, Timing
from core.shared.paths import get_app_root
from core.ui.adapter import JarvisTrayAdapter, JarvisUIAdapter
from core.ui.app_controller import QtAppController
from core.ui.notifications import JarvisNotifier
from core.ui.security_ui import init_security_dialog_manager


def qt_exception_hook(exctype: Any, value: Any, tb: Any) -> None:
    logger.error("Uncaught Qt Exception:", exc_info=(exctype, value, tb))
    try:
        notifier = JarvisNotifier()
        notifier.notify(
            title="Jarvis - Erro Inesperado",
            message=f"Ocorreu um erro: {value}. Verifique os logs para detalhes.",
        )
    except Exception:
        pass
    sys.__excepthook__(exctype, value, tb)


sys.excepthook = qt_exception_hook


def bring_existing_window_to_center(hwnd: int, use_qt_message: bool = True) -> None:
    """Wakes, centers, and focuses an existing Jarvis window via native Qt message.

    Posting a registered Win32 message lets the owning Qt event loop call
    ``show_window()`` natively, preventing Qt/HWND visibility desync (frozen UI)
    when the window was previously hidden to the system tray.
    """
    if use_qt_message:
        try:
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid:
                    ctypes.windll.user32.AllowSetForegroundWindow(int(pid))
            except Exception:
                pass

            msg_id = win32gui.RegisterWindowMessage(JARVIS_ACTIVATE_MESSAGE_NAME)
            win32gui.PostMessage(hwnd, msg_id, 0, 0)
            return
        except Exception as e:
            logger.debug(
                f"Native activate PostMessage failed for window ({hwnd}): {e}. Falling back to Win32 restore."
            )

    try:
        # Fallback for non-Qt windows (e.g. console fallback) or PostMessage failure
        show_cmd = win32con.SW_RESTORE if win32gui.IsIconic(hwnd) else win32con.SW_SHOW
        win32gui.ShowWindow(hwnd, show_cmd)

        rect = win32gui.GetWindowRect(hwnd)
        width = max(1, rect[2] - rect[0])
        height = max(1, rect[3] - rect[1])

        try:
            cursor_pos = win32api.GetCursorPos()
            monitor = win32api.MonitorFromPoint(
                cursor_pos, win32con.MONITOR_DEFAULTTONEAREST
            )
            work_left, work_top, work_right, work_bottom = win32api.GetMonitorInfo(
                monitor
            )["Work"]
        except Exception:
            work_left, work_top = 0, 0
            work_right = win32api.GetSystemMetrics(win32con.SM_CXSCREEN)
            work_bottom = win32api.GetSystemMetrics(win32con.SM_CYSCREEN)

        x = work_left + ((work_right - work_left) - width) // 2
        y = work_top + ((work_bottom - work_top) - height) // 2

        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOP,
            x,
            y,
            0,
            0,
            win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        win32gui.SetForegroundWindow(hwnd)
    except Exception as e:
        logger.debug(f"Could not center existing Jarvis window ({hwnd}): {e}")
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass


def run_controller_loop(
    controller: Any,
    stop_event: threading.Event,
    app_controller: Any,
) -> None:
    """Runs JarvisController on a worker thread and triggers shutdown only on unexpected exit."""
    try:
        controller.start()
    except Exception as e:
        logger.exception(f"Fatal error in JarvisController thread: {e}")
    finally:
        # Normal quit/restart sets stop_event on the GUI thread before stopping the loop.
        if not stop_event.is_set():
            app_controller.quit_app()


def _resolve_startup_api_key(active_provider: str) -> bool:
    """Ensures an API key exists in Keyring (migrating from .env only when missing).

    Returns True when Jarvis should start in onboarding mode.
    """
    key_name = f"{active_provider.upper()}_API_KEY"
    api_key = KeyringManager.get_secret("python-jarvis", key_name)
    env_path = get_app_root() / ".env"
    env_vals = dotenv_values(env_path)
    env_key = env_vals.get(key_name)

    if not api_key and env_key:
        logger.info(f"Migrating {key_name} from local .env to secure Keyring.")
        if KeyringManager.set_secret("python-jarvis", key_name, env_key):
            logger.info(
                f"Security tip: You can now remove {key_name} from your .env file."
            )
        return False
    if not api_key and not env_key:
        logger.warning(
            f"{key_name} not found in Keyring or local .env. Starting Jarvis in onboarding mode."
        )
        return True
    return False


def main() -> None:
    # Anchor working directory to application root immediately on bootstrap
    os.chdir(get_app_root())

    # Set explicit Windows AppUserModelID so Taskbar displays Jarvis custom icon
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "JarvisAI.Assistant.1"
        )
    except Exception:
        pass

    app_title = "Jarvis AI Assistant"
    ctypes.windll.kernel32.SetConsoleTitleW(app_title)

    Timing.load_from_config(config)

    # Check first run status
    first_run = is_first_run()

    # Transparent migration of the active LLM provider API key to Keyring on startup
    llm_config = config.get("llm", {})
    active_provider = llm_config.get("active_provider", "gemini")
    onboarding_mode = _resolve_startup_api_key(active_provider)

    mutex_name = r"Global\JarvisAI_SingleInstance_Mutex"
    is_restarting = "--restart" in sys.argv
    mutex = None
    max_attempts = 25 if is_restarting else 1
    for attempt in range(max_attempts):
        mutex = CreateMutex(None, False, mutex_name)
        if GetLastError() != ERROR_ALREADY_EXISTS:
            break
        if is_restarting and attempt < max_attempts - 1:
            try:
                mutex.Close()
            except Exception:
                pass
            time.sleep(0.2)
        else:
            try:
                mutex.Close()
            except Exception:
                pass
            qt_hwnd = win32gui.FindWindow(None, "Painel do Jarvis")
            if qt_hwnd:
                bring_existing_window_to_center(qt_hwnd, use_qt_message=True)
            else:
                console_hwnd = win32gui.FindWindow(None, app_title)
                if console_hwnd:
                    bring_existing_window_to_center(console_hwnd, use_qt_message=False)

            logger.info("Jarvis is already running. Bringing it to foreground.")
            time.sleep(0.15)
            sys.exit(0)

    is_minimized = "--minimized" in sys.argv or "--hidden" in sys.argv

    if is_minimized:
        get_console_window = ctypes.windll.kernel32.GetConsoleWindow
        get_console_window.restype = ctypes.c_void_p
        hwnd = get_console_window()
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)

    stop_event = threading.Event()
    worker_busy = threading.Event()
    task_queue: queue.Queue[Any] = queue.Queue()

    tts_engine = TTSEngine(config)
    window_manager = WindowManager()

    mem_opt = config.get("runtime", {}).get("memory_optimization", {})
    lazy_secondary = mem_opt.get("lazy_load_secondary_modules", True)

    if lazy_secondary:
        spotify_automator = None
    else:
        template_matcher = TemplateMatcher()
        spotify_automator = SpotifyAutomator(
            config, window_manager, tts_engine, template_matcher
        )

    step_executor = StepExecutor(config, window_manager, spotify_automator, tts_engine)

    plan_builder = PlanBuilder(config)
    audio_cue_manager = AudioCueManager(config)

    pa, stream = try_open_audio_stream(config)
    dispatcher = ActionDispatcher(
        config,
        step_executor,
        tts_engine,
        plan_builder,
        stream,
        audio_cue_manager=audio_cue_manager,
    )
    model, loaded_names = load_wakeword_model(config)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    if not model:
        logger.error("Failed to load any wakeword models. Exiting.")
        QMessageBox.critical(
            None,
            "Jarvis",
            "Nenhum modelo de palavra de ativação encontrado na pasta 'models/'. Reinstale o Jarvis.",
        )
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                terminate_pyaudio(pa)
            except Exception:
                pass
        try:
            tts_engine.stop()
        except Exception:
            pass
        sys.exit(1)

    ui_adapter = JarvisUIAdapter(loaded_names)
    notifier = JarvisNotifier()
    tray_adapter = JarvisTrayAdapter(notifier=notifier)

    init_security_dialog_manager()

    # Initialize dark theme as early as possible to avoid flash of white or bugged colors
    qdarktheme.setup_theme()

    app_controller = QtAppController(
        app,
        ui_adapter,
        tray_adapter,
        stop_event=stop_event,
        onboarding=onboarding_mode,
        first_run=first_run,
    )

    if stream is None:
        notifier.notify(
            title="Jarvis - Microfone não encontrado",
            message="Conecte um microfone. A Paleta de Comandos (Ctrl+Shift+P) continua disponível.",
        )

    if first_run or not is_minimized:
        app_controller.show_window()

    if first_run:
        mark_first_run_completed()

    # Initialize Qt Command Palette
    app_controller.start_command_palette(dispatcher)

    worker_thread = threading.Thread(
        target=command_worker,
        args=(task_queue, dispatcher, notifier, stop_event, worker_busy),
        daemon=True,
    )
    worker_thread.start()

    memory_config = config.get("runtime", {}).get("memory_monitor", {})
    mem_interval = memory_config.get("interval_seconds", 60)
    mem_threshold = memory_config.get("threshold_mb", 800.0)
    enable_trim = memory_config.get("enable_working_set_trim", True)
    memory_monitor = MemoryMonitor(
        interval_seconds=mem_interval,
        threshold_mb=mem_threshold,
        enable_trim=bool(enable_trim),
    )
    memory_monitor.start()

    # Orchestration layer
    controller = JarvisController(
        config=config,
        tts_engine=tts_engine,
        dispatcher=dispatcher,
        model=model,
        loaded_names=loaded_names,
        ui=ui_adapter,
        tray=tray_adapter,
        task_queue=task_queue,
        stop_event=stop_event,
        pa=pa,
        stream=stream,
        audio_cue_manager=audio_cue_manager,
    )

    controller_thread = threading.Thread(
        target=run_controller_loop,
        args=(controller, stop_event, app_controller),
        daemon=True,
    )
    controller_thread.start()

    exit_code = app.exec()

    logger.info("Cleaning up bootstrap layer...")
    stop_event.set()
    tts_engine.stop()
    if "memory_monitor" in locals():
        memory_monitor.stop()
    logger.info("Jarvis stopped.")
    os._exit(exit_code)


if __name__ == "__main__":
    main()
