from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from core.execution.dispatcher import ActionDispatcher
from core.execution.execution_plan import (
    ExecutionPlan,
    ExecutionStep,
    RiskLevel,
    StepType,
)


@pytest.fixture
def mock_config():
    return {
        "dry_run": {
            "enabled": True,
            "bypass_for_safe_intents": True,
        },
        "security": {
            "trusted_apps": [
                {
                    "name": "spotify",
                    "path": r"C:\Program Files\Spotify\Spotify.exe",
                    "allowed_actions": ["system_open"],
                }
            ]
        },
        "wakewords": {
            "safe_cmd": {
                "action": "system",
                "risk_level": "safe",
                "commands": ["echo safe"],
            },
            "blocked_cmd": {
                "action": "system",
                "risk_level": "blocked",
                "commands": ["rm -rf /"],
            },
            "dangerous_cmd": {
                "action": "system",
                "risk_level": "dangerous",
                "description": "Dangerous Action",
                "commands": ["format C:"],
            },
        },
    }


@pytest.fixture
def mock_tts_engine():
    tts_engine = MagicMock()
    return tts_engine


@pytest.fixture
def dispatcher(mock_config, mock_tts_engine):
    return ActionDispatcher(
        config=mock_config,
        step_executor=MagicMock(),
        tts_engine=mock_tts_engine,
        plan_builder=MagicMock(),
    )


def test_check_authorization_safe(dispatcher):
    action_config = {"risk_level": "safe"}
    assert dispatcher._check_authorization(action_config) is True


def test_check_authorization_blocked(dispatcher, mock_tts_engine):
    action_config = {"risk_level": "blocked"}
    assert dispatcher._check_authorization(action_config) is False
    mock_tts_engine.speak.assert_called_with(
        "Atenção: Ação catastrófica detectada. Comando bloqueado por segurança."
    )


@patch("core.execution.dispatcher.SecurityDialog")
def test_check_authorization_dangerous_approved(
    mock_dialog_class, dispatcher, mock_tts_engine
):
    action_config = {"risk_level": "dangerous", "description": "Format Drive"}

    mock_dialog = mock_dialog_class.return_value
    mock_dialog.ask.return_value = True

    assert dispatcher._check_authorization(action_config) is True
    mock_tts_engine.speak.assert_called()
    mock_dialog_class.assert_called_with("Format Drive")


@patch("core.execution.dispatcher.SecurityDialog")
def test_check_authorization_dangerous_rejected(
    mock_dialog_class, dispatcher, mock_tts_engine
):
    action_config = {"risk_level": "dangerous", "description": "Format Drive"}

    mock_dialog = mock_dialog_class.return_value
    mock_dialog.ask.return_value = False

    assert dispatcher._check_authorization(action_config) is False
    mock_dialog.ask.assert_called_once()


def test_handle_integrates_security(dispatcher, mock_tts_engine):
    # Test blocked command via handle
    dispatcher.execute_plan = MagicMock()
    dispatcher.handle("blocked_cmd")
    # Should not execute plan because it's blocked
    assert dispatcher.execute_plan.call_count == 0
    # speak should be called by _check_authorization
    mock_tts_engine.speak.assert_any_call(
        "Atenção: Ação catastrófica detectada. Comando bloqueado por segurança."
    )


def test_handle_dynamic_integrates_security(dispatcher, mock_tts_engine):
    # Test blocked command via handle_dynamic
    dispatcher.execute_plan = MagicMock()
    action_config = {
        "action": "system",
        "risk_level": "blocked",
        "commands": ["rm -rf /"],
    }
    dispatcher.handle_dynamic(action_config)
    assert dispatcher.execute_plan.call_count == 0

    # speak should be called by _check_authorization
    mock_tts_engine.speak.assert_any_call(
        "Atenção: Ação catastrófica detectada. Comando bloqueado por segurança."
    )


def test_handle_plan_trusted_app_bypasses_confirmation(dispatcher):
    plan = ExecutionPlan(
        intent="media_play",
        explanation="Abrindo o Spotify",
        steps=[
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": "Spotify"},
                step_risk=RiskLevel.LOW,
            )
        ],
        global_risk=RiskLevel.LOW,
    )
    dispatcher._confirm_dry_run = MagicMock()
    dispatcher.execute_plan = MagicMock(return_value=True)

    result = dispatcher.handle_plan(plan)

    assert result is True
    assert plan.global_risk == RiskLevel.SAFE
    assert dispatcher._confirm_dry_run.call_count == 0
    dispatcher.execute_plan.assert_called_once()


def test_handle_plan_untrusted_app_requires_confirmation(dispatcher):
    plan = ExecutionPlan(
        intent="open_untrusted",
        explanation="Abrindo app desconhecido",
        steps=[
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": "untrusted_app"},
                step_risk=RiskLevel.LOW,
            )
        ],
        global_risk=RiskLevel.LOW,
    )
    dispatcher._confirm_dry_run = MagicMock(return_value=True)
    dispatcher.execute_plan = MagicMock(return_value=True)

    result = dispatcher.handle_plan(plan)

    assert result is True
    assert plan.global_risk == RiskLevel.LOW
    dispatcher._confirm_dry_run.assert_called_once_with(plan)
    dispatcher.execute_plan.assert_called_once()


def test_execute_plan_resets_state_to_idle(dispatcher: Any) -> None:
    from core.runtime.state import JarvisState, state_manager

    plan = ExecutionPlan(
        intent="open_trusted",
        explanation="Abrindo app seguro",
        steps=[
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": "Spotify"},
                step_risk=RiskLevel.SAFE,
            )
        ],
        global_risk=RiskLevel.SAFE,
    )

    dispatcher.step_executor.execute_step = MagicMock(return_value=True)

    success = dispatcher.execute_plan(plan)

    assert success is True
    assert state_manager.get_state() == JarvisState.IDLE


def test_dispatch_resets_state_to_idle(dispatcher: Any) -> None:
    from core.runtime.state import JarvisState, state_manager

    with patch("core.ai.llm_agent.llm_agent.process_instruction") as mock_process:
        mock_process.return_value = {
            "type": "action",
            "intent": "open_app",
            "explanation": "Abrindo Spotify",
            "steps": [
                {
                    "type": "open_app",
                    "payload": {"target": "Spotify"},
                    "step_risk": "safe",
                }
            ],
            "global_risk": "safe",
        }
        dispatcher.step_executor.execute_step = MagicMock(return_value=True)

        success = dispatcher.dispatch("abrir spotify")

        assert success is True
        mock_process.assert_called_once_with("abrir spotify")
        assert state_manager.get_state() == JarvisState.IDLE


def test_handle_plan_system_sleep_intent(dispatcher: Any) -> None:
    from core.runtime.state import JarvisState, state_manager

    plan = ExecutionPlan(
        intent="sleep",
        explanation="Indo dormir.",
    )

    with (
        patch("core.execution.dispatcher.history_manager.log_execution") as mock_log,
        patch("core.execution.dispatcher.conversation_memory.record_turn") as mock_mem,
    ):
        result = dispatcher.handle_plan(plan)

    assert result is True
    assert state_manager.get_state() == JarvisState.SLEEPING
    dispatcher.tts_engine.speak.assert_called_with(
        "Indo dormir. Use o atalho ou a bandeja para me acordar."
    )
    mock_log.assert_called_once()
    mock_mem.assert_called_once()


def test_handle_plan_system_mute_intent(dispatcher: Any) -> None:
    from core.runtime.state import JarvisState, state_manager

    plan = ExecutionPlan(
        intent="mute",
        explanation="Silenciar.",
    )

    with (
        patch("core.execution.dispatcher.history_manager.log_execution") as mock_log,
        patch("core.execution.dispatcher.conversation_memory.record_turn") as mock_mem,
    ):
        result = dispatcher.handle_plan(plan)

    assert result is True
    assert state_manager.get_state() == JarvisState.MUTED
    dispatcher.tts_engine.speak.assert_called_with("Silenciado.")
    mock_log.assert_called_once()
    mock_mem.assert_called_once()


def test_dispatch_sleep_and_mute_commands(dispatcher: Any) -> None:
    from core.runtime.state import JarvisState, state_manager

    with (
        patch("core.execution.dispatcher.history_manager.log_execution"),
        patch("core.execution.dispatcher.conversation_memory.record_turn"),
    ):
        success_sleep = dispatcher.dispatch("ir dormir")
        assert success_sleep is True
        assert state_manager.get_state() == JarvisState.SLEEPING

        success_mute = dispatcher.dispatch("silenciar")
        assert success_mute is True
        assert state_manager.get_state() == JarvisState.MUTED


def test_handle_and_handle_dynamic_route_through_handle_plan(dispatcher, mock_config):
    from core.execution.plan_builder import PlanBuilder

    real_builder = PlanBuilder(mock_config)
    dispatcher.plan_builder = real_builder
    mock_config["wakewords"]["medium_cmd"] = {
        "action": "system",
        "risk_level": "medium",
        "commands": ["echo hello"],
    }

    dispatcher.handle_plan = MagicMock(return_value=True)
    dispatcher.execute_plan = MagicMock(return_value=True)

    dispatcher.handle("medium_cmd")
    assert dispatcher.handle_plan.call_count == 1
    assert dispatcher.execute_plan.call_count == 0

    dispatcher.handle_dynamic(
        {"action": "system", "risk_level": "medium", "commands": ["echo dyn"]}
    )
    assert dispatcher.handle_plan.call_count == 2
    assert dispatcher.execute_plan.call_count == 0


def test_handle_plan_logs_blocked_denied_and_exception(dispatcher):
    blocked_plan = ExecutionPlan(
        intent="catastrophic",
        explanation="Delete disk",
        steps=[
            ExecutionStep(
                type=StepType.COMMAND,
                payload={"command": "rm -rf /"},
                step_risk=RiskLevel.SAFE,
            )
        ],
        global_risk=RiskLevel.SAFE,
    )
    with patch("core.execution.dispatcher.history_manager.log_execution") as mock_log:
        assert dispatcher.handle_plan(blocked_plan) is False
        assert mock_log.call_args.args[4] == "blocked"

    medium_plan = ExecutionPlan(
        intent="run_script",
        explanation="Run script",
        steps=[
            ExecutionStep(
                type=StepType.COMMAND,
                payload={"command": "echo hi"},
                step_risk=RiskLevel.MEDIUM,
            )
        ],
        global_risk=RiskLevel.MEDIUM,
    )
    dispatcher._confirm_dry_run = MagicMock(return_value=False)
    with patch("core.execution.dispatcher.history_manager.log_execution") as mock_log:
        assert dispatcher.handle_plan(medium_plan) is False
        assert mock_log.call_args.args[4] == "denied"

    dispatcher.step_executor.execute_step.side_effect = RuntimeError("boom")
    with patch("core.execution.dispatcher.history_manager.log_execution") as mock_log:
        assert dispatcher.execute_plan(medium_plan) is False
        assert mock_log.call_args.args[4] == "failed"


def test_handle_tool_call_git_commit_confirmation_copy_and_return_value(dispatcher):
    # 1. Direct git commit tool_call denied -> never calls execute_tool, returns False
    action_commit = {
        "type": "tool_call",
        "tool_name": "git",
        "parameters": {"action": "commit", "workspace": ".", "message": "feat: test"},
        "explanation": "Commitar",
    }
    dispatcher._confirm_dry_run = MagicMock(return_value=False)
    with (
        patch("core.execution.dispatcher.tool_registry.execute_tool") as mock_exec,
        patch("core.execution.dispatcher.history_manager.log_execution") as mock_log,
    ):
        res = dispatcher.handle_tool_call("commita", action_commit)
        assert res is False
        mock_exec.assert_not_called()
        assert mock_log.call_args.args[4] == "denied"

    # 2. Direct git commit approved -> passes authorized=True on copy, replay JSON omits authorized
    dispatcher._confirm_dry_run = MagicMock(return_value=True)
    with (
        patch(
            "core.execution.dispatcher.tool_registry.execute_tool",
            return_value={"success": True, "output": "ok"},
        ) as mock_exec,
        patch(
            "core.execution.dispatcher.llm_agent.synthesize_tool_response",
            return_value={"type": "chat", "message": "Commit feito."},
        ),
        patch("core.execution.dispatcher.history_manager.log_execution") as mock_log,
    ):
        res = dispatcher.handle_tool_call("commita", action_commit)
        assert res is True
        assert mock_exec.call_args.kwargs.get("authorized") is True
        assert "authorized" not in action_commit["parameters"]
        logged_action_json = mock_log.call_args.kwargs["action_json"]
        assert '"authorized"' not in logged_action_json

    # 3. Synthesized action rejected/blocked -> handle_tool_call returns False (handle_plan result)
    action_diff = {
        "type": "tool_call",
        "tool_name": "git",
        "parameters": {"action": "diff", "workspace": "."},
    }
    with (
        patch(
            "core.execution.dispatcher.tool_registry.execute_tool",
            return_value={"success": True, "output": "+ diff"},
        ),
        patch(
            "core.execution.dispatcher.llm_agent.synthesize_tool_response",
            return_value={
                "type": "action",
                "intent": "git_commit",
                "global_risk": "medium",
                "steps": [
                    {
                        "type": "tool",
                        "step_risk": "medium",
                        "tool_name": "git",
                        "parameters": {
                            "action": "commit",
                            "workspace": ".",
                            "message": "feat: x",
                        },
                    }
                ],
            },
        ),
        patch.object(dispatcher, "handle_plan", return_value=False),
    ):
        assert dispatcher.handle_tool_call("gera commit", action_diff) is False


def test_handle_plan_preserves_window_state_through_prompt_guard(dispatcher):
    plan = ExecutionPlan(
        intent="open_layout",
        explanation="Abrir notepad à esquerda",
        steps=[
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": "notepad.exe", "window_state": "snap_left"},
                step_risk=RiskLevel.SAFE,
            )
        ],
        global_risk=RiskLevel.SAFE,
    )
    dispatcher.step_executor.execute_step = MagicMock(return_value=True)
    assert dispatcher.handle_plan(plan) is True
    executed_step = dispatcher.step_executor.execute_step.call_args.args[0]
    assert executed_step.payload.get("window_state") == "snap_left"


def test_handle_plan_git_commit_end_to_end_when_dry_run_disabled(dispatcher):
    dispatcher.config = {"dry_run": {"enabled": False}}
    plan = ExecutionPlan(
        intent="git_commit",
        explanation="Realizar commit",
        steps=[
            ExecutionStep(
                type=StepType.TOOL,
                payload={
                    "tool_name": "git",
                    "parameters": {
                        "action": "commit",
                        "workspace": ".",
                        "message": "feat: end-to-end",
                        "authorized": True,
                    },
                },
                step_risk=RiskLevel.MEDIUM,
                description="Commitar alterações",
            )
        ],
        global_risk=RiskLevel.MEDIUM,
    )

    dispatcher._confirm_dry_run = MagicMock(return_value=True)
    dispatcher.step_executor.execute_step = MagicMock(return_value=True)

    with patch("core.execution.dispatcher.history_manager.log_execution") as mock_log:
        result = dispatcher.handle_plan(plan)

    assert result is True
    dispatcher._confirm_dry_run.assert_called_once()
    executed_step = dispatcher.step_executor.execute_step.call_args.args[0]
    assert executed_step.payload["parameters"]["authorized"] is True
    logged_action_json = mock_log.call_args.kwargs["action_json"]
    assert '"authorized"' not in logged_action_json


def test_execute_plan_authorized_flag_is_isolated_per_thread(dispatcher):
    import threading

    dispatcher.config = {"dry_run": {"enabled": False}}
    dispatcher._confirm_dry_run = MagicMock(return_value=True)

    thread_a_entered = threading.Event()
    allow_thread_a_continue = threading.Event()
    thread_b_steps: list[ExecutionStep] = []
    thread_a_steps: list[ExecutionStep] = []

    def step_exec_side_effect(step: ExecutionStep) -> bool:
        if step.type == StepType.WAIT:
            thread_a_entered.set()
            assert allow_thread_a_continue.wait(timeout=3.0)
            return True
        if threading.current_thread().name == "thread_b":
            thread_b_steps.append(step)
        else:
            thread_a_steps.append(step)
        return True

    dispatcher.step_executor.execute_step = MagicMock(side_effect=step_exec_side_effect)

    plan_a = ExecutionPlan(
        intent="git_commit",
        explanation="Commit A",
        steps=[
            ExecutionStep(type=StepType.WAIT, payload={"duration": 0.01}),
            ExecutionStep(
                type=StepType.TOOL,
                payload={
                    "tool_name": "git",
                    "parameters": {
                        "action": "commit",
                        "workspace": ".",
                        "message": "feat: from thread A",
                    },
                },
                step_risk=RiskLevel.MEDIUM,
            ),
        ],
        global_risk=RiskLevel.MEDIUM,
    )
    direct_plan_b = ExecutionPlan(
        intent="git_commit",
        explanation="Direct unauthorized commit B",
        steps=[
            ExecutionStep(
                type=StepType.TOOL,
                payload={
                    "tool_name": "git",
                    "parameters": {
                        "action": "commit",
                        "workspace": ".",
                        "message": "feat: direct B",
                    },
                },
                step_risk=RiskLevel.MEDIUM,
            )
        ],
        global_risk=RiskLevel.MEDIUM,
    )
    safe_plan_b = ExecutionPlan(
        intent="open_safe",
        explanation="Safe B",
        steps=[
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": "Spotify"},
                step_risk=RiskLevel.SAFE,
            )
        ],
        global_risk=RiskLevel.SAFE,
    )

    results: dict[str, bool] = {}

    def run_a() -> None:
        with patch("core.execution.dispatcher.history_manager.log_execution"):
            results["a"] = dispatcher.handle_plan(plan_a)

    def run_b() -> None:
        assert thread_a_entered.wait(timeout=3.0)
        with patch("core.execution.dispatcher.history_manager.log_execution"):
            results["b_direct"] = dispatcher.execute_plan(direct_plan_b)
            allow_thread_a_continue.set()
            results["b_safe"] = dispatcher.handle_plan(safe_plan_b)

    t_a = threading.Thread(target=run_a, name="thread_a")
    t_b = threading.Thread(target=run_b, name="thread_b")
    t_a.start()
    t_b.start()
    t_a.join(timeout=5.0)
    t_b.join(timeout=5.0)

    assert results == {"a": True, "b_direct": True, "b_safe": True}
    assert len(thread_b_steps) == 2
    assert "authorized" not in thread_b_steps[0].payload["parameters"]
    assert len(thread_a_steps) == 1
    assert thread_a_steps[0].payload["parameters"].get("authorized") is True
