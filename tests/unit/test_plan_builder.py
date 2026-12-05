import pytest

from core.execution.plan_builder import PlanBuilder
from core.shared.errors import BusinessError


def test_plan_builder_warp_missing_path():
    config = {"integrations": {"warp": {"path": ""}}}
    builder = PlanBuilder(config)
    with pytest.raises(BusinessError) as exc_info:
        builder.build_warp_plan({"commands": ["ls"]})
    assert "Caminho do terminal Warp não está configurado" in str(exc_info.value)


def test_execution_plan_fails_closed_preserves_window_state_and_no_none_str():
    from core.execution.execution_plan import ExecutionPlan, ExecutionStep, RiskLevel

    step = ExecutionStep.from_dict(
        {
            "type": "open_app",
            "target": "notepad.exe",
            "window_state": "snap_left",
            "window_title_pattern": None,
            "process_name": None,
            "step_risk": "unknown_tier",
        }
    )
    assert step.step_risk == RiskLevel.HIGH
    assert step.payload["window_state"] == "snap_left"
    assert "window_title_pattern" not in step.payload
    assert "process_name" not in step.payload

    cmd_step = ExecutionStep.from_dict(
        {"type": "command", "command": None, "step_risk": "  MEDIUM  "}
    )
    assert cmd_step.payload["command"] == ""
    assert cmd_step.step_risk == RiskLevel.MEDIUM

    plan = ExecutionPlan.from_dict(
        {"intent": "test", "global_risk": "totally_invalid", "steps": None}
    )
    assert plan.global_risk == RiskLevel.HIGH
    assert plan.steps == []


def test_plan_builder_honors_risk_level_in_warp_and_fails_closed():
    from core.execution.execution_plan import RiskLevel, StepType

    config = {"integrations": {"warp": {"path": "warp.exe"}}}
    builder = PlanBuilder(config)

    warp_plan = builder.build_warp_plan(
        {"intent": "deploy", "commands": ["echo ok", None], "risk_level": "high"}
    )
    assert warp_plan.global_risk == RiskLevel.HIGH
    type_steps = [s for s in warp_plan.steps if s.type == StepType.TYPE_AND_ENTER]
    assert len(type_steps) == 1
    assert type_steps[0].payload["text"] == "echo ok"
    assert type_steps[0].step_risk == RiskLevel.HIGH

    sys_plan = builder.build_system_plan(
        {"intent": "sys", "commands": ["echo hi"], "risk_level": "unknown_risk"}
    )
    assert sys_plan.global_risk == RiskLevel.HIGH


def test_build_plugin_plan_accepts_canonical_and_steptype_aliases():
    from unittest.mock import patch

    from core.execution.execution_plan import StepType

    builder = PlanBuilder({})
    actions = [
        {"type": "open_app", "target": "code"},
        {"type": "command", "command": "echo 1"},
        {"type": "hotkey", "keys": ["ctrl", "c"]},
        {"type": "write", "text": "hello"},
        {"type": "navigate", "target": "C:\\temp"},
        {"type": "focus_window", "target": "Spotify"},
    ]
    with patch(
        "core.plugins.plugin_manager.plugin_manager.get_actions_for_intent",
        return_value=actions,
    ):
        plan = builder.build_plugin_plan(
            {"intent": "alias_macro", "risk_level": "safe"}
        )

    assert [s.type for s in plan.steps] == [
        StepType.OPEN_APP,
        StepType.COMMAND,
        StepType.HOTKEY,
        StepType.WRITE,
        StepType.NAVIGATE,
        StepType.FOCUS_WINDOW,
    ]
    assert plan.steps[0].payload["target"] == "code"
    assert plan.steps[1].payload["command"] == "echo 1"
    assert plan.steps[2].payload["keys"] == ["ctrl", "c"]
    assert plan.steps[3].payload["text"] == "hello"
    assert plan.steps[4].payload["target"] == "C:\\temp"
    assert plan.steps[5].payload["target"] == "Spotify"


def test_build_plugin_plan_rejects_unknown_action_type():
    from unittest.mock import patch

    builder = PlanBuilder({})
    with (
        patch(
            "core.plugins.plugin_manager.plugin_manager.get_actions_for_intent",
            return_value=[{"type": "unknown_action"}],
        ),
        pytest.raises(BusinessError),
    ):
        builder.build_plugin_plan({"intent": "bad_plugin"})
