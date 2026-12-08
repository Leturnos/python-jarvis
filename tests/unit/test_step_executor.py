from unittest.mock import MagicMock, patch

from core.execution.execution_plan import ExecutionStep, StepType
from core.execution.step_executor import StepExecutor
from core.execution.window_manager import WindowInfo


def test_step_executor_wait():
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    step = ExecutionStep(type=StepType.WAIT, payload={"duration": 0.01})
    assert executor.execute_step(step) is True


@patch("subprocess.run")
def test_step_executor_command_safe_split(mock_run):
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    command_str = 'git commit -m "feat: test"'
    step = ExecutionStep(type=StepType.COMMAND, payload={"command": command_str})

    success = executor.execute_step(step)
    assert success is True
    mock_run.assert_called_once()
    call_args, call_kwargs = mock_run.call_args
    assert call_args[0] == ["git", "commit", "-m", "feat: test"]
    assert call_kwargs["shell"] is False
    assert call_kwargs["check"] is True
    assert call_kwargs["timeout"] == 30.0
    assert call_kwargs["capture_output"] is True


@patch("subprocess.run")
def test_step_executor_command_builtin_allowed(mock_run):
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({"integrations": {"use_cmd": True}}, wm, spotify, tts)

    command_str = 'echo "hello world"'
    step = ExecutionStep(type=StepType.COMMAND, payload={"command": command_str})

    success = executor.execute_step(step)
    assert success is True
    mock_run.assert_called_once()
    call_args, call_kwargs = mock_run.call_args
    assert call_args[0] == ["cmd", "/c", 'echo "hello world"']
    assert call_kwargs["shell"] is False
    assert call_kwargs["check"] is True
    assert call_kwargs["timeout"] == 30.0
    assert call_kwargs["capture_output"] is True


@patch("subprocess.run")
def test_step_executor_command_builtin_injection_blocked(mock_run):
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({"integrations": {"use_cmd": True}}, wm, spotify, tts)

    # Builtin with command concatenation attempted (parentheses and ampersand)
    command_str = "echo (hello) & calc.exe"
    step = ExecutionStep(type=StepType.COMMAND, payload={"command": command_str})

    success = executor.execute_step(step)
    assert success is False


def test_step_executor_command_empty_fails():
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    step = ExecutionStep(type=StepType.COMMAND, payload={"command": "   "})

    success = executor.execute_step(step)
    assert success is False


@patch("subprocess.run")
def test_step_executor_command_nonexistent_executable_fails_gracefully(mock_run):
    mock_run.side_effect = FileNotFoundError(
        "[WinError 2] O sistema nao pode encontrar o arquivo especificado"
    )
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    step = ExecutionStep(
        type=StepType.COMMAND,
        payload={"command": "nonexistent_system_app_123.exe --arg"},
    )

    success = executor.execute_step(step)
    assert success is False
    tts.speak.assert_called_once_with(
        "O sistema não conseguiu encontrar o executável especificado."
    )


def test_step_executor_navigate_types_when_focused():
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    target_win = WindowInfo(hwnd=101, pid=503, executable="test.exe", title="Test App")
    executor._current_plan_window = target_win
    executor._current_plan_window_pattern = "Test"

    wm.get_foreground_window_info.return_value = target_win
    wm.check_focus_match.return_value = True

    target_path = r"C:\Programacao\python-jarvis"
    step = ExecutionStep(type=StepType.NAVIGATE, payload={"target": target_path})

    with patch("core.execution.step_executor.pyautogui.press") as mock_press:
        success = executor.execute_step(step)
        assert success is True
        wm.type_text.assert_called_once_with(f'cd /d "{target_path}"')
        mock_press.assert_called_once_with("enter")


def test_step_executor_navigate_aborts_when_focus_lost():
    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    target_win = WindowInfo(hwnd=101, pid=503, executable="test.exe", title="Test App")
    active_win = WindowInfo(hwnd=202, pid=604, executable="chrome.exe", title="Google")

    executor._current_plan_window = target_win
    executor._current_plan_window_pattern = "Test"

    wm.get_foreground_window_info.return_value = active_win
    wm.check_focus_match.return_value = False

    target_path = r"C:\Programacao\python-jarvis"
    step = ExecutionStep(type=StepType.NAVIGATE, payload={"target": target_path})

    success = executor.execute_step(step)
    assert success is False
    wm.type_text.assert_not_called()


@patch("core.tools.tool_registry.tool_registry.execute_tool")
def test_step_executor_tool_step(mock_execute_tool):
    mock_execute_tool.return_value = {"success": True, "output": "ok"}

    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    step = ExecutionStep(
        type=StepType.TOOL,
        payload={"tool_name": "dummy_tool", "parameters": {"arg": 123}},
    )

    success = executor.execute_step(step)
    assert success is True
    mock_execute_tool.assert_called_once_with("dummy_tool", arg=123)


@patch("core.tools.tool_registry.tool_registry.execute_tool")
def test_step_executor_tool_step_from_dict(mock_execute_tool):
    mock_execute_tool.return_value = {"success": True, "result": "done"}

    wm = MagicMock()
    spotify = MagicMock()
    tts = MagicMock()
    executor = StepExecutor({}, wm, spotify, tts)

    # Test deserialization from LLM / plan dict format
    raw_step = {
        "type": "tool",
        "step_risk": "medium",
        "description": "Execute git commit",
        "tool_name": "git",
        "parameters": {"action": "commit", "message": "feat: test"},
    }
    step = ExecutionStep.from_dict(raw_step)
    assert step.type == StepType.TOOL
    assert step.payload["tool_name"] == "git"
    assert step.payload["parameters"]["action"] == "commit"

    success = executor.execute_step(step)
    assert success is True
    mock_execute_tool.assert_called_once_with(
        "git", action="commit", message="feat: test"
    )


@patch("subprocess.run")
def test_step_executor_handles_none_tts_engine_gracefully(mock_run):
    mock_run.side_effect = FileNotFoundError("Executable not found")
    wm = MagicMock()
    executor = StepExecutor({}, wm, spotify_automator=None, tts_engine=None)

    step = ExecutionStep(
        type=StepType.COMMAND,
        payload={"command": "missing_binary.exe"},
    )
    # Should not raise AttributeError when tts_engine is None
    success = executor.execute_step(step)
    assert success is False


def test_open_app_failure_returns_false_to_abort_following_keystrokes() -> None:
    wm = MagicMock()
    wm.open_and_stabilize_app.side_effect = FileNotFoundError("missing.exe")
    executor = StepExecutor({}, wm)
    step = ExecutionStep(StepType.OPEN_APP, {"target": "missing.exe"})
    assert executor.execute_step(step) is False


def test_command_step_timeout_returns_false(monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(
        "subprocess.run",
        MagicMock(side_effect=subprocess.TimeoutExpired(["ping"], 30)),
    )
    executor = StepExecutor({}, MagicMock())
    step = ExecutionStep(StepType.COMMAND, {"command": "ping 127.0.0.1"})
    assert executor.execute_step(step) is False


def test_command_step_blocks_nested_shell_with_metacharacters_when_use_cmd_false(
    monkeypatch,
) -> None:
    run_mock = MagicMock()
    monkeypatch.setattr("subprocess.run", run_mock)
    executor = StepExecutor({"integrations": {"use_cmd": False}}, MagicMock())
    step = ExecutionStep(
        StepType.COMMAND, {"command": "powershell -Command whoami; calc"}
    )
    assert executor.execute_step(step) is False
    run_mock.assert_not_called()
