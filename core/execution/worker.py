import queue
import threading
import time
from typing import Any

import numpy as np
import pythoncom

from core.ai.command_resolver import CommandResolver
from core.ai.llm_agent import llm_agent
from core.audio.stt_engine import stt_engine
from core.execution.execution_plan import ExecutionPlan
from core.execution.job_queue import Job, JobStatus, JobType, job_manager
from core.infra.config import config as global_config
from core.infra.logger_config import logger
from core.llm import LLMAuthenticationError, LLMRateLimitError
from core.plugins.plugin_manager import plugin_manager
from core.runtime.state import JarvisState, state_manager
from core.shared.errors import BusinessError, TechnicalError
from core.ui.notifications import get_api_settings_callback

# Singleton for the worker session
resolver = CommandResolver()


def _call_dispatcher(
    dispatcher: Any, method_name: str, *args: Any, **kwargs: Any
) -> bool:
    """Invokes method on dispatcher instance, falling back to ActionDispatcher class implementation for bare test mocks."""
    from core.execution.dispatcher import ActionDispatcher  # noqa: PLC0415

    if isinstance(dispatcher, ActionDispatcher):
        method = getattr(dispatcher, method_name)
        return bool(method(*args, **kwargs))

    cls_method = getattr(ActionDispatcher, method_name)
    return bool(cls_method(dispatcher, *args, **kwargs))


def _call_dispatcher_optional(
    dispatcher: Any, method_name: str, *args: Any, **kwargs: Any
) -> bool | None:
    """Invokes a dispatcher method returning bool | None without coercing None to False."""
    from core.execution.dispatcher import ActionDispatcher  # noqa: PLC0415

    if isinstance(dispatcher, ActionDispatcher):
        method = getattr(dispatcher, method_name)
        res = method(*args, **kwargs)
    else:
        cls_method = getattr(ActionDispatcher, method_name)
        res = cls_method(dispatcher, *args, **kwargs)
    return None if res is None else bool(res)


def _should_notify_voice_progress(dispatcher: Any) -> bool:
    """Returns True only when intermediate voice progress toasts are enabled."""
    cfg = getattr(dispatcher, "config", None)
    if not isinstance(cfg, dict):
        cfg = global_config
    notif_cfg = cfg.get("notifications", {})
    return bool(
        isinstance(notif_cfg, dict) and notif_cfg.get("voice_progress_toasts", False)
    )


def _handle_llm(job: Job, dispatcher: Any, notifier: Any) -> bool:
    """Handles LLM-based dynamic commands with one-shot STT and CommandResolver."""
    notify_progress = _should_notify_voice_progress(dispatcher)

    # 1. Performance: One-shot STT (use cached text if retrying)
    if not job.payload_text:
        audio_bytes = job.payload
        if notify_progress:
            notifier.notify("Jarvis", "Processando áudio...")

        pcm = np.frombuffer(audio_bytes, dtype=np.int16)
        if len(pcm) == 0 or np.max(np.abs(pcm)) < 50:
            logger.warning("Áudio silencioso detectado.")
            disp_cfg = getattr(dispatcher, "config", None)
            raw_no_speech = (
                disp_cfg.get("voice_activation", {}).get("no_speech_phrase")
                if isinstance(disp_cfg, dict)
                else None
            )
            no_speech_phrase = (
                raw_no_speech.strip()
                if isinstance(raw_no_speech, str) and raw_no_speech.strip()
                else "Desculpe, não ouvi nada."
            )
            dispatcher.tts_engine.speak(no_speech_phrase)
            return True  # Final state for silence

        try:
            # Transcribe raw audio to payload_text with dynamic ecosystem context prompt
            initial_prompt = stt_engine.build_contextual_prompt()
            job.payload_text = stt_engine.transcribe(
                audio_bytes, initial_prompt=initial_prompt
            )
        except TechnicalError:
            raise  # Let worker handle retry for STT failure

        if not job.payload_text:
            disp_cfg = getattr(dispatcher, "config", None)
            raw_not_understood = (
                disp_cfg.get("voice_activation", {}).get("not_understood_phrase")
                if isinstance(disp_cfg, dict)
                else None
            )
            not_understood_phrase = (
                raw_not_understood.strip()
                if isinstance(raw_not_understood, str) and raw_not_understood.strip()
                else "Desculpe, não entendi."
            )
            dispatcher.tts_engine.speak(not_understood_phrase)
            return True

        if notify_progress:
            notifier.notify("Jarvis", f"Entendi: '{job.payload_text}'.")

    dispatcher.last_input_text = job.payload_text
    dispatcher.last_input_source = "voice_llm"

    # 2. Command Resolution (Separated Logic)
    result = resolver.resolve(job.payload_text)

    if result:
        dispatcher.last_input_source = result.source
        dispatcher.last_confidence = result.confidence

        if result.is_system:
            if result.intent_name.startswith("media_"):
                return _call_dispatcher(
                    dispatcher, "handle_local_media_command", result.intent_name
                )

            if result.intent_name in ("sleep", "mute"):
                plan = ExecutionPlan(
                    intent=result.intent_name,
                    explanation=f"Comando de sistema '{result.intent_name}'.",
                )
                return bool(dispatcher.handle_plan(plan))

            job_type = (
                JobType.REPLAY
                if result.intent_name == "replay"
                else JobType.CREATE_MACRO
            )
            new_job = Job(type=job_type, payload=job.payload)
            handler = HANDLERS[job_type]
            try:
                # System commands might raise BusinessError (e.g. Empty history)
                return handler(new_job, dispatcher, notifier)
            except BusinessError:
                raise  # Propagate to prevent retry of LLM_DYNAMIC

        # Plugin action
        intents = plugin_manager.get_intents()
        action_config = {
            "action": "plugin",
            "intent": result.intent_name,
            "risk_level": next(
                (i["risk_level"] for i in intents if i["intent"] == result.intent_name),
                "safe",
            ),
        }
        dispatcher.handle_dynamic(action_config)
        return True

    # 2b. Local Curated Spotify Playlist Match (before LLM)
    local_playlist_result = _call_dispatcher_optional(
        dispatcher, "try_handle_local_playlist", job.payload_text
    )
    if local_playlist_result is not None:
        return local_playlist_result

    # 3. LLM Fallback (Technical Error aware)
    tts_engine = getattr(dispatcher, "tts_engine", None)
    if tts_engine is not None and hasattr(tts_engine, "warmup_async"):
        tts_engine.warmup_async()

    if notify_progress:
        notifier.notify("Jarvis", "Pensando...")
    dispatcher.last_confidence = 1.0
    context_commands = resolver.get_available_intent_names()

    action_json = llm_agent.process_instruction(
        job.payload_text, context_commands=context_commands
    )
    if not action_json:
        # LLMAgent now raises TechnicalError on API failure
        raise TechnicalError("LLM processing failed")

    if action_json.get("type") == "chat":
        dispatcher.handle_dynamic(action_json)
    elif action_json.get("type") == "tool_call":
        return _call_dispatcher(
            dispatcher,
            "handle_tool_call",
            original_query=job.payload_text,
            action_json=action_json,
            notifier=notifier,
        )
    elif action_json.get("type") == "media":
        return _call_dispatcher(
            dispatcher, "handle_media", action_json, raw_text=job.payload_text
        )
    elif action_json.get("intent") in ["replay", "create_macro"]:
        matched_intent = action_json.get("intent")
        job_type = (
            JobType.REPLAY if matched_intent == "replay" else JobType.CREATE_MACRO
        )
        new_job = Job(type=job_type, payload=job.payload)
        handler = HANDLERS[job_type]
        try:
            # System commands might raise BusinessError (e.g. Empty history)
            return handler(new_job, dispatcher, notifier)
        except BusinessError:
            raise  # Propagate to prevent retry of LLM_DYNAMIC
    else:
        plan = ExecutionPlan.from_dict(action_json)
        return bool(dispatcher.handle_plan(plan))

    return True


def _handle_wakeword(job: Job, dispatcher: Any, notifier: Any) -> bool:
    """Handles wakeword detection events."""
    if isinstance(job.payload, (list, tuple)) and len(job.payload) == 2:
        wakeword_name, score = job.payload
    else:
        wakeword_name = "unknown"
        score = job.payload if isinstance(job.payload, (int, float)) else 0.0

    logger.info(f"Worker starting execution for '{wakeword_name}' (Score: {score:.2f})")
    if _should_notify_voice_progress(dispatcher):
        notifier.notify("Jarvis", "Ativação por voz detectada.")
    dispatcher.handle(wakeword_name, confidence=score)
    return True


def _handle_replay(job: Job, dispatcher: Any, notifier: Any) -> bool:
    """Handles replay of the last successful command."""
    return bool(dispatcher.replay_last_command())


def _handle_create_macro(job: Job, dispatcher: Any, notifier: Any) -> bool:
    """Initiates intelligent macro creation from history."""
    n = job.payload.get("n", 3) if isinstance(job.payload, dict) else 3
    return bool(dispatcher.initiate_macro_creation(n=n))


HANDLERS = {
    JobType.LLM_DYNAMIC: _handle_llm,
    JobType.WAKEWORD: _handle_wakeword,
    JobType.REPLAY: _handle_replay,
    JobType.CREATE_MACRO: _handle_create_macro,
}


def _find_exception_in_chain(
    exc: BaseException, target_types: tuple[type[BaseException], ...]
) -> BaseException | None:
    """Walks __cause__ and __context__ links to find the first matching exception type."""
    visited: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, target_types):
            return current
        current = (
            current.__cause__ if current.__cause__ is not None else current.__context__
        )
    return None


def _has_status_code_in_chain(exc: BaseException, target_code: int) -> bool:
    visited: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if getattr(current, "status_code", None) == target_code:
            return True
        current = (
            current.__cause__ if current.__cause__ is not None else current.__context__
        )
    return False


def command_worker(
    task_queue: queue.Queue[Any],
    dispatcher: Any,
    notifier: Any,
    stop_event: threading.Event,
    worker_busy: threading.Event,
) -> None:
    """Worker thread that executes commands with separated Business/Technical errors."""
    pythoncom.CoInitialize()
    logger.info("Command worker thread initialized.")

    while not stop_event.is_set():
        try:
            job = task_queue.get(timeout=1.0)
            if not isinstance(job, Job):
                task_queue.task_done()
                continue
        except queue.Empty:
            continue

        success = False
        try:
            worker_busy.set()
            state_manager.set_state(JarvisState.THINKING)
            job.status = JobStatus.RUNNING

            handler = HANDLERS.get(job.type)
            if not handler:
                job.status = JobStatus.FAILED
                continue

            # Senior Retry Loop: Separates errors
            while job.retries < job.max_retries and not success:
                try:
                    success = handler(job, dispatcher, notifier)
                    if success:
                        job.status = JobStatus.COMPLETED
                        job.finished_at = time.time()
                    else:
                        # Logic returned False without raising (Legacy behavior)
                        job.status = JobStatus.FAILED
                        break

                except BusinessError as be:
                    logger.warning(f"Business logic error in job {job.id}: {be}")
                    job.status = JobStatus.FAILED
                    job.error = str(be)
                    job.finished_at = time.time()
                    break  # STOP immediately, do not retry business errors

                except TechnicalError as te:
                    matched_err = _find_exception_in_chain(
                        te, (LLMAuthenticationError, LLMRateLimitError)
                    )
                    is_auth_error = isinstance(matched_err, LLMAuthenticationError)
                    is_rate_limit = isinstance(matched_err, LLMRateLimitError)

                    is_quota_exhausted = False

                    # 429 is a rate limit status code by default, but could represent quota exhaustion
                    if is_rate_limit or _has_status_code_in_chain(te, 429):
                        err_msg = str(matched_err or te.__cause__ or te).lower()
                        if any(
                            k in err_msg
                            for k in [
                                "quota",
                                "credit",
                                "balance",
                                "exhausted",
                                "billing",
                                "insufficient",
                            ]
                        ):
                            is_quota_exhausted = True

                    # Check for permanent API errors to speak and stop immediately
                    if is_auth_error or is_quota_exhausted:
                        job.status = JobStatus.FAILED
                        job.finished_at = time.time()
                        job.error = str(te)

                        if is_auth_error:
                            dispatcher.tts_engine.speak(
                                "Chave de API inválida ou não configurada."
                            )
                            if notifier is not None:
                                api_cb = get_api_settings_callback()
                                try:
                                    notifier.notify(
                                        "Jarvis — Chave de API necessária",
                                        "Chave de API inválida ou não configurada. Clique para abrir as configurações de IA.",
                                        duration=6,
                                        level="warning",
                                        on_click=api_cb,
                                    )
                                except TypeError:
                                    notifier.notify(
                                        "Jarvis — Chave de API necessária",
                                        "Chave de API inválida ou não configurada. Abra Configurações → IA.",
                                    )
                        else:
                            dispatcher.tts_engine.speak(
                                "Desculpe, estou sem cota ou créditos no provedor de IA no momento."
                            )
                        break

                    # Standard retry loop for transient technical errors
                    job.retries += 1
                    logger.error(
                        f"Technical error in job {job.id} (Attempt {job.retries}): {te}"
                    )
                    if job.retries < job.max_retries:
                        job.status = JobStatus.RETRYING
                        backoff = 2**job.retries
                        time.sleep(backoff)
                    else:
                        job.status = JobStatus.FAILED
                        job.finished_at = time.time()
                        job.error = str(te)

                        # Speak fallback on final failure
                        if is_rate_limit:
                            dispatcher.tts_engine.speak(
                                "Desculpe, estou sem cota ou créditos no provedor de IA no momento."
                            )
                        else:
                            dispatcher.tts_engine.speak(
                                "Desculpe, ocorreu um erro de conexão com o provedor de IA."
                            )

                except Exception as e:
                    logger.error(f"Unexpected exception in job {job.id}: {e}")
                    job.status = JobStatus.FAILED
                    job.error = str(e)
                    break

        except Exception as e:
            logger.error(f"Critical worker loop crash: {e}")
        finally:
            job_manager.add_job(job)
            task_queue.task_done()
            worker_busy.clear()
            if state_manager.get_state() in (
                JarvisState.THINKING,
                JarvisState.EXECUTING,
                JarvisState.CONFIRMING_DRY_RUN,
                JarvisState.ERROR,
            ):
                state_manager.set_state(JarvisState.IDLE)

    pythoncom.CoUninitialize()
