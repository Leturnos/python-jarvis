import queue
import threading
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core.execution.execution_plan import (
    ExecutionPlan,
    ExecutionStep,
    StepType,
)
from core.execution.job_queue import Job, JobStatus, JobType, job_manager
from core.execution.worker import (
    _handle_create_macro,
    _handle_llm,
    _handle_replay,
    _handle_wakeword,
    command_worker,
)
from core.llm import LLMAuthenticationError, LLMRateLimitError
from core.media.models import AutoplayStrategy
from core.runtime.state import JarvisState, state_manager
from core.shared.errors import BusinessError, TechnicalError


@pytest.fixture
def clean_job_history() -> Generator[None]:
    job_manager.history.clear()
    yield
    job_manager.history.clear()


@patch("core.execution.worker.pythoncom")
def test_command_worker_lifecycle(
    mock_pythoncom: MagicMock, mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that command_worker initializes pythoncom and stops when stop_event is set."""
    task_queue: queue.Queue[Any] = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    # Start thread
    stop_event.set()  # Stop immediately
    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    mock_pythoncom.CoInitialize.assert_called_once()
    mock_pythoncom.CoUninitialize.assert_called_once()


def test_handle_wakeword_success(
    mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that _handle_wakeword triggers dispatcher and respects verbose toast config."""
    # Payload is tuple (silent by default when voice_progress_toasts=False)
    mock_dispatcher.config = {"notifications": {"voice_progress_toasts": False}}
    job = Job(type=JobType.WAKEWORD, payload=("hey_jarvis", 0.85))
    assert _handle_wakeword(job, mock_dispatcher, mock_notifier) is True

    mock_notifier.notify.assert_not_called()
    mock_dispatcher.handle.assert_called_with("hey_jarvis", confidence=0.85)

    # When verbose progress notifications are enabled, emits polished message without telemetry score
    mock_dispatcher.config = {"notifications": {"voice_progress_toasts": True}}
    job_float = Job(type=JobType.WAKEWORD, payload=0.72)
    assert _handle_wakeword(job_float, mock_dispatcher, mock_notifier) is True
    mock_notifier.notify.assert_called_with("Jarvis", "Ativação por voz detectada.")
    mock_dispatcher.handle.assert_called_with("unknown", confidence=0.72)


def test_handle_replay_success(
    mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies _handle_replay triggers dispatcher's replay command."""
    job = Job(type=JobType.REPLAY, payload=None)
    mock_dispatcher.replay_last_command.return_value = True
    assert _handle_replay(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.replay_last_command.assert_called_once()


def test_handle_create_macro_success(
    mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies _handle_create_macro triggers dispatcher's macro creation."""
    job = Job(type=JobType.CREATE_MACRO, payload={"n": 4})
    mock_dispatcher.initiate_macro_creation.return_value = True
    assert _handle_create_macro(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.initiate_macro_creation.assert_called_with(n=4)

    # Missing payload dictionary, fallback to default 3
    job_no_payload = Job(type=JobType.CREATE_MACRO, payload=None)
    assert _handle_create_macro(job_no_payload, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.initiate_macro_creation.assert_called_with(n=3)


@patch("core.execution.worker.stt_engine")
def test_handle_llm_silent_audio(
    mock_stt: MagicMock, mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that silent PCM audio returns True and speaks apology."""
    # 100 bytes of zeros
    silent_audio = b"\x00" * 100
    job = Job(type=JobType.LLM_DYNAMIC, payload=silent_audio)

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.tts_engine.speak.assert_called_with("Desculpe, não ouvi nada.")


@patch("core.execution.worker.stt_engine")
def test_handle_llm_stt_empty(
    mock_stt: MagicMock, mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that empty STT transcription results in apology and returns True."""
    # Simulating sound (non-silent PCM bytes)
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = ""

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.tts_engine.speak.assert_called_with("Desculpe, não entendi.")


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.plugin_manager")
def test_handle_llm_resolved_plugin_action(
    mock_plugins: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies that a locally resolved command is dispatched directly without calling the LLM."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "abrir notepad"

    # Mock resolved result
    mock_result = MagicMock()
    mock_result.is_system = False
    mock_result.intent_name = "notepad"
    mock_result.source = "local_fuzzy"
    mock_result.confidence = 0.9
    mock_resolver.resolve.return_value = mock_result

    # Mock intents risk level
    mock_plugins.get_intents.return_value = [
        {"intent": "notepad", "risk_level": "safe"}
    ]

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.handle_dynamic.assert_called_with(
        {"action": "plugin", "intent": "notepad", "risk_level": "safe"}
    )


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.HANDLERS")
def test_handle_llm_resolved_system_command(
    mock_handlers: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies that a locally resolved system command (like replay) is delegated to its system handler."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "repetir comando"

    # Mock system command result
    mock_result = MagicMock()
    mock_result.is_system = True
    mock_result.intent_name = "replay"
    mock_result.source = "exact"
    mock_resolver.resolve.return_value = mock_result

    mock_replay_handler = MagicMock(return_value=True)
    mock_handlers.__getitem__.return_value = mock_replay_handler

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_replay_handler.assert_called_once()
    assert mock_replay_handler.call_args[0][0].type == JobType.REPLAY


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_fallback_chat(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies LLM fallback when local match fails, resulting in a chat action."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "quantas horas"
    mock_resolver.resolve.return_value = None

    # LLM returns a chat response
    mock_llm.process_instruction.return_value = {
        "type": "chat",
        "response": "São 15 horas",
    }

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.handle_dynamic.assert_called_with(
        {"type": "chat", "response": "São 15 horas"}
    )


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
@patch("core.media.resolver.MediaResolver")
def test_handle_llm_fallback_media_tab_enter(
    mock_media_resolver_cls: MagicMock,
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies LLM fallback handles media intent with AutoplayStrategy.TAB_ENTER."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "tocar linkin park"
    mock_resolver.resolve.return_value = None

    # LLM returns media json
    mock_llm.process_instruction.return_value = {
        "type": "media",
        "action": "play_query",
        "query": "linkin park",
        "query_type": "entity",
        "description": "Tocar linkin park",
    }

    # Mock MediaResolver resolve_intent
    mock_media_resolver = MagicMock()
    mock_media_resolver_cls.return_value = mock_media_resolver

    mock_resolved_plan = MagicMock()
    mock_resolved_plan.steps = [
        ExecutionStep(
            type=StepType.COMMAND,
            payload={"target": "spotify:artist:abc"},
            description="Play artist",
        )
    ]

    mock_resolved_plan.strategy = AutoplayStrategy.TAB_ENTER
    mock_media_resolver.resolve_intent.return_value = mock_resolved_plan

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True

    # The dispatcher should have received an ExecutionPlan containing the initial step + the SPOTIFY_CLICK_PLAY step
    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert isinstance(plan, ExecutionPlan)
    assert len(plan.steps) == 2
    assert plan.steps[1].type == StepType.SPOTIFY_CLICK_PLAY
    assert plan.steps[1].payload["click_type"] == "search"


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
@patch("core.media.resolver.MediaResolver")
def test_handle_llm_fallback_media_media_key(
    mock_media_resolver_cls: MagicMock,
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies LLM fallback handles media intent with AutoplayStrategy.MEDIA_KEY."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "tocar linkin park"
    mock_resolver.resolve.return_value = None

    mock_llm.process_instruction.return_value = {
        "type": "media",
        "action": "play_query",
        "query": "linkin park",
        "query_type": "entity",
        "description": "Tocar linkin park",
    }

    mock_media_resolver = MagicMock()
    mock_media_resolver_cls.return_value = mock_media_resolver

    mock_resolved_plan = MagicMock()
    mock_resolved_plan.steps = [
        ExecutionStep(
            type=StepType.COMMAND,
            payload={"target": "spotify:artist:abc"},
            description="Play artist",
        )
    ]

    mock_resolved_plan.strategy = AutoplayStrategy.MEDIA_KEY
    mock_media_resolver.resolve_intent.return_value = mock_resolved_plan

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True

    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert len(plan.steps) == 2
    assert plan.steps[1].type == StepType.SPOTIFY_CLICK_PLAY
    assert plan.steps[1].payload["click_type"] == "playlist"


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
@patch("core.media.resolver.MediaResolver")
def test_handle_llm_fallback_media_resolver_fails(
    mock_media_resolver_cls: MagicMock,
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies media intent fails gracefully and return True if resolver fails."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "tocar linkin park"
    mock_resolver.resolve.return_value = None

    mock_llm.process_instruction.return_value = {
        "type": "media",
        "action": "play_query",
    }

    mock_media_resolver = MagicMock()
    mock_media_resolver_cls.return_value = mock_media_resolver
    mock_media_resolver.resolve_intent.return_value = None

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is False
    mock_dispatcher.tts_engine.speak.assert_called_with(
        "Desculpe, não consegui preparar a mídia."
    )


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
@patch("core.execution.worker.HANDLERS")
def test_handle_llm_fallback_system_command(
    mock_handlers: MagicMock,
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies that system commands matched by the LLM (like replay) are correctly routed."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "repetir ultimo"
    mock_resolver.resolve.return_value = None

    # LLM identifies it is a system command
    mock_llm.process_instruction.return_value = {"intent": "replay"}

    mock_replay_handler = MagicMock(return_value=True)
    mock_handlers.__getitem__.return_value = mock_replay_handler

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_replay_handler.assert_called_once()


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_fallback_plan(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies standard execution plans generated by the LLM are handled properly."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "abrir notepad e escrever ola"
    mock_resolver.resolve.return_value = None

    # LLM returns structured plan
    mock_llm.process_instruction.return_value = {
        "intent": "notepad_custom",
        "description": "Custom notepad operation",
        "global_risk": "safe",
        "steps": [
            {
                "type": "run_command",
                "payload": {"command": "notepad.exe"},
                "description": "abrir notepad",
            },
            {
                "type": "keyboard_type",
                "payload": {"text": "ola"},
                "description": "digitar ola",
            },
        ],
    }

    assert _handle_llm(job, mock_dispatcher, mock_notifier) is True
    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert plan.intent == "notepad_custom"
    assert len(plan.steps) == 2


@patch("core.execution.worker.stt_engine")
@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_technical_error_on_api_fail(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_stt: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies that an API failure in LLM agent raises a TechnicalError in the worker."""
    loud_audio = np.array([1000] * 100, dtype=np.int16).tobytes()
    job = Job(type=JobType.LLM_DYNAMIC, payload=loud_audio)
    mock_stt.transcribe.return_value = "abrir notepad"
    mock_resolver.resolve.return_value = None

    # LLM fails to process (returns None)
    mock_llm.process_instruction.return_value = None

    with pytest.raises(TechnicalError, match="LLM processing failed"):
        _handle_llm(job, mock_dispatcher, mock_notifier)


@patch("core.execution.worker.pythoncom")
@patch("core.execution.worker.HANDLERS")
@patch("core.execution.worker.time.sleep")  # mock backoff sleep
def test_worker_thread_retry_on_technical_error(
    mock_sleep: MagicMock,
    mock_handlers: MagicMock,
    mock_pythoncom: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
    clean_job_history: Any,
) -> None:
    """Verifies that command_worker retries jobs that raise TechnicalError, applying exponential backoff."""
    task_queue: queue.Queue[Any] = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    job = Job(type=JobType.LLM_DYNAMIC, payload=b"audio_payload")
    task_queue.put(job)

    # Mock handler raises TechnicalError first time, succeeds the second time
    calls = 0

    def side_effect(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TechnicalError("Network issue")
        return True

    mock_handlers.get.return_value = side_effect

    # Run loop once and stop
    def stop_worker(*args, **kwargs):
        stop_event.set()

    state_manager.add_callback(
        lambda o, n, c: stop_worker() if n == JarvisState.IDLE else None
    )

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert job.status == JobStatus.COMPLETED
    assert job.retries == 1
    mock_sleep.assert_called_once_with(2)  # backoff = 2**1


@patch("core.execution.worker.pythoncom")
@patch("core.execution.worker.HANDLERS")
def test_worker_thread_fails_on_business_error(
    mock_handlers: MagicMock,
    mock_pythoncom: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
    clean_job_history: Any,
) -> None:
    """Verifies that command_worker immediately fails job and does not retry on BusinessError."""
    task_queue: queue.Queue[Any] = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    job = Job(type=JobType.LLM_DYNAMIC, payload=b"audio_payload")
    task_queue.put(job)

    # Mock handler raises BusinessError
    mock_handlers.get.return_value = MagicMock(
        side_effect=BusinessError("Empty history")
    )

    # Run loop once and stop
    def stop_worker(*args, **kwargs):
        stop_event.set()

    state_manager.add_callback(
        lambda o, n, c: stop_worker() if n == JarvisState.IDLE else None
    )

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert job.status == JobStatus.FAILED
    assert job.retries == 0
    assert job.error == "Empty history"


@patch("core.execution.worker.pythoncom")
@patch("core.execution.worker.HANDLERS")
def test_worker_thread_fails_on_unexpected_exception(
    mock_handlers: MagicMock,
    mock_pythoncom: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
    clean_job_history: Any,
) -> None:
    """Verifies that command_worker fails job and does not retry on generic unexpected exception."""
    task_queue: queue.Queue[Any] = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    job = Job(type=JobType.LLM_DYNAMIC, payload=b"audio_payload")
    task_queue.put(job)

    mock_handlers.get.return_value = MagicMock(
        side_effect=ValueError("Unexpected crash")
    )

    def stop_worker(*args, **kwargs):
        stop_event.set()

    state_manager.add_callback(
        lambda o, n, c: stop_worker() if n == JarvisState.IDLE else None
    )

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert job.status == JobStatus.FAILED
    assert job.retries == 0
    assert job.error == "Unexpected crash"


@patch("core.execution.worker.pythoncom")
def test_worker_thread_ignores_non_jobs(
    mock_pythoncom: MagicMock, mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that non-Job instances in queue are popped and ignored."""
    task_queue = MagicMock()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    def side_effect(timeout=None):
        if not stop_event.is_set():
            stop_event.set()
            return "not a job"
        raise queue.Empty()

    task_queue.get.side_effect = side_effect

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    task_queue.task_done.assert_called_once()


@patch("core.execution.worker.pythoncom")
@patch("core.execution.worker.HANDLERS")
def test_worker_thread_speaks_on_llm_auth_and_quota_errors(
    mock_handlers: MagicMock,
    mock_pythoncom: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
    clean_job_history: Any,
) -> None:
    """Verifies that command_worker speaks specific messages for auth and quota exhaustion and skips retries."""
    # 1. Test Auth Error
    task_queue = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    job_auth = Job(type=JobType.LLM_DYNAMIC, payload=b"audio")
    task_queue.put(job_auth)

    auth_err = LLMAuthenticationError("Invalid API key")
    te_auth = TechnicalError("LLM failed")
    te_auth.__cause__ = auth_err

    mock_handlers.get.return_value = MagicMock(side_effect=te_auth)

    def stop_worker(*args, **kwargs):
        stop_event.set()

    state_manager.add_callback(
        lambda o, n, c: stop_worker() if n == JarvisState.IDLE else None
    )

    from core.ui.notifications import register_api_settings_callback

    api_cb = MagicMock()
    register_api_settings_callback(api_cb)
    try:
        command_worker(
            task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy
        )
    finally:
        register_api_settings_callback(None)

    assert job_auth.status == JobStatus.FAILED
    assert job_auth.retries == 0
    mock_dispatcher.tts_engine.speak.assert_called_with(
        "Chave de API inválida ou não configurada."
    )
    mock_notifier.notify.assert_called_with(
        "Jarvis — Chave de API necessária",
        "Chave de API inválida ou não configurada. Clique para abrir as configurações de IA.",
        duration=6,
        level="warning",
        on_click=api_cb,
    )

    # 2. Test Quota Exhausted Error (Rate limit with status_code == 429)
    stop_event.clear()
    job_quota = Job(type=JobType.LLM_DYNAMIC, payload=b"audio")
    task_queue.put(job_quota)

    rate_err = LLMRateLimitError("Resource exhausted")
    rate_err.status_code = 429
    te_rate = TechnicalError("LLM failed")
    te_rate.__cause__ = rate_err

    mock_handlers.get.return_value = MagicMock(side_effect=te_rate)

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert job_quota.status == JobStatus.FAILED
    assert job_quota.retries == 0
    mock_dispatcher.tts_engine.speak.assert_called_with(
        "Desculpe, estou sem cota ou créditos no provedor de IA no momento."
    )


@patch("core.execution.worker.pythoncom")
@patch("core.execution.worker.HANDLERS")
def test_command_worker_preserves_sleeping_and_muted_states(
    mock_handlers: MagicMock,
    mock_pythoncom: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
    clean_job_history: Any,
) -> None:
    """Verifies that command_worker preserves SLEEPING and MUTED states when set by handlers."""
    task_queue: queue.Queue[Any] = queue.Queue()
    stop_event = threading.Event()
    worker_busy = threading.Event()

    # 1. SLEEPING state test
    job_sleep = Job(type=JobType.LLM_DYNAMIC, payload=b"audio")
    task_queue.put(job_sleep)

    def sleep_side_effect(*args, **kwargs):
        state_manager.set_state(JarvisState.SLEEPING)
        stop_event.set()
        return True

    mock_handlers.get.return_value = sleep_side_effect

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert state_manager.get_state() == JarvisState.SLEEPING
    assert job_sleep.status == JobStatus.COMPLETED

    # 2. MUTED state test
    stop_event.clear()
    state_manager.set_state(JarvisState.IDLE)
    job_mute = Job(type=JobType.LLM_DYNAMIC, payload=b"audio")
    task_queue.put(job_mute)

    def mute_side_effect(*args, **kwargs):
        state_manager.set_state(JarvisState.MUTED)
        stop_event.set()
        return True

    mock_handlers.get.return_value = mute_side_effect

    command_worker(task_queue, mock_dispatcher, mock_notifier, stop_event, worker_busy)

    assert state_manager.get_state() == JarvisState.MUTED
    assert job_mute.status == JobStatus.COMPLETED


def test_handle_llm_local_sleep_command(
    mock_dispatcher: MagicMock, mock_notifier: MagicMock
) -> None:
    """Verifies that _handle_llm resolves 'ir dormir' locally and calls dispatcher.handle_plan."""
    job = Job(type=JobType.LLM_DYNAMIC, payload=b"audio", payload_text="ir dormir")
    mock_dispatcher.handle_plan.return_value = True

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is True
    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert plan.intent == "sleep"


@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_resets_source_and_propagates_handle_plan_false(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    mock_dispatcher.last_input_source = "stale_plugin"
    mock_resolver.resolve.return_value = None
    mock_llm.process_instruction.return_value = {
        "schema_version": "1.0",
        "type": "action",
        "intent": "abrir_calc",
        "explanation": "Abrir",
        "global_risk": "safe",
        "steps": [{"type": "open_app", "target": "calc.exe"}],
    }
    mock_dispatcher.handle_plan.return_value = False
    job = Job(type=JobType.LLM_DYNAMIC, payload=b"", payload_text="abra calculadora")

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is False
    assert mock_dispatcher.last_input_source == "voice_llm"


def test_worker_walks_nested_cause_chain_for_auth_error() -> None:
    from core.execution.worker import _find_exception_in_chain
    from core.llm import LLMAuthenticationError
    from core.shared.errors import TechnicalError

    root_auth = LLMAuthenticationError("invalid api key")
    mid = RuntimeError("wrapper")
    mid.__cause__ = root_auth
    outer = TechnicalError("llm failed")
    outer.__cause__ = mid

    found = _find_exception_in_chain(outer, (LLMAuthenticationError,))
    assert found is root_auth


@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_resolves_curated_playlist_locally_without_llm(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies curated Spotify playlist requests resolve locally in Stage 2 without calling LLM."""
    mock_resolver.resolve.return_value = None
    mock_dispatcher.handle_plan.return_value = True
    job = Job(
        type=JobType.LLM_DYNAMIC,
        payload=b"",
        payload_text="coloca musica de jogo no spotify",
    )

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is True
    mock_llm.process_instruction.assert_not_called()
    mock_dispatcher.handle_plan.assert_called_once()
    assert mock_dispatcher.last_input_source == "local_media"
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert plan.steps[0].payload["target"].startswith("spotify:playlist:")
    assert plan.steps[-1].payload["click_type"] == "playlist"


@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_does_not_intercept_artist_or_non_music_and_passes_raw_text(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies artist requests bypass Stage 2 local playlist matching and pass raw_text to handle_media."""
    mock_resolver.resolve.return_value = None
    mock_dispatcher.handle_plan.return_value = True
    mock_llm.process_instruction.return_value = {
        "type": "media",
        "action": "PLAY_QUERY",
        "query": "ACDC",
        "query_type": "entity",
        "description": "Tocando ACDC",
    }
    job = Job(
        type=JobType.LLM_DYNAMIC,
        payload=b"",
        payload_text="coloca ACDC",
    )

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is True
    mock_llm.process_instruction.assert_called_once()
    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert plan.steps[0].payload["target"] == "spotify:search:acdc"
    assert plan.steps[-1].payload["click_type"] == "search"


@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_stage2_failure_does_not_fall_through_to_llm(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies a Stage 2 local playlist hit returning False stops without calling LLM."""
    mock_resolver.resolve.return_value = None
    mock_dispatcher.handle_plan.return_value = False
    job = Job(
        type=JobType.LLM_DYNAMIC,
        payload=b"",
        payload_text="coloca musica de jogo no spotify",
    )

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is False
    mock_dispatcher.handle_plan.assert_called_once()
    mock_llm.process_instruction.assert_not_called()


@patch("core.execution.worker.resolver")
@patch("core.execution.worker.llm_agent")
def test_handle_llm_forwards_raw_text_explicitly_for_paraphrased_mood(
    mock_llm: MagicMock,
    mock_resolver: MagicMock,
    mock_dispatcher: MagicMock,
    mock_notifier: MagicMock,
) -> None:
    """Verifies _handle_llm passes raw_text explicitly so concurrent last_input_text mutation cannot break recovery."""
    mock_resolver.resolve.return_value = None
    mock_dispatcher.handle_plan.return_value = True

    def llm_with_concurrent_overwrite(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # Simulate another thread overwriting last_input_text during LLM latency
        mock_dispatcher.last_input_text = "unrelated command"
        return {
            "type": "media",
            "action": "PLAY_QUERY",
            "query": "trilha sonora arcade",
            "query_type": "mood",
            "description": "Tocando trilha arcade",
        }

    mock_llm.process_instruction.side_effect = llm_with_concurrent_overwrite
    job = Job(
        type=JobType.LLM_DYNAMIC,
        payload=b"",
        payload_text="coloca musica de jogo retro no spotify",
    )

    result = _handle_llm(job, mock_dispatcher, mock_notifier)

    assert result is True
    mock_dispatcher.handle_plan.assert_called_once()
    plan = mock_dispatcher.handle_plan.call_args[0][0]
    assert plan.steps[0].payload["target"].startswith("spotify:playlist:")
    assert plan.steps[-1].payload["click_type"] == "playlist"
