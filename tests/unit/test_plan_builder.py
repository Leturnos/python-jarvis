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
