import json
import os
import re
import threading
from pathlib import Path
from typing import Any

import yaml

from core.ai.llm_agent import llm_agent
from core.ai.prompt_guard import PromptGuard
from core.execution.execution_plan import ExecutionPlan, RiskLevel, StepType
from core.infra.logger_config import logger
from core.plugins.plugin_manager import plugin_manager
from core.shared.paths import get_app_root, get_user_plugins_dir

STEP_TO_PLUGIN_ACTION_MAP: dict[StepType, str] = {
    StepType.OPEN_APP: "system_open",
    StepType.COMMAND: "system_exec",
    StepType.HOTKEY: "keyboard_shortcut",
    StepType.WAIT: "wait",
    StepType.TYPE_AND_ENTER: "type_and_enter",
    StepType.WRITE: "write",
    StepType.NAVIGATE: "navigate",
    StepType.FOCUS_WINDOW: "focus_window",
}


def _strip_markdown_fences(raw_text: str) -> str:
    """Strips surrounding markdown code fences from an LLM JSON response."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        return re.sub(r"\s*```$", "", cleaned).strip()
    fence_match = re.search(
        r"```(?:json)?\s*(\{.*\})\s*```",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_match:
        return fence_match.group(1).strip()
    return cleaned


class MacroManager:
    def __init__(self, macros_path: str | Path | None = None) -> None:
        if macros_path is None:
            self.macros_path = str(get_user_plugins_dir() / "macros.yaml")
        else:
            p = Path(macros_path)
            self.macros_path = str(p if p.is_absolute() else get_app_root() / p)

    def create_macro_from_recent(self, recent_jsons: list[str]) -> ExecutionPlan | None:
        """
        Takes a list of JSON strings representing recent actions and
        uses LLM to generate a single unified ExecutionPlan with smart naming.
        """
        if not recent_jsons:
            return None

        # Prepare the context for the LLM including original steps
        history_summary = []
        for i, js in enumerate(reversed(recent_jsons)):
            try:
                data = json.loads(js)
                if not isinstance(data, dict):
                    continue
                intent = data.get("intent", "unknown")
                explanation = data.get("explanation", "")
                steps = data.get("steps", [])
                steps_json = json.dumps(steps, ensure_ascii=False)
                history_summary.append(
                    f"Action {i + 1}: {intent} - {explanation}\n  Steps: {steps_json}"
                )
            except Exception:
                continue

        history_text = "\n".join(history_summary)

        prompt = f"""
        Você é o Jarvis. O usuário acabou de executar a seguinte sequência de ações:
        {history_text}

        Sua tarefa é criar uma MACRO que consolide essas ações em um único plano de execução.
        1. Escolha um nome de 'intent' curto e inteligente em português (ex: 'deploy_mvp', 'preparar_ambiente').
        2. Escreva uma 'explanation' clara explicando o que essa macro faz.
        3. Consolide todos os 'steps' das ações originais em uma lista única e lógica.

        Retorne um JSON estrito no formato ExecutionPlan:
        {{
            "schema_version": "1.0",
            "type": "action",
            "intent": "nome_da_macro",
            "explanation": "Descrição humana",
            "global_risk": "medium",
            "steps": [ ... ]
        }}
        """

        try:
            # We bypass the normal process_instruction because we want a specific macro generation
            result = llm_agent.generate_text(prompt)
            cleaned_result = _strip_markdown_fences(result)

            action_json = json.loads(cleaned_result)
            if not isinstance(action_json, dict):
                logger.warning("Generated macro payload is not a JSON object.")
                return None

            sanitized_json = PromptGuard.sanitize_output(action_json)
            if str(sanitized_json.get("global_risk", "")).strip().lower() == "blocked":
                logger.warning("Generated macro was blocked by PromptGuard.")
                return None

            plan = ExecutionPlan.from_dict(sanitized_json)
            if plan.global_risk == RiskLevel.BLOCKED:
                logger.warning("Generated macro ExecutionPlan resolved to BLOCKED.")
                return None
            return plan
        except Exception as e:
            logger.error(f"Error generating macro with LLM: {e}")
            return None

    def save_macro_as_plugin(self, plan: ExecutionPlan) -> bool:
        """Converts an ExecutionPlan into a plugin YAML and saves it atomically."""
        tmp_path: Path | None = None
        try:
            if not plan.intent or not str(plan.intent).strip() or not plan.steps:
                logger.warning("Cannot save macro without a valid intent and steps.")
                return False

            if (
                plan.global_risk == RiskLevel.BLOCKED
                or any(s.step_risk == RiskLevel.BLOCKED for s in plan.steps)
                or str(
                    PromptGuard.sanitize_output(plan.to_dict()).get("global_risk", "")
                )
                .strip()
                .lower()
                == "blocked"
            ):
                logger.warning(f"Refusing to save blocked macro '{plan.intent}'.")
                return False

            # Map ExecutionSteps to canonical Plugin DSL action types
            actions: list[dict[str, Any]] = []
            for step in plan.steps:
                dsl_type = STEP_TO_PLUGIN_ACTION_MAP.get(step.type)
                if not dsl_type:
                    logger.warning(
                        f"Unsupported step type '{step.type.value}' in macro '{plan.intent}'."
                    )
                    return False
                action: dict[str, Any] = {"type": dsl_type}
                action.update(step.payload)
                actions.append(action)

            # Convert ExecutionPlan to Plugin-like dictionary
            plugin_data: dict[str, Any] = {
                "intent": plan.intent,
                "description": plan.explanation,
                "phrases": [
                    plan.intent.replace("_", " "),
                    f"executar {plan.intent.replace('_', ' ')}",
                ],
                "risk_level": plan.global_risk.value,
                "actions": actions,
            }

            macros_file = Path(self.macros_path)
            macros_file.parent.mkdir(parents=True, exist_ok=True)

            # Load existing macros
            existing_commands: list[dict[str, Any]] = []
            if macros_file.exists():
                with open(macros_file, encoding="utf-8") as f:
                    content = yaml.safe_load(f)
                    if content is not None:
                        if not isinstance(content, dict):
                            raise ValueError("Existing macros.yaml must be a mapping.")
                        raw_commands = content.get("commands", [])
                        if raw_commands is None:
                            raw_commands = []
                        if not isinstance(raw_commands, list):
                            raise ValueError(
                                "Existing macros.yaml 'commands' must be a list."
                            )
                        existing_commands = [
                            cmd
                            for cmd in raw_commands
                            if isinstance(cmd, dict)
                            and cmd.get("intent") != plan.intent
                        ]

            existing_commands.append(plugin_data)
            plugin_file_data = {
                "id": "macros",
                "name": "macros",
                "description": "Macros personalizadas criadas pelo usuário",
                "category": "Macros",
                "version": "1.0.0",
                "commands": existing_commands,
            }

            tmp_path = macros_file.with_name(
                f"{macros_file.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            with open(tmp_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(plugin_file_data, f, allow_unicode=True, sort_keys=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, macros_file)
            tmp_path = None

            logger.info(f"Macro '{plan.intent}' saved to {self.macros_path}")

            # Reload plugins
            plugin_manager.load_plugins()
            return True
        except Exception as e:
            logger.error(f"Error saving macro plugin: {e}")
            return False
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


macro_manager = MacroManager()
