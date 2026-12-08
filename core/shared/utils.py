import ctypes
import functools
import os
import re
import sys
import time
import winreg
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import win32com.client
from PIL import Image, ImageDraw

from core.infra.logger_config import logger
from core.shared.constants import (
    REGISTRY_APP_NAME,
    REGISTRY_AUTOSTART_PATH,
    REGISTRY_STARTUP_APPROVED_PATH,
)
from core.shared.paths import get_app_root

# Lazy reference to avoid circular import: config -> utils -> history_db -> config
if TYPE_CHECKING:
    from core.persistence.history_db import HistoryManager

    history_manager: HistoryManager | None = None
else:
    history_manager = None


def trim_working_set() -> bool:
    """Trims the process working set on Windows, returning unmapped physical RAM pages to the OS."""
    if os.name != "nt":
        return False
    try:
        get_current_process = ctypes.windll.kernel32.GetCurrentProcess
        get_current_process.restype = ctypes.c_void_p
        handle = get_current_process()

        empty_working_set = ctypes.windll.psapi.EmptyWorkingSet
        empty_working_set.argtypes = [ctypes.c_void_p]
        result = empty_working_set(handle)
        return bool(result)
    except Exception as e:
        logger.debug(f"Failed to trim working set: {e}")
        return False


def time_it[F: Callable[..., Any]](func: F) -> F:
    """Decorator to measure and log the execution time of a function."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start_time = time.perf_counter()
        try:
            result = func(*args, **kwargs)
            return result
        finally:
            end_time = time.perf_counter()
            duration = end_time - start_time
            logger.info(f"Performance: {func.__name__} took {duration:.4f} seconds")

            # Log to database asynchronously
            try:
                hm = history_manager
                if hm is None:
                    from core.persistence.history_db import (  # noqa: PLC0415
                        history_manager as default_history_manager,
                    )

                    hm = default_history_manager
                hm.log_metric(f"latency_{func.__name__}", duration)
            except Exception as e:
                logger.error(f"Failed to enqueue performance metric: {e}")

    return wrapper  # type: ignore


def normalize_text(text: str) -> str:
    """Normalizes text for matching: lowercase, remove punctuation, spaces to underscores."""
    text = text.lower()
    text = re.sub(r"[^\w\s]", "", text)
    return text.strip().replace(" ", "_")


HOMOPHONE_REPLACEMENTS: list[tuple[str, str]] = [
    (r"\bvies code\b", "VS Code"),
    (r"\bespotifai\b", "Spotify"),
    (r"\bwarpe\b", "Warp"),
    (r"\bjarvis ir dormir\b", "Jarvis, ir dormir"),
    # Productivity & tool homophones
    (r"\b(?:taimer|taymer)\b", "timer"),
    (r"\b(?:pomod[oó]ro|pomodori)\b", "pomodoro"),
    (r"\b(?:clipe\s*borde|clipbord|clip\s*board)\b", "clipboard"),
    (r"\b(?:obsidiam|obsidien)\b", "Obsidian"),
    (r"\b(?:iuque|youtubi|utube)\b", "YouTube"),
    # Dev & version control homophones
    (r"\bguite\b", "git"),
    (r"\b(?:guith[aã]bi|guihabi|guithub)\b", "GitHub"),
    (r"\b(?:p[eê][-\s]?[eé]rre|pull\s+requ[eé]ste|pu\s+ricu[eé]ste)\b", "pull request"),
    (r"\bd[oó]quer\b", "docker"),
    (r"\b(?:n[oó]de\s*dj[eé]ss|node\s+djes)\b", "Node.js"),
    (r"\b(?:local\s*roste|localhoste)\b", "localhost"),
    # Spoken network port normalization (specific patterns must precede general thousands)
    (
        r"\bporta\s+(?:oito|8)\s*(?:mil\s+e\s+oitenta|zero\s+oito\s+zero)\b",
        "porta 8080",
    ),
    (r"\bporta\s+(?:tr[eê]s|3)\s*mil\b", "porta 3000"),
    (r"\bporta\s+(?:quatro|4)\s*mil\b", "porta 4000"),
    (r"\bporta\s+(?:cinco|5)\s*mil\b", "porta 5000"),
    (r"\bporta\s+(?:oito|8)\s*mil\b", "porta 8000"),
    (r"\bporta\s+(?:nove|9)\s*mil\b", "porta 9000"),
    (r"\bporta\s+(\d+)\.000\b", r"porta \g<1>000"),
]


def post_process_stt_text(text: str) -> str:
    """Applies regex word-boundary corrections to raw STT output."""
    processed = text
    for pattern, replacement in HOMOPHONE_REPLACEMENTS:
        processed = re.sub(pattern, replacement, processed, flags=re.IGNORECASE)
    return processed


def get_resources_dir() -> Path:
    """Returns and ensures the resources directory exists."""
    resources_dir = get_app_root() / "resources"
    resources_dir.mkdir(parents=True, exist_ok=True)
    return resources_dir


def generate_icon_if_needed() -> str:
    """Generates the icon.ico file if it doesn't exist in resources."""
    resources_dir = get_resources_dir()
    icon_path = resources_dir / "icon.ico"

    if not icon_path.exists():
        width, height = 256, 256
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        dc = ImageDraw.Draw(image)
        color1 = (0, 0, 255)  # Blue
        color2 = (0, 255, 255)  # Cyan
        dc.ellipse(
            [16, 16, width - 16, height - 16], fill=color1, outline=color2, width=8
        )
        dc.ellipse(
            [width // 2 - 40, height // 2 - 40, width // 2 + 40, height // 2 + 40],
            fill=color2,
        )
        image.save(
            str(icon_path),
            format="ICO",
            sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        logger.info(f"Generated missing icon at {icon_path}")

    return str(icon_path)


def _clear_startup_approved_override(app_name: str) -> None:
    """Removes any Windows Task Manager disabled override in StartupApproved\\Run."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_STARTUP_APPROVED_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as approved_key:
            winreg.DeleteValue(approved_key, app_name)
            logger.info(f"Cleared Windows StartupApproved override for '{app_name}'.")
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(
            f"Could not clear StartupApproved override for '{app_name}': {exc}"
        )


def _is_startup_approved(app_name: str) -> bool:
    """Returns False only if Windows StartupApproved explicitly marks the app disabled."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_STARTUP_APPROVED_PATH,
            0,
            winreg.KEY_READ,
        ) as approved_key:
            raw_value, _ = winreg.QueryValueEx(approved_key, app_name)
    except FileNotFoundError:
        return True
    except Exception:
        return True

    if isinstance(raw_value, (bytes, bytearray)) and len(raw_value) > 0:
        # Windows uses an even first byte (e.g. 0x02) for enabled and odd (e.g. 0x03) for disabled.
        return (raw_value[0] & 0x01) == 0
    return True


def manage_autostart(enable: bool = True) -> str:
    """Adds or removes Jarvis from Windows Startup using a Shortcut in the Registry."""
    key_path = REGISTRY_AUTOSTART_PATH
    app_name = REGISTRY_APP_NAME

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
        ) as key:
            if not enable:
                resources_dir = get_resources_dir()
                vbs_path = resources_dir / "launcher.vbs"
                try:
                    vbs_path.unlink(missing_ok=True)
                except OSError as unlink_err:
                    logger.warning(f"Failed to remove {vbs_path}: {unlink_err}")
                try:
                    winreg.DeleteValue(key, app_name)
                    logger.info("Removed Jarvis from Startup Registry.")
                    return "Jarvis removed from Startup."
                except FileNotFoundError:
                    return "Jarvis was not in Startup."

            # Enable: If frozen binary, point directly to the executable
            if getattr(sys, "frozen", False):
                cmd = f'"{sys.executable}" --hidden'
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
                _clear_startup_approved_override(app_name)
                logger.info(
                    f"Jarvis added to Startup Registry pointing to executable: {cmd}"
                )
                return "Jarvis successfully added to Startup!"

            # Enable: Create the VBS launcher to run uv silently in dev mode
            project_dir = get_app_root()
            resources_dir = get_resources_dir()
            shortcut_path = str(resources_dir / "Jarvis.lnk")
            vbs_path = resources_dir / "launcher.vbs"
            icon_path = generate_icon_if_needed()

            vbs_content = f"""Set objShell = WScript.CreateObject("WScript.Shell")
objShell.CurrentDirectory = "{str(project_dir)}"
objShell.Run "uv run main.py --hidden", 0, False
"""
            with open(vbs_path, "w") as f:
                f.write(vbs_content)

            # Enable: Create/Update the shortcut
            shell = win32com.client.Dispatch("WScript.Shell")
            shortcut = shell.CreateShortCut(shortcut_path)

            # wscript.exe runs the VBS launcher without a console
            shortcut.Targetpath = "wscript.exe"
            shortcut.Arguments = f'"{str(vbs_path)}"'
            shortcut.WorkingDirectory = str(project_dir)
            shortcut.WindowStyle = 7  # Minimized
            shortcut.IconLocation = f"{icon_path},0"
            shortcut.Description = "Jarvis AI Assistant"
            shortcut.save()

            # Set the Registry to point to the SHORTCUT in the resources folder
            winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, f'"{shortcut_path}"')
            _clear_startup_approved_override(app_name)

            logger.info(
                f"Jarvis added to Startup Registry via VBS launcher: {vbs_path}"
            )
            return "Jarvis successfully added to Startup! (Check Settings -> Apps -> Startup)"

    except Exception as e:
        logger.error(f"Failed to manage autostart registry: {e}")
        return f"Error: {e}"


def is_autostart_enabled_check() -> bool:
    """Checks if the registry key exists and is not disabled by Windows StartupApproved."""
    key_path = REGISTRY_AUTOSTART_PATH
    app_name = REGISTRY_APP_NAME
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ
        ) as key:
            winreg.QueryValueEx(key, app_name)
    except FileNotFoundError:
        return False
    except Exception:
        return False

    return _is_startup_approved(app_name)


try:
    from core.persistence.history_db import history_manager as _hm

    history_manager = _hm
except ImportError:
    pass
