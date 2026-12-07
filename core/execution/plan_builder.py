import os
from typing import Any

from core.execution.execution_plan import (
    ExecutionPlan,
    ExecutionStep,
    RiskLevel,
    StepType,
    parse_risk_level,
)
from core.plugins.plugin_manager import plugin_manager
from core.shared.constants import AppRegistry, Timing
from core.shared.errors import BusinessError


def is_action_trusted(step: ExecutionStep, config: dict[str, Any]) -> bool:
    """Validates if an execution step targets a trusted application with scoped permissions."""
    trusted_apps = config.get("security", {}).get("trusted_apps", [])
    if not trusted_apps:
        return False

    raw_target = str(
        step.payload.get("target") or step.payload.get("command") or ""
    ).strip()
    if not raw_target:
        return False

    action_type_map = {
        StepType.OPEN_APP: "system_open",
        StepType.COMMAND: "system_exec",
    }
    action_type_str = action_type_map.get(step.type, "")
    if not action_type_str:
        return False

    clean_target = os.path.expandvars(raw_target).lower()
    normalized_target = os.path.normpath(clean_target)
    target_has_dir = (
        bool(os.path.dirname(normalized_target))
        or ("\\" in clean_target)
        or ("/" in clean_target)
    )

    for entry in trusted_apps:
        if not isinstance(entry, dict):
            continue

        allowed_actions = entry.get("allowed_actions", [])
        if action_type_str not in allowed_actions:
            continue

        entry_name = str(entry.get("name", "")).strip().lower()
        entry_raw_path = entry.get("path", "")
        entry_path = (
            os.path.normpath(os.path.expandvars(entry_raw_path)).lower()
            if entry_raw_path
            else ""
        )

        # 1. Exact full-path match
        if entry_path and normalized_target == entry_path:
            return True

        # If the target has directory path components, require strict full-path match
        if target_has_dir:
            continue

        # 2. Match by configured app name (e.g. name: "spotify")
        if entry_name:
            if clean_target == entry_name:
                return True
            if clean_target.startswith(f"{entry_name}:"):
                return True

        # 3. Match by executable basename/stem (e.g. "spotify" or "spotify.exe" from path)
        if entry_path:
            exe_basename = os.path.basename(entry_path)
            app_stem = os.path.splitext(exe_basename)[0]
            if clean_target in (exe_basename, app_stem):
                return True
            if clean_target.startswith(f"{app_stem}:"):
                return True

    return False


class PlanBuilder:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def build_warp_plan(self, action_config: dict[str, Any]) -> ExecutionPlan:
        warp_path = self.config.get("integrations", {}).get("warp", {}).get("path", "")
        if not warp_path or warp_path == "${WARP_PATH}":
            raise BusinessError(
                "Caminho do terminal Warp não está configurado. Verifique o arquivo config.yaml."
            )

        raw_commands = action_config.get("commands")
        commands = (
            [str(c) for c in raw_commands if c is not None]
            if isinstance(raw_commands, list)
            else []
        )
        risk_level = parse_risk_level(action_config.get("risk_level", "safe"))
        steps = []
        steps.append(
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": str(warp_path)},
                step_risk=risk_level,
                description="Open Terminal",
            )
        )
        steps.append(
            ExecutionStep(
                type=StepType.WAIT,
                payload={"duration": Timing.WARP_STARTUP_DELAY},
                step_risk=risk_level,
                description="Wait for Terminal to load",
            )
        )
        steps.append(
            ExecutionStep(
                type=StepType.HOTKEY,
                payload={"keys": AppRegistry.WARP_NEW_TAB_SHORTCUT},
                step_risk=risk_level,
                description="Open new tab",
            )
        )
        steps.append(
            ExecutionStep(
                type=StepType.WAIT,
                payload={"duration": Timing.WARP_TAB_CREATION},
                step_risk=risk_level,
                description="Wait for tab animation",
            )
        )

        for cmd in commands:
            steps.append(
                ExecutionStep(
                    type=StepType.TYPE_AND_ENTER,
                    payload={"text": cmd},
                    step_risk=risk_level,
                    description=f"Run: {cmd}",
                )
            )
            steps.append(
                ExecutionStep(
                    type=StepType.WAIT,
                    payload={"duration": Timing.WARP_CMD_EXECUTION},
                    step_risk=risk_level,
                    description="Wait for command",
                )
            )

        intent_val = action_config.get("intent")
        return ExecutionPlan(
            intent=str(intent_val) if intent_val is not None else "warp_workflow",
            explanation="Iniciando fluxo de trabalho no terminal",
            steps=steps,
            global_risk=risk_level,
            schema_version="1.1",
        )

    def build_system_plan(self, action_config: dict[str, Any]) -> ExecutionPlan:
        raw_commands = action_config.get("commands")
        commands = (
            [str(c) for c in raw_commands if c is not None]
            if isinstance(raw_commands, list)
            else []
        )
        risk_level = parse_risk_level(action_config.get("risk_level", "safe"))

        steps = [
            ExecutionStep(
                type=StepType.COMMAND,
                payload={"command": cmd},
                step_risk=risk_level,
                description=f"Execute: {cmd}",
            )
            for cmd in commands
        ]

        if steps and all(is_action_trusted(step, self.config) for step in steps):
            risk_level = RiskLevel.SAFE
            for step in steps:
                step.step_risk = RiskLevel.SAFE

        intent_val = action_config.get("intent")
        return ExecutionPlan(
            intent=str(intent_val) if intent_val is not None else "system_cmd",
            explanation="Executando comando de sistema",
            steps=steps,
            global_risk=risk_level,
            schema_version="1.1",
        )

    def build_plugin_plan(self, action_config: dict[str, Any]) -> ExecutionPlan:
        intent_name = action_config.get("intent")
        if not isinstance(intent_name, str):
            raise BusinessError("Plugin intent must be a string.")
        actions = plugin_manager.get_actions_for_intent(intent_name)
        if not actions:
            raise BusinessError(f"No actions found for plugin intent '{intent_name}'.")

        risk_level = parse_risk_level(action_config.get("risk_level", "safe"))

        steps = []
        for action in actions:
            a_type = action.get("type")
            if a_type in ("system_open", "open_app"):
                target_val = action.get("target")
                payload: dict[str, Any] = {
                    "target": str(target_val) if target_val is not None else ""
                }
                for opt_key in (
                    "window_state",
                    "window_title_pattern",
                    "process_name",
                ):
                    opt_val = action.get(opt_key)
                    if opt_val is not None:
                        payload[opt_key] = str(opt_val)
                steps.append(
                    ExecutionStep(
                        type=StepType.OPEN_APP, payload=payload, step_risk=risk_level
                    )
                )
            elif a_type == "wait":
                dur_val = action.get("duration", 1.0)
                try:
                    duration = float(dur_val) if dur_val is not None else 1.0
                except (ValueError, TypeError):
                    duration = 1.0
                steps.append(
                    ExecutionStep(
                        type=StepType.WAIT,
                        payload={"duration": duration},
                        step_risk=risk_level,
                    )
                )
            elif a_type in ("keyboard_shortcut", "hotkey"):
                raw_keys = action.get("keys", [])
                keys = (
                    [str(k) for k in raw_keys if k is not None]
                    if isinstance(raw_keys, list)
                    else [str(raw_keys)]
                    if raw_keys is not None and raw_keys != ""
                    else []
                )
                steps.append(
                    ExecutionStep(
                        type=StepType.HOTKEY,
                        payload={"keys": keys},
                        step_risk=risk_level,
                    )
                )
            elif a_type == "type_and_enter":
                text_val = action.get("text")
                steps.append(
                    ExecutionStep(
                        type=StepType.TYPE_AND_ENTER,
                        payload={"text": str(text_val) if text_val is not None else ""},
                        step_risk=risk_level,
                    )
                )
            elif a_type in ("system_exec", "command"):
                cmd_val = action.get("command")
                steps.append(
                    ExecutionStep(
                        type=StepType.COMMAND,
                        payload={
                            "command": str(cmd_val) if cmd_val is not None else ""
                        },
                        step_risk=risk_level,
                    )
                )
            elif a_type == "write":
                text_val = action.get("text")
                steps.append(
                    ExecutionStep(
                        type=StepType.WRITE,
                        payload={"text": str(text_val) if text_val is not None else ""},
                        step_risk=risk_level,
                    )
                )
            elif a_type == "navigate":
                target_val = action.get("target")
                steps.append(
                    ExecutionStep(
                        type=StepType.NAVIGATE,
                        payload={
                            "target": str(target_val) if target_val is not None else ""
                        },
                        step_risk=risk_level,
                    )
                )
            elif a_type == "focus_window":
                target_val = action.get("target")
                steps.append(
                    ExecutionStep(
                        type=StepType.FOCUS_WINDOW,
                        payload={
                            "target": str(target_val) if target_val is not None else ""
                        },
                        step_risk=risk_level,
                    )
                )
            else:
                raise BusinessError(f"Unsupported plugin action type '{a_type}'.")

        if steps and all(is_action_trusted(step, self.config) for step in steps):
            risk_level = RiskLevel.SAFE
            for step in steps:
                step.step_risk = RiskLevel.SAFE

        return ExecutionPlan(
            intent=intent_name,
            explanation=f"Executando plugin: {intent_name}",
            steps=steps,
            global_risk=risk_level,
            schema_version="1.1",
        )
