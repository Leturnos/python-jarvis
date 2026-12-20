"""Core dispatching logic for Jarvis actions.

This module contains the ActionDispatcher class, which is responsible for
orchestrating the execution of both static (wakeword-based) and dynamic
(LLM-based) actions, while ensuring security through user confirmation.
"""

import json
import threading
from collections.abc import Callable
from functools import wraps
from typing import Any, cast

from core.ai.command_resolver import CommandResolver
from core.ai.conversation_memory import conversation_memory
from core.ai.llm_agent import llm_agent
from core.ai.prompt_guard import PromptGuard
from core.audio.audio_cues import CueType
from core.audio.tts_engine import TTSEngine
from core.execution.execution_plan import (
    ExecutionPlan,
    ExecutionStep,
    RiskLevel,
    StepType,
    parse_risk_level,
)
from core.execution.plan_builder import PlanBuilder, is_action_trusted
from core.execution.step_executor import StepExecutor
from core.infra.logger_config import logger
from core.persistence.history_db import history_manager
from core.plugins.macro_manager import macro_manager
from core.plugins.plugin_manager import plugin_manager
from core.runtime.state import JarvisState, state_manager
from core.shared.errors import BusinessError
from core.shared.utils import time_it
from core.tools.dev_port_tool import DevPortTool
from core.tools.tool_registry import tool_registry
from core.ui.security_ui import SecurityDialog


def _serialized_execution[F: Callable[..., Any]](fn: F) -> F:
    """Serializes ActionDispatcher public entry points using its re-entrant lock."""

    @wraps(fn)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        lock = getattr(self, "_exec_lock", None)
        if lock is not None and hasattr(lock, "_is_owned"):
            with lock:
                return fn(self, *args, **kwargs)
        return fn(self, *args, **kwargs)

    return cast(F, wrapper)


class ActionDispatcher:
    """Central hub for coordinating action execution, security validation, and routing.

    The ActionDispatcher receives instructions (either from wake words or dynamic LLM analysis),
    converts them into execution plans (if not already structured), validates them against
    security policies (PromptGuard), requests user authorization when necessary, and
    orchestrates the step-by-step execution.
    """

    def __init__(
        self,
        config: dict[str, Any],
        step_executor: StepExecutor,
        tts_engine: TTSEngine,
        plan_builder: PlanBuilder,
        audio_stream: Any = None,
        audio_cue_manager: Any = None,
    ) -> None:
        """Initializes the ActionDispatcher with its dependencies.

        Args:
            config (dict): The configuration dictionary.
            step_executor (StepExecutor): The step execution runner.
            tts_engine (TTSEngine): The text-to-speech engine.
            plan_builder (PlanBuilder): The execution plan builder.
            audio_stream (optional): The PyAudio stream for secondary recording tasks.
            audio_cue_manager (optional): Audio cue manager for audio cues.
        """
        self.config = config
        self.step_executor = step_executor
        self.tts_engine = tts_engine
        self.plan_builder = plan_builder
        self.audio_stream = audio_stream
        self.audio_cue_manager = audio_cue_manager
        self.last_input_text = "N/A"
        self.last_input_source = "voice"
        self.last_confidence = 1.0
        self.waiting_for_auth = False
        self.active_dialog: SecurityDialog | None = (
            None  # Access for main.py voice confirmation
        )
        self.last_plan: ExecutionPlan | None = None
        self._active_tool_replay: dict[str, Any] | None = None
        self._skip_tts_for_current_dynamic = False
        self._auth_exec_state = threading.local()
        self._exec_lock = threading.RLock()
        self._callbacks_bound = False
        self._bind_tool_callbacks()

    def _bind_tool_callbacks(self) -> None:
        """Injects system-level callbacks (e.g. TTS speech) into registered tools."""
        if self._callbacks_bound:
            return
        try:
            from core.tools.timer_tool import TimerTool  # noqa: PLC0415
            from core.tools.tool_registry import tool_registry  # noqa: PLC0415

            timer = tool_registry.get_tool("timer")
            if isinstance(timer, TimerTool):
                timer.set_tts_callback(self.tts_engine.speak)
                self._callbacks_bound = True
        except Exception as e:
            logger.debug(f"Could not bind tool callbacks on dispatcher init: {e}")

    @_serialized_execution
    def handle_plan(self, plan: ExecutionPlan) -> bool:
        """Processes an ExecutionPlan, including validation and user confirmation.

        This is the main entry point for structured execution. It handles security
        sanitization via PromptGuard, determines if a dry-run confirmation is required
        based on the risk level and config, and finally delegates to execute_plan.

        Args:
            plan (ExecutionPlan): The structured plan to be processed.

        Returns:
            bool: True if the plan was successfully executed, False if blocked,
                rejected, or if execution failed.
        """
        logger.info(
            f"Handling execution plan: {plan.intent} (Risk: {plan.global_risk.value})"
        )

        if plan.intent == "explain_last_action":
            self._handle_explain_last_action()
            return True

        # Handle built-in system states
        if plan.intent in ("sleep", "dormir", "parar_de_ouvir", "stop_listening"):
            logger.info("System command: Entering SLEEPING state.")
            response_msg = "Indo dormir. Use o atalho ou a bandeja para me acordar."
            self.tts_engine.speak(response_msg)
            state_manager.set_state(JarvisState.SLEEPING)
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                plan.intent,
                plan.global_risk.value,
                "success",
                confidence=self.last_confidence,
            )
            conversation_memory.record_turn(
                user_query=self.last_input_text,
                assistant_response=response_msg,
                intent=plan.intent,
            )
            return True

        if plan.intent in ("mute", "silenciar"):
            logger.info("System command: Entering MUTED state.")
            response_msg = "Silenciado."
            self.tts_engine.speak(response_msg)
            state_manager.set_state(JarvisState.MUTED)
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                plan.intent,
                plan.global_risk.value,
                "success",
                confidence=self.last_confidence,
            )
            conversation_memory.record_turn(
                user_query=self.last_input_text,
                assistant_response=response_msg,
                intent=plan.intent,
            )
            return True

        orig_plan = plan
        # 1. Prompt Guard Validation
        sanitized_dict = PromptGuard.sanitize_output(plan.to_dict())
        plan = ExecutionPlan.from_dict(sanitized_dict)

        if plan.global_risk == RiskLevel.BLOCKED:
            logger.warning("Plan blocked by PromptGuard!")
            self.tts_engine.speak("Ação bloqueada por segurança.")
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                plan.intent,
                plan.global_risk.value,
                "blocked",
                confidence=self.last_confidence,
                error_msg="Policy Blocked",
                action_json=json.dumps(plan.to_dict(), ensure_ascii=False),
            )
            return False

        # Evaluate trusted apps scoping to lower risk if all steps are authorized
        if plan.steps and all(
            is_action_trusted(step, self.config) for step in plan.steps
        ):
            logger.info(
                f"Plan '{plan.intent}' steps verified against trusted_apps. Lowering risk level to SAFE."
            )
            plan.global_risk = RiskLevel.SAFE
            orig_plan.global_risk = RiskLevel.SAFE
            for step in plan.steps:
                step.step_risk = RiskLevel.SAFE
            for step in orig_plan.steps:
                step.step_risk = RiskLevel.SAFE

        # 2. Check if Dry-run / mandatory confirmation is needed
        dry_run_config = self.config.get("dry_run", {})
        if not isinstance(dry_run_config, dict):
            dry_run_config = {}

        has_git_commit_step = any(
            step.type == StepType.TOOL
            and str(step.payload.get("tool_name") or "").strip().lower() == "git"
            and isinstance(step.payload.get("parameters"), dict)
            and str(step.payload["parameters"].get("action") or "").strip().lower()
            == "commit"
            for step in plan.steps
        )

        require_confirmation = bool(dry_run_config.get("enabled", True))

        if plan.global_risk == RiskLevel.SAFE and dry_run_config.get(
            "bypass_for_safe_intents", True
        ):
            require_confirmation = False

        if plan.global_risk == RiskLevel.DANGEROUS or has_git_commit_step:
            require_confirmation = True

        if require_confirmation:
            if not self._confirm_dry_run(plan):
                logger.info("Plan rejected by user.")
                history_manager.log_execution(
                    self.last_input_text,
                    self.last_input_source,
                    plan.intent,
                    plan.global_risk.value,
                    "denied",
                    confidence=self.last_confidence,
                    error_msg="User Refused",
                    action_json=json.dumps(plan.to_dict(), ensure_ascii=False),
                )
                state_manager.set_state(JarvisState.IDLE)
                return False

        # 3. Execute (thread-local flag prevents cross-thread authorization leakage)
        auth_state = getattr(self, "_auth_exec_state", None)
        prev_authorized = (
            bool(getattr(auth_state, "executing_authorized_plan", False))
            if auth_state is not None
            else False
        )
        if auth_state is not None:
            auth_state.executing_authorized_plan = True
        try:
            return bool(self.execute_plan(plan))
        finally:
            if auth_state is not None:
                auth_state.executing_authorized_plan = prev_authorized

    def _confirm_dry_run(self, plan: ExecutionPlan) -> bool:
        """Requests user confirmation for the execution plan."""
        logger.info(f"Requesting confirmation for plan: {plan.intent}")
        state_manager.set_state(
            JarvisState.CONFIRMING_DRY_RUN, context={"plan": plan.to_dict()}
        )

        self.tts_engine.speak(
            f"Planejo o seguinte: {plan.explanation}. Posso executar?"
        )

        action_desc = (
            f"{plan.intent.upper()}\n\n{plan.explanation}\n\nSteps:\n"
            + "\n".join(
                [f"- {s.type.value}: {s.description or ''}" for s in plan.steps]
            )
        )

        self.active_dialog = SecurityDialog(action_desc)
        self.waiting_for_auth = True
        try:
            # UI blocks here (controller handles voice confirmation via active_dialog)
            result = self.active_dialog.ask()
        finally:
            self.waiting_for_auth = False
            self.active_dialog = None
        return bool(result)

    @time_it
    def execute_plan(self, plan: ExecutionPlan) -> bool:
        """Executes an ExecutionPlan step by step with isolation.

        Each step in the plan is executed sequentially. If any step fails, the
        entire plan is aborted, the failure is logged, and the user is notified.

        Args:
            plan (ExecutionPlan): The validated plan to execute.

        Returns:
            bool: True if all steps were executed successfully, False otherwise.
        """
        logger.info(f"Starting execution of plan: {plan.intent}")
        state_manager.set_state(JarvisState.EXECUTING, context={"intent": plan.intent})
        self.last_plan = plan
        self.step_executor.clear_session_state()

        action_json = json.dumps(plan.to_dict())

        try:
            for i, step in enumerate(plan.steps):
                logger.info(
                    f"Step {i + 1}/{len(plan.steps)}: {step.type.value} - {step.description or ''}"
                )

                exec_step = step
                auth_state = getattr(self, "_auth_exec_state", None)
                is_authorized_plan = bool(
                    getattr(auth_state, "executing_authorized_plan", False)
                    if auth_state is not None
                    else False
                )
                if is_authorized_plan and step.type == StepType.TOOL:
                    t_name = str(step.payload.get("tool_name") or "").strip().lower()
                    t_params = step.payload.get("parameters")
                    if (
                        t_name == "git"
                        and isinstance(t_params, dict)
                        and str(t_params.get("action") or "").strip().lower()
                        == "commit"
                        and step.step_risk
                        in (RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.DANGEROUS)
                    ):
                        exec_params = {
                            k: v for k, v in t_params.items() if k != "authorized"
                        }
                        exec_params["authorized"] = True
                        exec_step = ExecutionStep(
                            type=step.type,
                            payload={**step.payload, "parameters": exec_params},
                            step_risk=step.step_risk,
                            description=step.description,
                        )

                success = self.step_executor.execute_step(exec_step)
                if not success:
                    logger.error(f"Step {i + 1} failed. Aborting plan.")
                    state_manager.set_state(
                        JarvisState.ERROR,
                        context={"error": f"Step {i + 1} failed: {step.type.value}"},
                    )
                    history_manager.log_execution(
                        self.last_input_text,
                        self.last_input_source,
                        plan.intent,
                        plan.global_risk.value,
                        "failed",
                        confidence=self.last_confidence,
                        error_msg=f"Failed at step {i + 1}",
                        action_json=action_json,
                        # end step loop
                    )
                    return False

            logger.info("Plan executed successfully.")
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                plan.intent,
                plan.global_risk.value,
                "success",
                confidence=self.last_confidence,
                action_json=action_json,
            )

            raw_completion = (
                self.config.get("voice_activation", {}).get("completion_phrase")
                if isinstance(self.config, dict)
                else None
            )
            completion_phrase = (
                raw_completion.strip()
                if isinstance(raw_completion, str) and raw_completion.strip()
                else "Pronto!"
            )

            conversation_memory.record_turn(
                user_query=self.last_input_text,
                assistant_response=plan.explanation or completion_phrase,
                intent=plan.intent,
            )
            if self.audio_cue_manager:
                self.audio_cue_manager.play_cue(CueType.ACTION_COMPLETED)
            self.tts_engine.speak(completion_phrase)
            state_manager.set_state(JarvisState.IDLE)
            return True
        except Exception as e:
            logger.error(f"Critical error during plan execution: {e}")
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                plan.intent,
                plan.global_risk.value,
                "failed",
                confidence=self.last_confidence,
                error_msg=str(e),
                action_json=action_json,
            )
            state_manager.set_state(JarvisState.ERROR, context={"error": str(e)})
            return False

    def replay_last_command(self) -> bool:
        """Fetches the last successful action from history and executes it again.

        This method retrieves the most recent successful execution plan from the
        SQLite database, reconstructs it, and triggers a new execution via handle_plan.

        Returns:
            bool: True if the replay was successful, False otherwise.

        Raises:
            BusinessError: If no recent successful commands are found in history.
        """
        logger.info("Replaying last successful command...")
        last_json = history_manager.get_last_successful_json()

        if not last_json:
            logger.warning("No successful command found in history to replay.")
            self.tts_engine.speak("Não encontrei nenhuma ação recente para repetir.")
            raise BusinessError("No successful command found in history to replay.")

        try:
            data = json.loads(last_json)
            replay_type = data.get("type")

            if replay_type == "tool_call":
                tool_name = str(data.get("tool_name", ""))
                original_query = str(data.get("original_query") or self.last_input_text)
                logger.info(f"Replaying tool_call: {tool_name} ({original_query})")
                return self.handle_tool_call(
                    original_query=original_query,
                    action_json=data,
                )

            if replay_type == "chat":
                logger.info("Replaying last chat response.")
                if data.get("original_query"):
                    self.last_input_text = str(data["original_query"])
                self.handle_dynamic(
                    {
                        "type": "chat",
                        "message": data.get("message", "Sem resposta."),
                    }
                )
                return True

            if replay_type == "local_media":
                intent_name = str(data.get("intent", ""))
                logger.info(f"Replaying local media command: {intent_name}")
                return self.handle_local_media_command(intent_name)

            plan = ExecutionPlan.from_dict(data)
            logger.info(f"Reconstructing plan for replay: {plan.intent}")

            # Use handle_plan to trigger confirmation if needed for the replay
            return self.handle_plan(plan)
        except Exception as e:
            logger.error(f"Error during replay reconstruction: {e}")
            self.tts_engine.speak("Erro ao repetir a última ação.")
            return False

    def initiate_macro_creation(self, n: int = 3) -> bool:
        """Flow to create a macro from the last N actions.

        This method analyzes the recent execution history, proposes a new intelligent
        macro (plugin) using the MacroManager, and asks for user confirmation
        before saving it to the filesystem.

        Args:
            n (int): The number of recent actions to consider for the macro. Defaults to 3.

        Returns:
            bool: True if the macro was successfully created and saved, False otherwise.

        Raises:
            BusinessError: If there isn't enough history to form a macro.
        """
        logger.info(f"Initiating macro creation from last {n} actions.")
        recent_jsons = history_manager.get_recent_history_json(n)

        if not recent_jsons:
            self.tts_engine.speak(
                "Não encontrei ações recentes suficientes para criar uma macro."
            )
            raise BusinessError(f"Insufficient history (requested {n} items).")

        # 1. Use MacroManager to propose a plan
        plan = macro_manager.create_macro_from_recent(recent_jsons)

        if not plan:
            self.tts_engine.speak("Erro ao gerar a macro inteligente.")
            return False

        # 2. Use the existing dry-run confirmation logic
        if self._confirm_dry_run(plan):
            # 3. If approved, save as plugin
            success = macro_manager.save_macro_as_plugin(plan)
            state_manager.set_state(JarvisState.IDLE)
            if success:
                self.tts_engine.speak(f"Macro '{plan.intent}' salva com sucesso!")
                return True
            else:
                self.tts_engine.speak("Erro ao salvar o arquivo da macro.")
                return False

        state_manager.set_state(JarvisState.IDLE)
        return False

    def _handle_explain_last_action(self) -> None:
        """Fetches the last successful action and asks LLM to explain it."""
        last_json = history_manager.get_last_successful_json()
        if not last_json:
            self.tts_engine.speak("Não encontrei nenhuma ação recente para explicar.")
            return

        prompt = (
            f"O usuário perguntou o que você acabou de fazer. "
            f"Aqui está o JSON da sua última ação técnica: {last_json}\n"
            f"Explique de forma curta, natural e humana o que você fez. "
            f"Não explique o JSON, explique a ação."
        )

        try:
            explanation = llm_agent.generate_text(prompt)
            self.tts_engine.speak(explanation)
        except Exception as e:
            logger.error(f"Error generating explanation: {e}")
            self.tts_engine.speak("Tive um problema ao tentar gerar a explicação.")

    # check authorization for dangerous actions
    def _check_authorization(self, action_config: dict[str, Any]) -> bool:
        risk_enum = parse_risk_level(action_config.get("risk_level", "safe"))
        risk_level = risk_enum.value
        intent = str(
            action_config.get("intent") or action_config.get("action") or "unknown"
        )

        if risk_enum == RiskLevel.BLOCKED:
            logger.warning("Blocked action detected!")
            self.tts_engine.speak(
                "Atenção: Ação catastrófica detectada. Comando bloqueado por segurança."
            )
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                intent,
                risk_level,
                "blocked",
                confidence=self.last_confidence,
                error_msg="Policy Blocked",
            )
            return False

        if risk_enum == RiskLevel.DANGEROUS:
            logger.warning("Dangerous action detected! Requesting authorization...")
            state_manager.set_state(
                JarvisState.CONFIRMING_DRY_RUN, context={"intent": intent}
            )

            self.tts_engine.speak("Ação perigosa detectada. Deseja autorizar?")

            action_desc = str(
                action_config.get("description")
                or action_config.get("intent")
                or action_config.get("action")
                or "Ação do sistema"
            )
            self.active_dialog = SecurityDialog(action_desc)
            self.waiting_for_auth = True
            try:
                result = self.active_dialog.ask()
            finally:
                self.waiting_for_auth = False
                self.active_dialog = None

            if not result:
                state_manager.set_state(JarvisState.IDLE)
                history_manager.log_execution(
                    self.last_input_text,
                    self.last_input_source,
                    intent,
                    risk_level,
                    "denied",
                    confidence=self.last_confidence,
                    error_msg="User Refused",
                )
            return bool(result)

        return True

    def _build_plan_for_config(
        self, action_config: dict[str, Any]
    ) -> ExecutionPlan | None:
        action_type = action_config.get("action")
        if action_type == "warp":
            return self.plan_builder.build_warp_plan(action_config)
        if action_type == "system":
            return self.plan_builder.build_system_plan(action_config)
        if action_type == "plugin":
            return self.plan_builder.build_plugin_plan(action_config)
        return None

    @_serialized_execution
    def handle(self, wakeword_name: str, confidence: float = 1.0) -> None:
        """Handles a static wakeword command by building its plan and executing via handle_plan."""
        logger.info(f"Dispatching action for: {wakeword_name}")
        self.last_confidence = confidence
        self.last_input_text = wakeword_name
        self.last_input_source = "wakeword"
        wakewords = self.config.get("wakewords", {})

        if wakeword_name not in wakewords:
            logger.error(f"No configuration found for wakeword: {wakeword_name}")
            self.tts_engine.speak("Comando não configurado.")
            return

        action_config = wakewords[wakeword_name]

        if (
            parse_risk_level(action_config.get("risk_level", "safe"))
            == RiskLevel.BLOCKED
        ):
            self._check_authorization(action_config)
            return

        try:
            plan = self._build_plan_for_config(action_config)
            if plan is None:
                logger.error(f"Unknown action: {action_config.get('action')}")
                self.tts_engine.speak("Tipo de ação desconhecida.")
                return
            self.handle_plan(plan)
        except BusinessError as e:
            logger.error(f"Failed to build plan for static action: {e}")
            self.tts_engine.speak(str(e))

    def dispatch_dynamic_action(self, action_config: dict[str, Any]) -> None:
        """Dispatches a dynamic action config by delegating to handle_dynamic."""
        self.handle_dynamic(action_config)

    @_serialized_execution
    def handle_dynamic(self, action_config: dict[str, Any]) -> None:
        """Handles a dynamic action by building its plan and routing through handle_plan."""
        logger.info(f"Dispatching dynamic action: {action_config}")

        type_hint = action_config.get("type", "action")
        if type_hint == "chat":
            msg = action_config.get("message", "Sem resposta.")
            if not getattr(self, "_skip_tts_for_current_dynamic", False):
                self.tts_engine.speak(msg)

            active_tool = getattr(self, "_active_tool_replay", None)
            if isinstance(active_tool, dict):
                logged_intent = str(active_tool.get("intent") or "tool_call")
                action_payload = active_tool
            else:
                logged_intent = "chat"
                action_payload = {
                    "schema_version": "1.0",
                    "type": "chat",
                    "intent": "chat",
                    "explanation": msg,
                    "message": msg,
                    "original_query": self.last_input_text,
                }

            conversation_memory.record_turn(
                user_query=self.last_input_text,
                assistant_response=msg,
                intent=logged_intent,
            )
            history_manager.log_execution(
                self.last_input_text,
                self.last_input_source,
                logged_intent,
                "safe",
                "success",
                confidence=self.last_confidence,
                action_json=json.dumps(action_payload, ensure_ascii=False),
            )
            return

        if (
            parse_risk_level(action_config.get("risk_level", "safe"))
            == RiskLevel.BLOCKED
        ):
            self._check_authorization(action_config)
            return

        try:
            plan = self._build_plan_for_config(action_config)
            if plan is None:
                logger.error(f"Unknown dynamic action: {action_config.get('action')}")
                return
            self.handle_plan(plan)
        except BusinessError as e:
            logger.error(f"Failed to build plan for dynamic action: {e}")
            self.tts_engine.speak(str(e))

    @_serialized_execution
    def handle_tool_call(
        self, original_query: str, action_json: dict[str, Any], notifier: Any = None
    ) -> bool:
        """Executes a tool call, synthesizes the response, and dispatches the resulting action or chat."""
        self.last_input_text = original_query
        tool_name = str(action_json.get("tool_name", ""))
        raw_params = action_json.get("parameters", {})
        params = raw_params if isinstance(raw_params, dict) else {}

        # Copy params without any untrusted 'authorized' key so replay JSON never persists auth.
        replay_params = {k: v for k, v in params.items() if k != "authorized"}
        exec_params = dict(replay_params)

        self._bind_tool_callbacks()

        # Security check for destructive/mutating actions in tools
        if tool_name == "dev_port" and DevPortTool.is_destructive_action(
            exec_params.get("action")
        ):
            target_port = exec_params.get("port")
            auth_config = {
                "intent": f"kill_port_{target_port}",
                "action": f"kill_port_{target_port}",
                "risk_level": "dangerous",
                "description": f"Finalizar processo ocupando a porta {target_port}",
            }
            if not self._check_authorization(auth_config):
                return False
            exec_params["authorized"] = True
        elif (
            tool_name == "git"
            and str(exec_params.get("action", "")).strip().lower() == "commit"
        ):
            commit_msg = str(exec_params.get("message") or "").strip()
            workspace = str(exec_params.get("workspace") or ".")
            commit_plan = ExecutionPlan(
                intent="git_commit",
                explanation=(
                    f"Executar git commit em '{workspace}' com mensagem '{commit_msg}'"
                ),
                steps=[
                    ExecutionStep(
                        type=StepType.TOOL,
                        payload={
                            "tool_name": "git",
                            "parameters": dict(replay_params),
                        },
                        step_risk=RiskLevel.MEDIUM,
                        description=f"Commitar alterações no Git: {commit_msg}",
                    )
                ],
                global_risk=RiskLevel.MEDIUM,
            )
            if not self._confirm_dry_run(commit_plan):
                logger.info("Git commit tool_call rejected by user.")
                history_manager.log_execution(
                    self.last_input_text,
                    self.last_input_source,
                    "git_commit",
                    RiskLevel.MEDIUM.value,
                    "denied",
                    confidence=self.last_confidence,
                    error_msg="User Refused",
                    action_json=json.dumps(commit_plan.to_dict(), ensure_ascii=False),
                )
                state_manager.set_state(JarvisState.IDLE)
                return False
            state_manager.set_state(
                JarvisState.EXECUTING, context={"intent": "git_commit"}
            )
            exec_params["authorized"] = True

        explanation = action_json.get("explanation", "Consultando ferramenta...")
        notif_cfg = (
            self.config.get("notifications", {})
            if isinstance(self.config, dict)
            else {}
        )
        if (
            notifier
            and isinstance(notif_cfg, dict)
            and notif_cfg.get("voice_progress_toasts", False)
        ):
            notifier.notify("Jarvis", explanation)

        if hasattr(self.tts_engine, "warmup_async"):
            self.tts_engine.warmup_async()

        tool_result = tool_registry.execute_tool(tool_name, **exec_params)

        stream_callback = None
        if hasattr(self.tts_engine, "speak_stream_chunk"):
            stream_callback = self.tts_engine.speak_stream_chunk
        elif hasattr(self.tts_engine, "speak"):
            stream_callback = self.tts_engine.speak

        synthesized = llm_agent.synthesize_tool_response(
            original_query=original_query,
            tool_name=tool_name,
            tool_result=tool_result,
            on_sentence=stream_callback,
        )

        if synthesized.get("type") == "action":
            plan = ExecutionPlan.from_dict(synthesized)
            return bool(self.handle_plan(plan))

        already_streamed = bool(synthesized.pop("_streamed", False))

        tool_replay_payload = {
            "schema_version": "1.0",
            "type": "tool_call",
            "intent": f"tool_{tool_name}" if tool_name else "tool_call",
            "explanation": explanation,
            "original_query": original_query,
            "tool_name": tool_name,
            "parameters": replay_params,
            "message": synthesized.get("message", ""),
        }
        self._active_tool_replay = tool_replay_payload
        self._skip_tts_for_current_dynamic = already_streamed
        try:
            self.handle_dynamic(synthesized)
        finally:
            self._skip_tts_for_current_dynamic = False
            self._active_tool_replay = None
        return True

    @staticmethod
    def _build_media_execution_plan(
        resolved_plan: Any,
        *,
        intent_name: str,
        explanation: str,
    ) -> ExecutionPlan:
        """Wraps a ResolvedMediaPlan into an ExecutionPlan with Spotify autoplay steps."""
        from core.media.models import AutoplayStrategy  # noqa: PLC0415

        plan = ExecutionPlan(
            intent=intent_name,
            explanation=explanation,
            steps=list(resolved_plan.steps),
            global_risk=RiskLevel.SAFE,
        )
        uri = (
            resolved_plan.steps[0].payload.get("target")
            if resolved_plan.steps
            else None
        )
        if resolved_plan.strategy == AutoplayStrategy.TAB_ENTER:
            plan.steps.append(
                ExecutionStep(
                    type=StepType.SPOTIFY_CLICK_PLAY,
                    payload={"click_type": "search", "uri": uri},
                    description="Spotify Click & Play Autoplay (Search)",
                )
            )
        elif resolved_plan.strategy == AutoplayStrategy.MEDIA_KEY:
            plan.steps.append(
                ExecutionStep(
                    type=StepType.SPOTIFY_CLICK_PLAY,
                    payload={"click_type": "playlist", "uri": uri},
                    description="Spotify Click & Play Autoplay (Playlist)",
                )
            )
        return plan

    @_serialized_execution
    def try_handle_local_playlist(self, text: str) -> bool | None:
        """Resolves and executes curated Spotify playlists locally before LLM invocation.

        Returns:
            None when Stage 2 does not match (caller should proceed to Stage 3 LLM).
            True/False execution result when Stage 2 matched (caller must not fall through to LLM).
        """
        from core.media.models import ResolvedMediaPlan  # noqa: PLC0415
        from core.media.providers.spotify import SpotifyProvider  # noqa: PLC0415
        from core.media.resolver import MediaResolver  # noqa: PLC0415

        if not SpotifyProvider.passes_local_music_gate(text):
            return None

        resolver_obj = MediaResolver()
        resolved_plan = resolver_obj.try_resolve_local_playlist(text)
        if not isinstance(resolved_plan, ResolvedMediaPlan):
            return None

        uri = (
            resolved_plan.steps[0].payload.get("target")
            if resolved_plan.steps
            else None
        )
        logger.info(
            "Local curated playlist matched before LLM: text='%s' playlist_key=%s score=%.2f uri=%s",
            text,
            resolved_plan.playlist_key,
            resolved_plan.confidence,
            uri,
        )
        self.last_input_source = "local_media"
        self.last_confidence = resolved_plan.confidence
        plan = ActionDispatcher._build_media_execution_plan(
            resolved_plan,
            intent_name="PLAY_QUERY",
            explanation=f"Tocando playlist {resolved_plan.playlist_key or 'Spotify'}",
        )
        return self.handle_plan(plan)

    @_serialized_execution
    def handle_media(
        self, action_json: dict[str, Any], raw_text: str | None = None
    ) -> bool:
        """Resolves and dispatches media automation plans (Spotify and OS Media)."""
        from core.media.models import (  # noqa: PLC0415
            AutoplayStrategy,
            MediaAction,
            MediaIntent,
            QueryType,
        )
        from core.media.resolver import MediaResolver  # noqa: PLC0415

        raw_action = str(action_json.get("action", "")).strip().lower()
        if raw_action == "prev":
            raw_action = "previous"
        try:
            m_action = MediaAction(raw_action)
        except ValueError:
            m_action = MediaAction.PLAY_QUERY

        q_type_str = action_json.get("query_type")
        q_type = None
        if q_type_str:
            try:
                q_type = QueryType(str(q_type_str).strip().lower())
            except ValueError:
                q_type = QueryType.MIXED

        effective_raw_text = (
            raw_text
            if raw_text is not None
            else (
                self.last_input_text
                if isinstance(getattr(self, "last_input_text", None), str)
                and self.last_input_text != "N/A"
                else None
            )
        )
        m_intent = MediaIntent(
            action=m_action,
            query=action_json.get("query"),
            query_type=q_type,
            raw_text=effective_raw_text,
        )

        resolver_obj = MediaResolver()
        resolved_plan = resolver_obj.resolve_intent(m_intent)
        if not resolved_plan:
            logger.warning("Failed to resolve media plan.")
            self.tts_engine.speak("Desculpe, não consegui preparar a mídia.")
            return False

        plan = ActionDispatcher._build_media_execution_plan(
            resolved_plan,
            intent_name=action_json.get("action", "media"),
            explanation=action_json.get("description", "Ação de mídia"),
        )

        # Clear any stale SpotifyAutomator failure reason before executing the plan
        step_exec = getattr(self, "step_executor", None)
        automator = getattr(step_exec, "_spotify_automator", None)
        if automator is not None:
            automator.last_failure_reason = None

        plan_ok = self.handle_plan(plan)
        if not plan_ok and resolved_plan.strategy == AutoplayStrategy.TAB_ENTER:
            automator = getattr(step_exec, "_spotify_automator", None)
            failure_reason = (
                getattr(automator, "last_failure_reason", None)
                if automator is not None
                else None
            )
            if automator is not None and failure_reason == "playback_failed":
                logger.warning(
                    "Spotify search playback failed; falling back to fallback_playlist (Liked Songs)."
                )
                automator.last_failure_reason = None
                fallback_resolved = resolver_obj.resolve_fallback()
                fallback_plan = ActionDispatcher._build_media_execution_plan(
                    fallback_resolved,
                    intent_name="fallback_playlist",
                    explanation="Fallback para Músicas Curtidas no Spotify",
                )
                return self.handle_plan(fallback_plan)

        return plan_ok

    def handle_local_media_command(self, intent_name: str) -> bool:
        """Executes instantaneous OS-level media control commands without LLM."""
        from core.media.models import MediaAction  # noqa: PLC0415
        from core.media.providers.os_controller import (  # noqa: PLC0415
            OSMediaController,
        )

        action_map = {
            "media_pause": (MediaAction.PAUSE, "Mídia pausada."),
            "media_play": (MediaAction.PLAY, "Reproduzindo."),
            "media_next": (MediaAction.NEXT, "Próxima faixa."),
            "media_prev": (MediaAction.PREV, "Faixa anterior."),
        }
        entry = action_map.get(intent_name)
        if entry:
            action, msg = entry
            success = OSMediaController.send_command(action)
            self.tts_engine.speak(msg)
            if success:
                local_media_payload = {
                    "schema_version": "1.0",
                    "type": "local_media",
                    "intent": intent_name,
                    "explanation": msg,
                }
                history_manager.log_execution(
                    self.last_input_text or intent_name,
                    self.last_input_source or "system",
                    intent_name,
                    "safe",
                    "success",
                    confidence=self.last_confidence
                    if self.last_confidence is not None
                    else 1.0,
                    action_json=json.dumps(local_media_payload, ensure_ascii=False),
                )
            return success
        return False

    @_serialized_execution
    def dispatch(self, text: str) -> bool:
        """Processes a natural language text instruction through local resolver -> LLM pipeline."""
        if hasattr(self.tts_engine, "clear_queue"):
            self.tts_engine.clear_queue()
        logger.info(f"Dispatching text instruction: '{text}'")
        self.last_input_text = text
        self.last_input_source = "command_palette"

        try:
            resolver = CommandResolver()
            result = resolver.resolve(text)

            if result:
                self.last_input_source = result.source
                self.last_confidence = result.confidence

                if result.is_system:
                    if result.intent_name.startswith("media_"):
                        return self.handle_local_media_command(result.intent_name)
                    elif result.intent_name == "replay":
                        return self.replay_last_command()
                    elif result.intent_name == "create_macro":
                        return self.initiate_macro_creation()
                    elif result.intent_name in ("sleep", "mute"):
                        plan = ExecutionPlan(
                            intent=result.intent_name,
                            explanation=f"Comando de sistema '{result.intent_name}'.",
                        )
                        return bool(self.handle_plan(plan))

                intents = plugin_manager.get_intents()
                action_config = {
                    "action": "plugin",
                    "intent": result.intent_name,
                    "risk_level": next(
                        (
                            i["risk_level"]
                            for i in intents
                            if i["intent"] == result.intent_name
                        ),
                        "safe",
                    ),
                }
                self.handle_dynamic(action_config)
                return True

            # Stage 2: Local Curated Spotify Playlist Match (before LLM)
            local_playlist_result = self.try_handle_local_playlist(text)
            if local_playlist_result is not None:
                return local_playlist_result

            # Stage 3: LLM Fallback
            if hasattr(self.tts_engine, "warmup_async"):
                self.tts_engine.warmup_async()
            state_manager.set_state(JarvisState.THINKING)
            llm_res = llm_agent.process_instruction(text)
            if llm_res:
                res_type = llm_res.get("type")
                if res_type == "tool_call":
                    return self.handle_tool_call(text, llm_res)
                elif res_type == "media":
                    return self.handle_media(llm_res, raw_text=text)
                elif res_type == "action":
                    if llm_res.get("intent") == "replay":
                        return self.replay_last_command()
                    if llm_res.get("intent") == "create_macro":
                        return self.initiate_macro_creation()
                    plan = ExecutionPlan.from_dict(llm_res)
                    return self.handle_plan(plan)
                elif res_type == "chat":
                    self.handle_dynamic(llm_res)
                    return True
        except BusinessError as be:
            logger.warning(f"Business error while dispatching '{text}': {be}")
            return False
        except Exception as e:
            logger.error(f"Error executing text instruction via LLM: {e}")
            self.tts_engine.speak(
                "Desculpe, ocorreu um erro ao processar sua instrução."
            )
            state_manager.set_state(JarvisState.ERROR, context={"error": str(e)})
            return False
        finally:
            if state_manager.get_state() in (
                JarvisState.THINKING,
                JarvisState.EXECUTING,
                JarvisState.CONFIRMING_DRY_RUN,
                JarvisState.ERROR,
            ):
                state_manager.set_state(JarvisState.IDLE)
        return False
