import ctypes
import logging
import time
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

import keyboard
import psutil
import win32api
import win32con
import win32gui
import win32process

from core.runtime.state import JarvisState

logger = logging.getLogger(__name__)

_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
_MONITOR_DEFAULTTONEAREST = 2
_LAST_FG_PROC_CACHE: tuple[int, int, str] | None = None


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint),
    ]


_user32: Any = None
try:
    _user32 = ctypes.windll.user32
    _user32.OpenInputDesktop.restype = ctypes.c_void_p
    _user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    _user32.GetUserObjectInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint),
    ]
    _user32.GetUserObjectInformationW.restype = ctypes.c_bool
    _user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _user32.MonitorFromWindow.restype = ctypes.c_void_p
    _user32.GetMonitorInfoW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_MONITORINFO),
    ]
    _user32.GetMonitorInfoW.restype = ctypes.c_bool
except Exception:
    _user32 = None


def is_screen_locked() -> bool:
    """Detects if the Windows desktop is currently locked (Win+L / Lock Screen / Winlogon)
    using a read-only desktop query without invoking SwitchDesktop.
    """
    try:
        user32 = _user32 or ctypes.windll.user32
        desk = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
        if not desk:
            return True
        try:
            buf = ctypes.create_unicode_buffer(256)
            needed = ctypes.c_uint(0)
            ok = user32.GetUserObjectInformationW(
                ctypes.c_void_p(desk),
                _UOI_NAME,
                buf,
                ctypes.sizeof(buf),
                ctypes.byref(needed),
            )
            if not ok:
                return True
            return buf.value.strip().lower() != "default"
        finally:
            user32.CloseDesktop(desk)
    except Exception as e:
        logger.debug(f"Error checking if screen is locked: {e}")
        return False


def is_foreground_fullscreen() -> bool:
    """Detects if the foreground window is in true borderless/fullscreen mode (skipping standard maximized windows)."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False

        # Skip desktop, shell, taskbar, and wallpaper host classes
        cls_name = win32gui.GetClassName(hwnd)
        if cls_name in (
            "Progman",
            "WorkerW",
            "Shell_TrayWnd",
            "Shell_SecondaryTrayWnd",
            "XamlExplorerHostIslandWindow",
            "Windows.UI.Core.CoreWindow",
        ):
            return False

        # Standard or maximized/resizable desktop windows have WS_CAPTION, WS_THICKFRAME, or WS_MAXIMIZE
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        if (style & win32con.WS_CAPTION) == win32con.WS_CAPTION:
            return False
        if isinstance(style, int) and (
            (style & win32con.WS_THICKFRAME) != 0 or (style & win32con.WS_MAXIMIZE) != 0
        ):
            return False

        rect = win32gui.GetWindowRect(hwnd)
        width = rect[2] - rect[0]
        height = rect[3] - rect[1]

        screen_width = 0
        screen_height = 0
        try:
            user32 = _user32 or ctypes.windll.user32
            hmon = user32.MonitorFromWindow(
                ctypes.c_void_p(hwnd), _MONITOR_DEFAULTTONEAREST
            )
            if hmon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
                    screen_width = mi.rcMonitor.right - mi.rcMonitor.left
                    screen_height = mi.rcMonitor.bottom - mi.rcMonitor.top
        except Exception:
            pass

        if screen_width <= 0 or screen_height <= 0:
            screen_width = win32api.GetSystemMetrics(win32con.SM_CXSCREEN)
            screen_height = win32api.GetSystemMetrics(win32con.SM_CYSCREEN)

        if not (width >= screen_width and height >= screen_height):
            return False

        # Exclude known non-game background/wallpaper/IDE/shell processes
        global _LAST_FG_PROC_CACHE
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if isinstance(pid, int) and pid > 0:
                if (
                    _LAST_FG_PROC_CACHE is not None
                    and _LAST_FG_PROC_CACHE[0] == hwnd
                    and _LAST_FG_PROC_CACHE[1] == pid
                ):
                    proc_name = _LAST_FG_PROC_CACHE[2]
                else:
                    proc_name = psutil.Process(pid).name().lower().removesuffix(".exe")
                    _LAST_FG_PROC_CACHE = (hwnd, pid, proc_name)
                non_game_procs = (
                    "explorer",
                    "lively",
                    "livelywpf",
                    "livelycefsharp",
                    "mpv",
                    "wallpaper32",
                    "wallpaper64",
                    "webwallpaper32",
                    "warp",
                    "code",
                    "antigravity",
                    "cursor",
                    "windsurf",
                    "windowsterminal",
                    "discord",
                    "spotify",
                    "obsidian",
                    "slack",
                    "notion",
                    "jarvis",
                    "searchhost",
                    "shellexperiencehost",
                    "startmenuexperiencehost",
                    "applicationframehost",
                    "textinputhost",
                    "lockapp",
                    "snippingtool",
                    "screenclippinghost",
                )
                if proc_name in non_game_procs or proc_name.startswith("lively"):
                    return False
        except Exception:
            pass

        return True
    except Exception as e:
        logger.error(f"Error detecting fullscreen window: {e}")
        return False


class ActivationActionType(Enum):
    TRIGGER_WAKE = auto()
    TRIGGER_PTT_START = auto()
    TRIGGER_PTT_STOP = auto()
    SUSPEND = auto()
    RESUME = auto()
    NONE = auto()


@dataclass
class ActivationAction:
    action_type: ActivationActionType
    source: str  # WAKE_WORD, PTT, FULLSCREEN_APP, LOCK_SCREEN, MANUAL, NONE


@dataclass
class ActivationContext:
    wakeword_score: float
    wakeword_detected: str | None
    is_fullscreen: bool
    is_hotkey_pressed: bool
    current_state: JarvisState
    timestamp: float
    is_screen_locked: bool = False


class ActivationManager:
    """Manages the logic for activating Jarvis via Wake Word or Push-To-Talk,
    and handles automatic suspension in contexts like fullscreen apps or locked screen.
    """

    MIN_SUSPEND_DURATION = 2.0  # Hysteresis to prevent flickering

    def __init__(self, config: dict[str, Any]):
        self.full_config = config  # Keep reference for threshold lookup
        self.config = config.get("voice_activation", {})
        self.ptt_config = self.config.get("push_to_talk", {})
        self.ww_config = self.config.get("wake_word", {})

        # State tracking for hysteresis and transitions
        self.last_state_change_time = 0.0
        self.is_ptt_active = False
        self._was_hotkey_pressed = False
        self._last_suspend_source = "FULLSCREEN_APP"

        # Throttled Win32 environment polling state
        self.env_poll_interval_seconds: float = 0.5
        self._last_lock_check: float = float("-inf")
        self._cached_screen_locked: bool = False
        self._last_fullscreen_check: float = float("-inf")
        self._cached_fullscreen: bool = False

        # Metrics
        self.metrics = {
            "activation_wake_word": 0,
            "activation_ptt": 0,
            "activation_suspend": 0,
            "activation_resume": 0,
            "fullscreen_suspend_count": 0,
            "lock_screen_suspend_count": 0,
        }

    @property
    def ptt_key(self) -> str:
        return str(self.ptt_config.get("key", "ctrl+alt"))

    @ptt_key.setter
    def ptt_key(self, val: str) -> None:
        self.ptt_config["key"] = val

    @property
    def ptt_behavior(self) -> str:
        return str(self.ptt_config.get("behavior", "hold"))

    @ptt_behavior.setter
    def ptt_behavior(self, val: str) -> None:
        self.ptt_config["behavior"] = val

    @property
    def wake_keyword(self) -> str:
        return str(self.ww_config.get("keyword", "hey_jarvis"))

    @wake_keyword.setter
    def wake_keyword(self, val: str) -> None:
        self.ww_config["keyword"] = val

    @property
    def mode(self) -> str:
        """Dynamic voice activation mode (hybrid, push_to_talk, always_listening, disabled)."""
        return str(self.config.get("mode", "hybrid"))

    @mode.setter
    def mode(self, val: str) -> None:
        self.config["mode"] = val

    @property
    def auto_suspend(self) -> bool:
        """Dynamic auto-suspend setting for games and fullscreen windows."""
        return bool(self.config.get("auto_suspend", {}).get("fullscreen", True))

    @auto_suspend.setter
    def auto_suspend(self, val: bool) -> None:
        self.config.setdefault("auto_suspend", {})["fullscreen"] = val

    @property
    def auto_suspend_lock(self) -> bool:
        """Dynamic auto-suspend setting for Windows lock screen."""
        return bool(self.config.get("auto_suspend", {}).get("lock_screen", True))

    @auto_suspend_lock.setter
    def auto_suspend_lock(self, val: bool) -> None:
        self.config.setdefault("auto_suspend", {})["lock_screen"] = val

    @property
    def should_unload_wakeword(self) -> bool:
        mem_opt = self.full_config.get("runtime", {}).get("memory_optimization", {})
        return bool(mem_opt.get("unload_wakeword_on_suspend", True))

    def is_screen_locked(self) -> bool:
        """Detects if the workstation desktop is currently locked (throttled)."""
        now = time.monotonic()
        if now - self._last_lock_check >= self.env_poll_interval_seconds:
            self._cached_screen_locked = is_screen_locked()
            self._last_lock_check = now
        return self._cached_screen_locked

    def evaluate(self, context: ActivationContext) -> ActivationAction:
        """Evaluates the current environment context and decides on an activation action."""

        was_hotkey_pressed = self._was_hotkey_pressed
        self._was_hotkey_pressed = context.is_hotkey_pressed
        rising_edge = context.is_hotkey_pressed and not was_hotkey_pressed

        # 0. Check for Lock Screen (Workstation locked)
        if context.is_screen_locked:
            self.is_ptt_active = False
            if self.auto_suspend_lock and context.current_state == JarvisState.IDLE:
                self._update_metric("activation_suspend")
                self._update_metric("lock_screen_suspend_count")
                self.last_state_change_time = context.timestamp
                self._last_suspend_source = "LOCK_SCREEN"
                return ActivationAction(ActivationActionType.SUSPEND, "LOCK_SCREEN")
            if context.current_state == JarvisState.LISTENING:
                return ActivationAction(
                    ActivationActionType.TRIGGER_PTT_STOP, "LOCK_SCREEN"
                )
            return ActivationAction(ActivationActionType.NONE, "NONE")

        # 1. Check for Fullscreen Suspension
        if self.auto_suspend and context.current_state == JarvisState.IDLE:
            if context.is_fullscreen:
                self._update_metric("activation_suspend")
                self._update_metric("fullscreen_suspend_count")
                self.last_state_change_time = context.timestamp
                self._last_suspend_source = "FULLSCREEN_APP"
                return ActivationAction(ActivationActionType.SUSPEND, "FULLSCREEN_APP")

        if context.current_state == JarvisState.SUSPENDED:
            if not context.is_hotkey_pressed and self.is_ptt_active:
                self.is_ptt_active = False
            # Allow Push-To-Talk to wake up immediately from fullscreen suspension (if screen is not locked)
            if (
                not context.is_screen_locked
                and self.mode in ("hybrid", "push_to_talk")
                and context.is_hotkey_pressed
                and not self.is_ptt_active
            ):
                self.is_ptt_active = True
                self._update_metric("activation_ptt")
                return ActivationAction(ActivationActionType.TRIGGER_PTT_START, "PTT")

            # Hysteresis: Don't resume too quickly, and only if NOT fullscreen and NOT locked
            if (
                not context.is_fullscreen
                and not context.is_screen_locked
                and (context.timestamp - self.last_state_change_time)
                > self.MIN_SUSPEND_DURATION
            ):
                self._update_metric("activation_resume")
                self.last_state_change_time = context.timestamp
                return ActivationAction(
                    ActivationActionType.RESUME, self._last_suspend_source
                )
            return ActivationAction(ActivationActionType.NONE, "NONE")

        # 2. Check Push-To-Talk (Priority)
        if self.mode in ("hybrid", "push_to_talk"):
            if self.ptt_behavior == "toggle":
                if (
                    self.is_ptt_active
                    and context.current_state != JarvisState.LISTENING
                ):
                    # Listening ended via VAD silence or timeout; clear stale toggle latch.
                    self.is_ptt_active = False
                if rising_edge:
                    if not self.is_ptt_active:
                        self.is_ptt_active = True
                        self._update_metric("activation_ptt")
                        return ActivationAction(
                            ActivationActionType.TRIGGER_PTT_START, "PTT"
                        )
                    if context.current_state == JarvisState.LISTENING:
                        self.is_ptt_active = False
                        return ActivationAction(
                            ActivationActionType.TRIGGER_PTT_STOP, "PTT"
                        )
            else:
                if context.is_hotkey_pressed:
                    if not self.is_ptt_active:
                        self.is_ptt_active = True
                        self._update_metric("activation_ptt")
                        return ActivationAction(
                            ActivationActionType.TRIGGER_PTT_START, "PTT"
                        )
                else:
                    if self.is_ptt_active:
                        self.is_ptt_active = False
                        return ActivationAction(
                            ActivationActionType.TRIGGER_PTT_STOP, "PTT"
                        )

        # 3. Check Wake Word
        if self.mode in ("hybrid", "always_listening") and self.ww_config.get(
            "enabled", True
        ):
            # Look up threshold in correct config path
            threshold = float(
                self.ww_config.get(
                    "threshold",
                    self.full_config.get("jarvis", {}).get("threshold", 0.5),
                )
            )
            if context.wakeword_score > threshold:
                if context.wakeword_detected == self.ww_config.get(
                    "keyword", "hey_jarvis"
                ):
                    self._update_metric("activation_wake_word")
                    return ActivationAction(
                        ActivationActionType.TRIGGER_WAKE, "WAKE_WORD"
                    )

        return ActivationAction(ActivationActionType.NONE, "NONE")

    def _update_metric(self, name: str) -> None:
        self.metrics[name] += 1
        logger.info(f"Metric Update: {name}={self.metrics[name]}")

    def is_fullscreen(self) -> bool:
        """Detects if the foreground window is in true borderless/fullscreen mode (throttled)."""
        now = time.monotonic()
        if now - self._last_fullscreen_check >= self.env_poll_interval_seconds:
            self._cached_fullscreen = is_foreground_fullscreen()
            self._last_fullscreen_check = now
        return self._cached_fullscreen

    def is_hotkey_pressed(self) -> bool:
        """Checks if the configured PTT hotkey is currently pressed."""
        if not self.ptt_key or not self.ptt_key.strip():
            return False
        try:
            # Map standard modifier keys to Windows Virtual Key Codes (VK)
            vk_map = {
                "ctrl": win32con.VK_CONTROL,
                "control": win32con.VK_CONTROL,
                "lctrl": win32con.VK_LCONTROL,
                "rctrl": win32con.VK_RCONTROL,
                "alt": win32con.VK_MENU,
                "menu": win32con.VK_MENU,
                "lalt": win32con.VK_LMENU,
                "ralt": win32con.VK_RMENU,
                "altgr": win32con.VK_RMENU,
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

            parts = [p.strip().lower() for p in self.ptt_key.split("+") if p.strip()]
            if not parts:
                return False

            # Special check for Windows AltGr: AltGr synthesizes VK_LCONTROL + VK_RMENU.
            # If the user presses AltGr, both generic VK_CONTROL and VK_MENU report down.
            # If the configured hotkey contains ctrl and alt (generic) but NOT altgr specifically,
            # ensure that this isn't just an AltGr keypress (where VK_LMENU is not pressed).
            if (
                any(k in parts for k in ("ctrl", "control", "lctrl"))
                and any(k in parts for k in ("alt", "menu", "lalt"))
                and "altgr" not in parts
            ):
                is_altgr = bool(
                    (win32api.GetAsyncKeyState(win32con.VK_RMENU) & 0x8000)
                    and (win32api.GetAsyncKeyState(win32con.VK_LCONTROL) & 0x8000)
                    and not (win32api.GetAsyncKeyState(win32con.VK_LMENU) & 0x8000)
                    and not (win32api.GetAsyncKeyState(win32con.VK_RCONTROL) & 0x8000)
                )
                if is_altgr:
                    return False

            all_pressed = True
            for part in parts:
                vk = vk_map.get(part)
                if vk is not None:
                    # Async state: if MSB (highest bit) is set, key is physically down
                    if not (win32api.GetAsyncKeyState(vk) & 0x8000):
                        all_pressed = False
                        break
                else:
                    if len(part) == 1:
                        vk_char = ord(part.upper())
                        if not (win32api.GetAsyncKeyState(vk_char) & 0x8000):
                            all_pressed = False
                            break
                    else:
                        # Fallback for complex key names through standard keyboard check
                        if not keyboard.is_pressed(part):
                            all_pressed = False
                            break
            return all_pressed
        except Exception as e:
            logger.warning(
                f"Physical PTT hotkey check failed: {e}. Falling back to logical check."
            )
            try:
                # In keyboard fallback, check for AltGr interference
                if (
                    ("ctrl" in self.ptt_key or "control" in self.ptt_key)
                    and ("alt" in self.ptt_key or "menu" in self.ptt_key)
                    and "altgr" not in self.ptt_key
                ):
                    if keyboard.is_pressed("alt gr") and not (
                        keyboard.is_pressed("left alt")
                        or keyboard.is_pressed("right ctrl")
                    ):
                        return False
                return bool(keyboard.is_pressed(self.ptt_key))
            except Exception:
                return False
