from typing import Any
from unittest.mock import MagicMock, patch

from core.activation import (
    ActivationActionType,
    ActivationContext,
    ActivationManager,
    is_screen_locked,
)
from core.runtime.state import JarvisState


def test_evaluate_lock_screen_suspends_when_idle(base_config: dict[str, Any]) -> None:
    am = ActivationManager(base_config)
    timestamp = 100.0
    context = ActivationContext(
        wakeword_score=0.0,
        wakeword_detected=None,
        is_fullscreen=False,
        is_hotkey_pressed=False,
        current_state=JarvisState.IDLE,
        timestamp=timestamp,
        is_screen_locked=True,
    )
    action = am.evaluate(context)
    assert action.action_type == ActivationActionType.SUSPEND
    assert action.source == "LOCK_SCREEN"
    assert am.metrics["activation_suspend"] == 1
    assert am.metrics["lock_screen_suspend_count"] == 1


def test_evaluate_lock_screen_blocks_wakeword_and_ptt(
    base_config: dict[str, Any],
) -> None:
    am = ActivationManager(base_config)
    context = ActivationContext(
        wakeword_score=0.99,
        wakeword_detected="hey_jarvis",
        is_fullscreen=False,
        is_hotkey_pressed=True,
        current_state=JarvisState.IDLE,
        timestamp=100.0,
        is_screen_locked=True,
    )
    action = am.evaluate(context)
    # Must suspend or return NONE, NEVER trigger wake word or PTT
    assert action.action_type not in (
        ActivationActionType.TRIGGER_WAKE,
        ActivationActionType.TRIGGER_PTT_START,
    )


def test_evaluate_lock_screen_blocks_resume_while_locked(
    base_config: dict[str, Any],
) -> None:
    am = ActivationManager(base_config)
    am.last_state_change_time = 100.0

    context = ActivationContext(
        wakeword_score=0.0,
        wakeword_detected=None,
        is_fullscreen=False,
        is_hotkey_pressed=False,
        current_state=JarvisState.SUSPENDED,
        timestamp=105.0,  # Exceeds hysteresis
        is_screen_locked=True,
    )
    action = am.evaluate(context)
    assert action.action_type == ActivationActionType.NONE


def test_evaluate_lock_screen_resumes_after_unlock(
    base_config: dict[str, Any],
) -> None:
    am = ActivationManager(base_config)
    # 1. Suspend via lock screen
    context_lock = ActivationContext(
        wakeword_score=0.0,
        wakeword_detected=None,
        is_fullscreen=False,
        is_hotkey_pressed=False,
        current_state=JarvisState.IDLE,
        timestamp=100.0,
        is_screen_locked=True,
    )
    suspend_action = am.evaluate(context_lock)
    assert suspend_action.action_type == ActivationActionType.SUSPEND
    assert suspend_action.source == "LOCK_SCREEN"

    # 2. Resume after unlocking
    context_unlock = ActivationContext(
        wakeword_score=0.0,
        wakeword_detected=None,
        is_fullscreen=False,
        is_hotkey_pressed=False,
        current_state=JarvisState.SUSPENDED,
        timestamp=105.0,  # Exceeds hysteresis
        is_screen_locked=False,
    )
    action = am.evaluate(context_unlock)
    assert action.action_type == ActivationActionType.RESUME
    assert action.source == "LOCK_SCREEN"


@patch("ctypes.windll.user32.SwitchDesktop")
@patch("ctypes.windll.user32.OpenInputDesktop")
@patch("ctypes.windll.user32.CloseDesktop")
@patch("ctypes.windll.user32.GetUserObjectInformationW")
def test_is_screen_locked_uses_readonly_desktop_query(
    mock_get_info: MagicMock,
    mock_close: MagicMock,
    mock_open: MagicMock,
    mock_switch: MagicMock,
) -> None:
    # 1. OpenInputDesktop fails (desk == 0) -> locked (secure desktop)
    mock_open.return_value = 0
    assert is_screen_locked() is True
    mock_open.assert_called_with(0, False, 0x0001)
    mock_switch.assert_not_called()

    # 2. OpenInputDesktop succeeds, desktop name is "Winlogon" -> locked
    mock_open.return_value = 1234

    def _fill_winlogon(
        _desk: Any, _idx: int, buf: Any, _size: int, _needed: Any
    ) -> bool:
        buf.value = "Winlogon"
        return True

    mock_get_info.side_effect = _fill_winlogon
    assert is_screen_locked() is True
    mock_close.assert_called_with(1234)
    mock_switch.assert_not_called()

    # 3. OpenInputDesktop succeeds, desktop name is "Default" -> unlocked
    def _fill_default(
        _desk: Any, _idx: int, buf: Any, _size: int, _needed: Any
    ) -> bool:
        buf.value = "Default"
        return True

    mock_get_info.side_effect = _fill_default
    assert is_screen_locked() is False
    mock_switch.assert_not_called()


def test_activation_manager_throttles_win32_env_polling(
    base_config: dict[str, Any], monkeypatch: Any
) -> None:
    am = ActivationManager(base_config)
    clock = iter([10.0, 10.1, 10.6, 10.0, 10.1, 10.6])
    monkeypatch.setattr("core.activation.time.monotonic", lambda: next(clock))

    lock_calls: list[int] = []
    fs_calls: list[int] = []
    monkeypatch.setattr(
        "core.activation.is_screen_locked",
        lambda: lock_calls.append(1) or False,
    )
    monkeypatch.setattr(
        "core.activation.is_foreground_fullscreen",
        lambda: fs_calls.append(1) or True,
    )

    assert am.is_screen_locked() is False
    assert am.is_screen_locked() is False  # within 0.5s -> cached
    assert len(lock_calls) == 1
    assert am.is_screen_locked() is False  # after 0.6s -> refreshed
    assert len(lock_calls) == 2

    assert am.is_fullscreen() is True
    assert am.is_fullscreen() is True  # within 0.5s -> cached
    assert len(fs_calls) == 1
    assert am.is_fullscreen() is True  # after 0.6s -> refreshed
    assert len(fs_calls) == 2
