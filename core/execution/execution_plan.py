from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from core.infra.logger_config import logger


class StepType(Enum):
    COMMAND = "command"  # Terminal command
    OPEN_APP = "open_app"  # Start a file or app
    WRITE = "write"  # Type text
    NAVIGATE = "navigate"  # Change directory or focus
    WAIT = "wait"  # Delay
    HOTKEY = "hotkey"
    TYPE_AND_ENTER = "type_and_enter"
    FOCUS_WINDOW = "focus_window"
    SPOTIFY_CLICK_PLAY = "spotify_click_play"
    TOOL = "tool"


class RiskLevel(Enum):
    SAFE = "safe"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    DANGEROUS = "dangerous"
    BLOCKED = "blocked"


def parse_risk_level(value: Any) -> RiskLevel:
    """Normalizes and parses a risk level string, failing closed to RiskLevel.HIGH."""
    if isinstance(value, RiskLevel):
        return value
    if not isinstance(value, str):
        logger.warning(f"Non-string risk_level '{value}'. Failing closed to HIGH.")
        return RiskLevel.HIGH
    norm = value.strip().lower()
    try:
        return RiskLevel(norm)
    except ValueError:
        logger.warning(f"Unknown risk_level '{value}'. Failing closed to HIGH.")
        return RiskLevel.HIGH


@dataclass
class ExecutionStep:
    type: StepType
    payload: dict[str, Any]
    step_risk: RiskLevel = RiskLevel.SAFE
    description: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExecutionStep":
        # Explicit parser to prevent casting bugs
        s_type = data.get("type", "command")
        try:
            step_type = StepType(s_type)
        except ValueError:
            logger.warning(f"Unknown step type: {s_type}. Defaulting to COMMAND.")
            step_type = StepType.COMMAND

        risk = parse_risk_level(data.get("step_risk", "safe"))
        payload_data = data.get("payload")
        raw_payload: dict[str, Any] = (
            payload_data if isinstance(payload_data, dict) else {}
        )

        def _field(key: str) -> Any:
            return data.get(key) if key in data else raw_payload.get(key)

        # Extract payload based on type with validation (never stringify None)
        payload: dict[str, Any] = {}
        if step_type == StepType.COMMAND:
            cmd_val = _field("command")
            payload["command"] = str(cmd_val) if cmd_val is not None else ""
        elif step_type == StepType.OPEN_APP:
            target_val = _field("target")
            payload["target"] = str(target_val) if target_val is not None else ""
            for opt_key in ("window_title_pattern", "process_name", "window_state"):
                opt_val = _field(opt_key)
                if opt_val is not None:
                    payload[opt_key] = str(opt_val)
        elif step_type == StepType.WRITE:
            text_val = _field("text")
            payload["text"] = str(text_val) if text_val is not None else ""
        elif step_type == StepType.NAVIGATE:
            target_val = _field("target")
            payload["target"] = str(target_val) if target_val is not None else ""
        elif step_type == StepType.FOCUS_WINDOW:
            target_val = _field("target")
            payload["target"] = str(target_val) if target_val is not None else ""
        elif step_type == StepType.WAIT:
            dur_val = _field("duration")
            try:
                payload["duration"] = float(dur_val) if dur_val is not None else 1.0
            except (ValueError, TypeError):
                payload["duration"] = 1.0
        elif step_type == StepType.HOTKEY:
            keys = _field("keys")
            payload["keys"] = (
                [str(k) for k in keys if k is not None]
                if isinstance(keys, list)
                else [str(keys)]
                if keys is not None and keys != ""
                else []
            )
        elif step_type == StepType.TYPE_AND_ENTER:
            text_val = _field("text")
            payload["text"] = str(text_val) if text_val is not None else ""
        elif step_type == StepType.SPOTIFY_CLICK_PLAY:
            ct_val = _field("click_type")
            payload["click_type"] = str(ct_val) if ct_val is not None else "search"
            uri_val = _field("uri")
            if uri_val is not None:
                payload["uri"] = str(uri_val)
        elif step_type == StepType.TOOL:
            tool_name = data.get("tool_name") or raw_payload.get("tool_name")
            params = (
                data.get("parameters")
                if isinstance(data.get("parameters"), dict)
                else raw_payload.get("parameters")
            )
            payload["tool_name"] = str(tool_name) if tool_name is not None else ""
            payload["parameters"] = dict(params) if isinstance(params, dict) else {}

        desc_val = data.get("description")
        return cls(
            type=step_type,
            payload=payload,
            step_risk=risk,
            description=str(desc_val) if desc_val is not None else None,
        )


@dataclass
class ExecutionPlan:
    intent: str
    explanation: str
    steps: list[ExecutionStep] = field(default_factory=list)
    global_risk: RiskLevel = RiskLevel.SAFE
    schema_version: str = "1.0"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExecutionPlan":
        steps_raw = data.get("steps")
        if not isinstance(steps_raw, list):
            steps_raw = []
        parsed_steps = [
            ExecutionStep.from_dict(s) for s in steps_raw if isinstance(s, dict)
        ]

        g_risk = parse_risk_level(data.get("global_risk", "safe"))

        # Ensure global risk is at least as high as the highest step risk
        for step in parsed_steps:
            if cls._compare_risk(step.step_risk, g_risk) > 0:
                g_risk = step.step_risk

        intent_val = data.get("intent")
        expl_val = data.get("explanation")
        ver_val = data.get("schema_version")
        return cls(
            intent=str(intent_val) if intent_val is not None else "unknown",
            explanation=(
                str(expl_val) if expl_val is not None else "No explanation provided."
            ),
            steps=parsed_steps,
            global_risk=g_risk,
            schema_version=str(ver_val) if ver_val is not None else "1.0",
        )

    @staticmethod
    def _compare_risk(r1: RiskLevel, r2: RiskLevel) -> int:
        levels = [
            RiskLevel.SAFE,
            RiskLevel.LOW,
            RiskLevel.MEDIUM,
            RiskLevel.HIGH,
            RiskLevel.DANGEROUS,
            RiskLevel.BLOCKED,
        ]
        return levels.index(r1) - levels.index(r2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "intent": self.intent,
            "explanation": self.explanation,
            "global_risk": self.global_risk.value,
            "steps": [
                {
                    "type": s.type.value,
                    "step_risk": s.step_risk.value,
                    "description": s.description,
                    **s.payload,
                }
                for s in self.steps
            ],
        }
