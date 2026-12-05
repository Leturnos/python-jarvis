import os
from unittest.mock import patch

from core.media.models import MediaAction, MediaIntent
from core.media.resolver import MediaResolver
from core.tools.calculator_tool import CalculatorTool
from core.tools.dev_port_tool import DevPortTool
from core.tools.timer_tool import TimerTool


def test_calculator_rejects_complex_nan_inf_bool_and_handles_pt_units():
    calc = CalculatorTool()
    assert calc.execute(expression="(-1) ** 0.5")["success"] is False
    assert calc.execute(expression="True + 1")["success"] is False
    assert calc.execute(expression="10 ** 10000")["success"] is False

    res_temp = calc.execute(convert_value=25, from_unit="°C", to_unit="°F")
    assert res_temp["success"] is True
    assert res_temp["result"] == 77.0


def test_dev_port_blocks_self_pid_and_validates_port():
    from types import SimpleNamespace

    tool = DevPortTool()
    assert tool.execute(action="inspect", port="abc")["success"] is False
    fake_conn = SimpleNamespace(
        status="LISTEN",
        laddr=SimpleNamespace(port=8000, ip="127.0.0.1"),
        pid=os.getpid(),
    )
    with patch(
        "core.tools.dev_port_tool.psutil.net_connections", return_value=[fake_conn]
    ):
        res = tool.execute(action="kill", port=8000, authorized=True)
        assert res["success"] is False


def test_timer_tool_rejects_inf_excessive_duration_and_handles_none_label():
    tool = TimerTool()
    assert (
        tool.execute(action="start", duration_seconds=float("inf"))["success"] is False
    )
    assert tool.execute(action="start", duration_seconds=100000)["success"] is False
    res_ok = tool.execute(action="start", duration_seconds="5", label=None)
    assert res_ok["success"] is True
    tool.execute(action="cancel", timer_id=res_ok["timer_id"])


def test_media_resolver_returns_executable_step_for_simple_media_commands():
    resolver = MediaResolver()
    plan = resolver.resolve_intent(MediaIntent(action=MediaAction.PAUSE, query=None))
    assert plan is not None
    assert len(plan.steps) >= 1
