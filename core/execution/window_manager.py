import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import psutil
import pyautogui
import pyperclip
import win32api
import win32com.client
import win32con
import win32gui
import win32process

from core.infra.logger_config import logger
from core.shared.constants import Timing


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    executable: str
    title: str

    @property
    def process_name(self) -> str:
        """Alias for executable for backward and cross-component compatibility."""
        return self.executable


_ENV_VAR_PATTERN = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|%([A-Za-z_][A-Za-z0-9_]*)%|\$([A-Za-z_][A-Za-z0-9_]*)"
)
_SECRET_ENV_SUFFIXES = ("_API_KEY", "_SECRET", "_TOKEN", "_PASSWORD")


def _expand_safe_env_vars(value: str) -> str:
    """Expands non-secret environment variables in ${VAR}, %VAR%, and $VAR forms."""

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1) or match.group(2) or match.group(3)
        if var_name.upper().endswith(_SECRET_ENV_SUFFIXES):
            return match.group(0)
        return os.environ.get(var_name, match.group(0))

    return _ENV_VAR_PATTERN.sub(_replace, value)


def is_uri_or_url(target: str) -> bool:
    """Checks if a target string is a web URL or custom URI protocol scheme."""
    clean_target = target.strip()
    if clean_target.startswith(("http://", "https://", "ftp://", "mailto:")):
        return True
    # Custom URI schemes (e.g. calc:, ms-settings:, steam://, com.epicgames.launcher:)
    # Must have a colon, but exclude Windows drive paths like C:\ or C:/
    if ":" in clean_target and not re.match(r"^[a-zA-Z]:[\\/]", clean_target):
        scheme = clean_target.split(":", 1)[0]
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*$", scheme):
            return True
    return False


class WindowLayoutManager:
    """Manages deterministic DPI-aware window positioning on Windows monitors."""

    @staticmethod
    def calculate_snap_bounds(
        work_area: tuple[int, int, int, int], state: str
    ) -> tuple[int, int, int, int]:
        left, top, right, bottom = work_area
        total_width = right - left
        total_height = bottom - top
        half_width = total_width // 2

        if state == "snap_left":
            return (left, top, half_width, total_height)
        elif state == "snap_right":
            return (left + half_width, top, half_width, total_height)
        elif state == "maximize":
            return (left, top, total_width, total_height)
        return (left, top, total_width, total_height)

    def apply_window_state(self, hwnd: int, state: str) -> bool:
        """Applies DPI-aware window state (snap_left, snap_right, minimize, maximize) using Win32 API."""
        if not hwnd or hwnd <= 0:
            return False
        try:
            if state == "minimize":
                win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                return True
            elif state == "maximize":
                win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
                return True

            monitor = win32api.MonitorFromWindow(
                hwnd, win32con.MONITOR_DEFAULTTONEAREST
            )
            monitor_info = win32api.GetMonitorInfo(monitor)
            work_area = monitor_info.get("Work", (0, 0, 1920, 1080))

            x, y, w, h = self.calculate_snap_bounds(work_area, state)

            if win32gui.IsIconic(hwnd) or win32gui.IsZoomed(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

            win32gui.SetWindowPos(
                hwnd,
                0,
                x,
                y,
                w,
                h,
                win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
            )
            return True
        except Exception as e:
            logger.error(f"Error applying window state '{state}' to hwnd {hwnd}: {e}")
            return False


class WindowManager:
    def find_processes(
        self, executable_path: str | None = None, executable_name: str | None = None
    ) -> set[int]:
        pids = set()
        for p in psutil.process_iter(attrs=["pid", "name", "exe"]):
            try:
                if not executable_path and not executable_name:
                    pids.add(p.info["pid"])
                    continue
                if executable_path:
                    normalized_p_exe = os.path.normpath(p.info.get("exe") or "").lower()
                    normalized_target = os.path.normpath(executable_path).lower()
                    if normalized_p_exe == normalized_target:
                        pids.add(p.info["pid"])
                        continue
                if executable_name:
                    p_name = (p.info.get("name") or "").lower()
                    target_name = executable_name.lower()
                    if p_name == target_name or p_name.removesuffix(
                        ".exe"
                    ) == target_name.removesuffix(".exe"):
                        pids.add(p.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return pids

    def get_foreground_window_info(self) -> WindowInfo | None:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            title = win32gui.GetWindowText(hwnd)
            executable = ""
            try:
                p = psutil.Process(pid)
                executable = p.name()
            except Exception:
                pass
            return WindowInfo(hwnd=hwnd, pid=pid, executable=executable, title=title)
        except Exception as e:
            logger.error(f"Error getting foreground window info: {e}")
            return None

    @classmethod
    def get_active_window(cls) -> WindowInfo | None:
        """Convenience method to retrieve the current active foreground window."""
        return cls().get_foreground_window_info()

    PROCESS_ALIASES: dict[str, set[str]] = {
        "calc": {"calc", "calculatorapp", "calculator", "applicationframehost"},
        "calculatorapp": {
            "calc",
            "calculatorapp",
            "calculator",
            "applicationframehost",
        },
        "calculator": {"calc", "calculatorapp", "calculator", "applicationframehost"},
    }

    @classmethod
    def _matches_process(cls, executable: str, target_executable: str) -> bool:
        if not executable or not target_executable:
            return False
        p_name = executable.lower().removesuffix(".exe")
        target_p = target_executable.lower().removesuffix(".exe")
        if p_name == target_p:
            return True
        allowed = cls.PROCESS_ALIASES.get(target_p)
        return bool(allowed and p_name in allowed)

    def check_focus_match(
        self,
        active_win: WindowInfo | None,
        target_win: WindowInfo,
        window_title_pattern: str | None = None,
    ) -> bool:
        if not active_win:
            return False
        if active_win.hwnd == target_win.hwnd:
            return True
        if active_win.pid == target_win.pid:
            return True
        if (
            active_win.executable
            and target_win.executable
            and self._matches_process(active_win.executable, target_win.executable)
            and (
                not window_title_pattern
                or re.search(window_title_pattern, active_win.title, re.IGNORECASE)
            )
        ):
            return True
        return False

    def wait_for_window(
        self,
        candidate_pids: set[int] | None = None,
        executable_name: str | None = None,
        window_title_pattern: str | None = None,
        timeout: float = 10.0,
    ) -> WindowInfo | None:
        if not candidate_pids and not executable_name and not window_title_pattern:
            return None

        def enum_window_callback(
            hwnd: int, matching_windows_list: list[WindowInfo]
        ) -> bool:
            try:
                if win32gui.IsWindowVisible(hwnd):
                    title = win32gui.GetWindowText(hwnd)
                    if title:
                        try:
                            _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        except Exception:
                            return True
                        executable = ""
                        try:
                            p = psutil.Process(pid)
                            executable = p.name()
                        except Exception:
                            pass
                        info = WindowInfo(
                            hwnd=hwnd, pid=pid, executable=executable, title=title
                        )
                        is_match = False
                        if candidate_pids and pid in candidate_pids:
                            if window_title_pattern:
                                if re.search(
                                    window_title_pattern, title, re.IGNORECASE
                                ):
                                    is_match = True
                            else:
                                is_match = True
                        elif window_title_pattern and re.search(
                            window_title_pattern, title, re.IGNORECASE
                        ):
                            editor_exes = {
                                "code",
                                "cursor",
                                "pycharm64",
                                "devenv",
                                "windowsterminal",
                            }
                            exe_stem = executable.lower().removesuffix(".exe")
                            if (
                                not executable_name
                                or self._matches_process(executable, executable_name)
                                or exe_stem not in editor_exes
                            ):
                                is_match = True
                        elif executable_name:
                            if self._matches_process(executable, executable_name):
                                is_match = True
                        if is_match:
                            matching_windows_list.append(info)
            except Exception as ex:
                logger.debug(f"Error in enum_window_callback: {ex}")
            return True

        start_time = time.time()
        while time.time() - start_time < timeout:
            matching_windows: list[WindowInfo] = []
            try:
                win32gui.EnumWindows(enum_window_callback, matching_windows)
            # wait_for_window loop retry
            except Exception as e:
                logger.error(f"Error enumerating windows: {e}")
            if matching_windows:
                return matching_windows[0]
            time.sleep(Timing.WINDOW_SEARCH_SLEEP)
        return None

    def activate_window_by_hwnd(self, hwnd: int) -> bool:
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            time.sleep(Timing.POST_FOCUS_RENDER_SLEEP)
            try:
                shell = win32com.client.Dispatch("WScript.Shell")
                shell.SendKeys("%")
                win32gui.SetForegroundWindow(hwnd)
            except Exception as e:
                logger.warning(f"Focus error: {e}")
            time.sleep(Timing.WINDOW_RECOVERY_SLEEP)
            return True
        except Exception as e:
            logger.error(f"Error activating window: {e}")
            return False

    def open_and_stabilize_app(
        self,
        target: str,
        window_title_pattern: str | None = None,
        process_name: str | None = None,
        timeouts: dict[str, Any] | None = None,
    ) -> WindowInfo | None:
        t_out = timeouts or {}
        proc_start_timeout = t_out.get("process_start", 5.0)
        win_timeout = t_out.get("window_appear", 10.0)
        focus_timeout = t_out.get("focus", 3.0)
        focus_retries = t_out.get("focus_retries", 3)

        clean_target = target.strip()
        # URLs/URIs must never expand env vars (prevents secret exfiltration).
        expanded_target = (
            clean_target
            if is_uri_or_url(clean_target)
            else _expand_safe_env_vars(clean_target)
        )
        if expanded_target.lower() == "calc:":
            expanded_target = "calc.exe"
        if expanded_target.lower() in ("calc", "calc.exe") and not window_title_pattern:
            window_title_pattern = "Calculadora|Calculator"

        is_url = is_uri_or_url(expanded_target)

        # 1. URL or URI protocol scheme handling (e.g. https://..., calc:, ms-settings:, spotify:)
        if is_url:
            os.startfile(expanded_target)
            if expanded_target.lower().startswith("spotify:"):
                window = self.wait_for_window(
                    executable_name=process_name or "Spotify.exe",
                    window_title_pattern=window_title_pattern,
                    timeout=win_timeout,
                )
                if not window:
                    time.sleep(Timing.UI_STABILIZATION_SHORT)
                    return self.get_foreground_window_info()
            elif not window_title_pattern:
                time.sleep(Timing.UI_STABILIZATION_SHORT)
                return self.get_foreground_window_info()
            else:
                window = self.wait_for_window(
                    window_title_pattern=window_title_pattern,
                    timeout=win_timeout,
                )
                if not window:
                    raise TimeoutError(f"Window for '{target}' not found.")

        # 2. Directory path handling (e.g. %USERPROFILE%\Downloads)
        elif os.path.isdir(expanded_target):
            os.startfile(expanded_target)
            if not window_title_pattern:
                time.sleep(Timing.UI_STABILIZATION_SHORT)
                return self.get_foreground_window_info()

            window = self.wait_for_window(
                window_title_pattern=window_title_pattern,
                timeout=win_timeout,
            )
            if not window:
                raise TimeoutError(f"Window for '{target}' not found.")

        # 3. Executable / Application handling
        else:
            if not process_name and expanded_target.lower().endswith(".exe"):
                process_name = os.path.basename(expanded_target)

            pids_before = self.find_processes(executable_name=process_name)

            if os.path.exists(expanded_target) and expanded_target.lower().endswith(
                (".exe", ".bat", ".cmd")
            ):
                subprocess.Popen([expanded_target])
            else:
                os.startfile(expanded_target)

            candidate_pids = set()
            if not window_title_pattern and not pids_before:
                start_proc = time.time()
                while time.time() - start_proc < proc_start_timeout:
                    current_pids = self.find_processes(executable_name=process_name)
                    candidate_pids = current_pids - pids_before
                    if candidate_pids:
                        break
                    time.sleep(Timing.UI_STABILIZATION_SHORT)

            if not candidate_pids and not process_name and not window_title_pattern:
                time.sleep(Timing.UI_STABILIZATION_SHORT)
                return self.get_foreground_window_info()

            window = self.wait_for_window(
                candidate_pids=candidate_pids,
                executable_name=process_name,
                window_title_pattern=window_title_pattern,
                timeout=win_timeout,
            )

            if not window:
                raise TimeoutError(f"Window for '{target}' not found.")

        for _ in range(focus_retries):
            self.activate_window_by_hwnd(window.hwnd)
            start_focus = time.time()
            while time.time() - start_focus < focus_timeout:
                active_win = self.get_foreground_window_info()
                if active_win:
                    if self.check_focus_match(active_win, window, window_title_pattern):
                        time.sleep(Timing.UI_STABILIZATION_SHORT)
                        return window
                else:
                    return window
                time.sleep(Timing.UI_STABILIZATION_SHORT)

        raise TimeoutError(f"Could not confirm focus on window for '{target}'.")

    def type_text(self, text: str) -> None:
        try:
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(Timing.WINDOW_SEARCH_SLEEP)
        # end of type_text method
        except Exception as e:
            logger.error(f"Error typing text: {e}")
