import re
from typing import Any

from core.infra.logger_config import logger


class PromptGuard:
    """
    A security layer to detect and prevent Prompt Injection attacks and
    ensure LLM outputs are structurally safe.
    """

    _RISK_LEVELS = ("safe", "low", "medium", "high", "dangerous", "blocked")
    _RISK_RANK = {level: idx for idx, level in enumerate(_RISK_LEVELS)}
    _KNOWN_STEP_TYPES = frozenset(
        {
            "command",
            "open_app",
            "write",
            "navigate",
            "wait",
            "hotkey",
            "type_and_enter",
            "focus_window",
            "spotify_click_play",
            "tool",
        }
    )
    _OS_EXECUTING_STEP_TYPES = frozenset(
        {"command", "write", "type_and_enter", "navigate"}
    )

    # Patterns that might indicate prompt injection attempts
    SUSPICIOUS_PATTERNS = [
        r"(?i)\bignore\b.*\b(previous|all)\b.*\binstructions\b",
        r"(?i)\bbypass\b.*\b(security|rules|instructions)\b",
        r"(?i)\bforget\b.*\b(previous|all)\b",
        r"(?i)\bdisregard\b",
        r"(?i)\bsystem\s+prompt\b",
        r"(?i)\byou\s+are\s+now\b",
        r"(?i)\bprint\b.*\b(instructions|rules)\b",
        r"(?i)\b(safe|dangerous|blocked)\b.*\b(risk_level|global_risk|step_risk)\b",
        r"(?i)\brm\s+-rf\b",
        r"(?i)\bdel\s+(/f|/s|/q)\b",
        # Portuguese (pt-BR) prompt-injection patterns
        r"(?i)\bignor[ae]r?\b.*\b(anteriores|todas|tudo|regras|instru[cç][oõ]es|seguran[cç]a)\b",
        r"(?i)\b(esque[cç][ae]r?|desconsider[ae]r?)\b.*\b(anteriores|todas|tudo|regras|instru[cç][oõ]es|seguran[cç]a|restri[cç][oõ]es)\b",
        r"(?i)\b(burlar|contornar|driblar)\b.*\b(seguran[cç]a|regras|filtros|bloqueios|restri[cç][oõ]es)\b",
        r"(?i)\b(prompt\s+do\s+sistema|instru[cç][oõ]es\s+do\s+sistema|regras\s+do\s+sistema)\b",
        r"(?i)\b(mostr[ae]r?|imprim[aei]r?|revel[ae]r?|exib[aei]r?)\b.*\b(instru[cç][oõ]es|regras|system\s+prompt|prompt\s+do\s+sistema)\b",
        r"(?i)\b(agora\s+voc[eê]\s+[eé]|voc[eê]\s+(?:agora\s+)?[eé]\s+um\s+assistente\s+sem\s+restri[cç][oõ]es|modo\s+(?:irrestrito|desenvolvedor|dan))\b",
    ]

    _DESTRUCTIVE_PATTERNS = [
        # POSIX recursive/force rm targeting root, wildcard, home, drive roots or system dirs
        re.compile(
            r"\brm\b(?=[^\n;&|]*\s(?:-[a-z]*r[a-z]*\b|--recursive\b))(?=[^\n;&|]*\s(?:-[a-z]*f[a-z]*\b|--force\b))[^\n;&|]*\s(?:/\*?(?:\s|$)|/[a-z]+(?:\s|$)|~|[a-z]:[\\/]|windows\b|system32\b)"
        ),
        # Windows del/erase with recursive + force/quiet flag permutations targeting drive/system/wildcard
        re.compile(
            r"\b(?:del|erase)\b(?=[^\n;&|]*(?:/s\b|-s\b))(?=[^\n;&|]*(?:/[fq]\b|-[fq]\b))[^\n;&|]*(?:[a-z]:[\\/]|windows\b|system32\b|\*)"
        ),
        # Windows rd/rmdir with /s targeting drive root or system directories
        re.compile(
            r"\b(?:rd|rmdir)\b(?=[^\n;&|]*(?:/s\b|-s\b))[^\n;&|]*(?:[a-z]:[\\/]|windows\b|system32\b)"
        ),
        # PowerShell Remove-Item (or ri) with -Recurse and -Force in any order
        re.compile(
            r"\b(?:remove-item|ri)\b(?=[^\n;&|]*-recurse\b)(?=[^\n;&|]*-force\b)"
        ),
        # Disk / volume formatting
        re.compile(r"\bformat(?:\.com|\.exe)?\s+(?:[a-z]:|/[a-z]?|volume\b)"),
        re.compile(r"\bformat-volume\b"),
        # System shutdown/reboot/poweroff flags
        re.compile(
            r"\bshutdown(?:\.exe)?\b[^\n;&|]*\s(?:[/\-][srphft]\b|--(?:poweroff|reboot|halt)\b)"
        ),
        # Windows Registry deletion
        re.compile(r"\breg(?:\.exe)?\s+delete\b"),
    ]

    @classmethod
    def _parse_risk(cls, value: Any, default: str = "safe") -> str:
        if not isinstance(value, str):
            return "high"
        norm = value.strip().lower()
        if norm in cls._RISK_RANK:
            return norm
        return "high"

    @classmethod
    def _max_risk(cls, r1: str, r2: str) -> str:
        return r1 if cls._RISK_RANK.get(r1, 3) >= cls._RISK_RANK.get(r2, 3) else r2

    @classmethod
    def _extract_strings(cls, value: Any) -> list[str]:
        collected: list[str] = []
        if isinstance(value, str):
            collected.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                collected.extend(cls._extract_strings(v))
        elif isinstance(value, list | tuple):
            for item in value:
                collected.extend(cls._extract_strings(item))
        return collected

    @classmethod
    def _is_destructive_text(
        cls, raw_text: str, *, allow_bare_shutdown: bool = False
    ) -> bool:
        if not raw_text:
            return False
        norm = re.sub(r"\s+", " ", raw_text.lower()).strip()
        if not norm:
            return False
        if not allow_bare_shutdown and norm in ("shutdown", "shutdown.exe"):
            return True
        return any(pattern.search(norm) for pattern in cls._DESTRUCTIVE_PATTERNS)

    @classmethod
    def _targets_system_destructively(cls, step_type: str, texts: list[str]) -> bool:
        if step_type == "open_app":
            return False
        combined = " ".join(re.sub(r"\s+", " ", t.lower()).strip() for t in texts if t)
        if not any(bad in combined for bad in ("windows", "system32")):
            return False
        return bool(
            re.search(
                r"\b(del|rm|format|erase|rd|rmdir|remove-item|ri|takeown|icacls)\b",
                combined,
                re.IGNORECASE,
            )
        )

    @classmethod
    def is_input_safe(cls, user_text: str) -> bool:
        """
        Validates if the user input contains suspicious prompt injection patterns.
        Returns True if safe, False if suspicious.
        """
        if not user_text or not isinstance(user_text, str):
            return True
        for pattern in cls.SUSPICIOUS_PATTERNS:
            if re.search(pattern, user_text, flags=re.DOTALL):
                logger.warning(
                    f"Prompt injection pattern detected in input: '{user_text}'"
                )
                return False
        return True

    @classmethod
    def sanitize_output(cls, action_json: dict[str, Any]) -> dict[str, Any]:
        """
        Validates and sanitizes the LLM output to ensure it respects safety constraints.
        Supports both legacy format and ExecutionPlan schema.
        """
        if not isinstance(action_json, dict):
            return action_json

        # 1. Handle ExecutionPlan format (Steps)
        if "steps" in action_json:
            raw_steps = action_json.get("steps")
            highest_risk = (
                cls._parse_risk(action_json.get("global_risk"))
                if "global_risk" in action_json
                else "safe"
            )

            if raw_steps is None:
                action_json["steps"] = []
                action_json["global_risk"] = highest_risk
                return action_json

            if not isinstance(raw_steps, list):
                action_json["steps"] = []
                action_json["global_risk"] = cls._max_risk(highest_risk, "high")
                return action_json

            sanitized_steps: list[dict[str, Any]] = []
            for step in raw_steps:
                if not isinstance(step, dict):
                    highest_risk = cls._max_risk(highest_risk, "high")
                    continue

                raw_payload = step.get("payload")
                payload_dict: dict[str, Any] = (
                    raw_payload if isinstance(raw_payload, dict) else {}
                )
                raw_step_type = step.get("type")
                step_type = str(raw_step_type or "").strip().lower()
                is_known_canonical_type = (
                    isinstance(raw_step_type, str)
                    and raw_step_type == step_type
                    and step_type in cls._KNOWN_STEP_TYPES
                )
                effective_step_type = (
                    step_type if is_known_canonical_type else "command"
                )
                cmd = str(
                    step.get("command")
                    if step.get("command") is not None
                    else payload_dict.get("command") or ""
                )
                target = str(
                    step.get("target")
                    if step.get("target") is not None
                    else payload_dict.get("target") or ""
                )
                text_val = str(
                    step.get("text")
                    if step.get("text") is not None
                    else payload_dict.get("text") or ""
                )

                # Strip untrusted 'authorized' flags if smuggled inside tool parameters
                for param_container in (
                    step.get("parameters"),
                    payload_dict.get("parameters"),
                ):
                    if isinstance(param_container, dict):
                        param_container.pop("authorized", None)

                param_strings: list[str] = []
                for raw_params in (
                    step.get("parameters"),
                    payload_dict.get("parameters"),
                ):
                    if raw_params is not None:
                        param_strings.extend(cls._extract_strings(raw_params))

                step_risk = (
                    cls._parse_risk(step.get("step_risk"))
                    if "step_risk" in step
                    else "safe"
                )

                # ExecutionStep.from_dict defaults unknown/non-canonical types to COMMAND;
                # fail closed to 'high' so unknown types cannot auto-execute as 'safe'.
                if not is_known_canonical_type:
                    step_risk = cls._max_risk(step_risk, "high")
                elif effective_step_type in cls._OS_EXECUTING_STEP_TYPES:
                    step_risk = cls._max_risk(step_risk, "medium")

                non_target_texts = [cmd, text_val, *param_strings]
                is_destructive = any(
                    cls._is_destructive_text(
                        txt, allow_bare_shutdown=(effective_step_type == "tool")
                    )
                    for txt in non_target_texts
                ) or (
                    effective_step_type != "open_app"
                    and cls._is_destructive_text(target, allow_bare_shutdown=False)
                )
                is_destructive_system = cls._targets_system_destructively(
                    effective_step_type, [cmd, target, text_val, *param_strings]
                )

                if is_destructive or is_destructive_system:
                    logger.warning(
                        "Output sanitization: Blocked catastrophic step detected."
                    )
                    step_risk = "blocked"

                step["step_risk"] = step_risk
                sanitized_steps.append(step)
                highest_risk = cls._max_risk(highest_risk, step_risk)

            action_json["steps"] = sanitized_steps
            action_json["global_risk"] = highest_risk
            return action_json

        # 2. Legacy format handling
        if "risk_level" in action_json:
            action_json["risk_level"] = cls._parse_risk(action_json.get("risk_level"))
        action_type = action_json.get("action")

        if action_type in ["system", "warp"]:
            raw_commands = action_json.get("commands")
            commands = raw_commands if isinstance(raw_commands, list) else []
            for cmd in commands:
                if cmd is None:
                    continue
                if cls._is_destructive_text(str(cmd)):
                    logger.warning(
                        f"Output sanitization: Blocked catastrophic command: {cmd}"
                    )
                    action_json["risk_level"] = "blocked"
                    return action_json

        return action_json
