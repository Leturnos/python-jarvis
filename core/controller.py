import queue
import threading
import time
from typing import Any

import numpy as np

from core.activation import ActivationActionType, ActivationContext, ActivationManager
from core.audio.audio_cues import CueType
from core.audio.audio_loop import AudioLoopManager
from core.audio.stt_engine import stt_engine
from core.execution.job_queue import Job, JobType
from core.infra.logger_config import logger
from core.runtime.state import JarvisState, state_manager
from core.shared.voice_responses import evaluate_voice_confirmation


class JarvisController:
    """Main orchestration controller for the Jarvis assistant.

    This class manages the real-time audio processing loop, coordinates state
    transitions, handles wake word detection, and manages audio buffers for
    commands and confirmations. It acts as the bridge between the audio hardware
    and the higher-level logic (STT, LLM, Dispatcher).

    Attributes:
        config (dict): Configuration parameters.
        automator (WarpAutomator): Helper for speech and UI automation.
        dispatcher (ActionDispatcher): Hub for routing and executing actions.
        model (openwakeword.Model): The loaded wake word detection model.
        loaded_names (list): List of wake word names the model is listening for.
        ui (JarvisUI): Interface for real-time visual feedback.
        tray (JarvisTray): System tray integration.
        task_queue (queue.Queue): Queue for background command execution.
        stop_event (threading.Event): Signal to stop the controller loop.
        pa: PyAudio instance.
        stream: PyAudio input stream.
    """

    def __init__(
        self,
        config: dict[str, Any],
        tts_engine: Any,
        dispatcher: Any,
        model: Any,
        loaded_names: list[str],
        ui: Any,
        tray: Any,
        task_queue: queue.Queue[Any],
        stop_event: threading.Event,
        pa: Any,
        stream: Any,
        audio_cue_manager: Any = None,
    ) -> None:
        """Initializes the controller with injected dependencies.

        Args:
            config, tts_engine, dispatcher, model, loaded_names, ui, tray,
            task_queue, stop_event, pa, stream, audio_cue_manager: Dependencies required for
            orchestration.
        """
        self.config = config
        self.tts_engine = tts_engine
        self.dispatcher = dispatcher
        self.model = model
        self.loaded_names = loaded_names
        self.ui = ui
        self.tray = tray
        self.task_queue = task_queue
        self.stop_event = stop_event
        self.audio_cue_manager = audio_cue_manager

        if hasattr(self.ui, "set_controller"):
            self.ui.set_controller(self)

        # AudioLoopManager handles PyAudio lifecycle
        self.audio_manager = AudioLoopManager(
            config=config,
            dispatcher=dispatcher,
            ui=ui,
            pa=pa,
            stream=stream,
            stop_event=stop_event,
            notifier=getattr(tray, "notifier", None),
        )

        # Activation Manager
        self.activation_manager = ActivationManager(config)

        # State Variables
        self._model_lock = threading.Lock()
        self.ignore_audio_until = 0.0
        self._was_speaking = False
        self.cooldown = 0
        self.command_frames: list[bytes] = []
        self.confirmation_frames: list[bytes] = []
        self.silence_start: float | None = None
        self.command_start_time: float | None = None
        self.confirmation_silence_start: float | None = None
        self.confirmation_start_time: float | None = None

        # Constants from config or defaults
        raw_voice_act = config.get("voice_activation", {})
        voice_act = raw_voice_act if isinstance(raw_voice_act, dict) else {}
        wake_word_conf = voice_act.get("wake_word", {})
        timeouts_conf = voice_act.get("timeouts", {})
        self.threshold = wake_word_conf.get(
            "threshold", config.get("jarvis", {}).get("threshold", 0.5)
        )
        self.cooldown_seconds = voice_act.get(
            "cooldown_seconds", config.get("jarvis", {}).get("cooldown_seconds", 2.5)
        )
        raw_guard = (
            timeouts_conf.get("post_speech_guard_seconds", 0.18)
            if isinstance(timeouts_conf, dict)
            else 0.18
        )
        self.post_speech_guard_seconds = max(
            0.0, float(0.18 if raw_guard is None else raw_guard)
        )

    @property
    def response_phrase(self) -> str:
        return str(
            self.config.get("voice_activation", {}).get("response_phrase", "Sim?")
        )

    @response_phrase.setter
    def response_phrase(self, val: str) -> None:
        self.config.setdefault("voice_activation", {})["response_phrase"] = val

    def start(self) -> None:
        """Starts the main orchestration loop.

        This method enters an infinite loop (until stop_event is set) that
        reads audio, calculates volume (RMS), updates the UI, and delegates
        processing based on the current system state.
        """
        state_manager.add_callback(self._on_state_change)
        logger.info(f"Jarvis is listening for {self.loaded_names}...")

        try:
            with self.ui.get_live():
                while not self.stop_event.is_set():
                    current_state = state_manager.get_state()
                    now = time.time()

                    # 1. Update Tray Timer and Auto-resume check
                    if self.tray:
                        # is_muted() in Tray class handles auto-resuming to IDLE when timer expires
                        self.tray.is_muted()

                    # 2. Audio Processing via isolated AudioManager
                    pcm, rms = self.audio_manager.read_frame()
                    if pcm is None:
                        if not self.audio_manager.is_available and current_state in (
                            JarvisState.LISTENING,
                            JarvisState.CONFIRMING_DRY_RUN,
                        ):
                            logger.warning(
                                "Microphone became unavailable during active capture; resetting to IDLE."
                            )
                            self._reset_capture_windows()
                            state_manager.set_state(JarvisState.IDLE)
                        continue

                    # Re-read state after blocking audio read to avoid race conditions with UI/Command Palette
                    current_state = state_manager.get_state()
                    now = time.time()

                    with self.ui.batch():
                        self.ui.update(volume=pcm)

                        # Update ignore window if Jarvis is speaking (and flush wakeword window when speech ends)
                        if self.tts_engine.is_speaking:
                            self.ignore_audio_until = (
                                now + self.post_speech_guard_seconds
                            )
                            self.model.reset()
                            self._was_speaking = True
                        elif self._was_speaking:
                            self.model.reset()
                            self.ignore_audio_until = max(
                                self.ignore_audio_until,
                                now + self.post_speech_guard_seconds,
                            )
                            self._was_speaking = False
                            self._reset_capture_windows()

                        # Self-healing and dead-signal check using isolated AudioManager
                        if self.audio_manager.check_dead_silence(
                            rms, self.model, pcm=pcm
                        ):
                            continue

                        # 3. Activation Gate Evaluation
                        # Gather context for decision making
                        context = ActivationContext(
                            wakeword_score=0.0,  # Will be filled in _handle_idle if needed
                            wakeword_detected=None,
                            is_fullscreen=self.activation_manager.is_fullscreen(),
                            is_hotkey_pressed=self.activation_manager.is_hotkey_pressed(),
                            current_state=current_state,
                            timestamp=now,
                            is_screen_locked=self.activation_manager.is_screen_locked(),
                        )

                        # 4. State-based Logic
                        if now < self.ignore_audio_until:
                            self.ui.update(status="Aguardando...")
                            continue

                        if current_state == JarvisState.MUTED:
                            self.ui.update(status="Silenciado")
                            continue

                        if current_state == JarvisState.SLEEPING:
                            self.ui.update(status="Dormindo")

                            # Allow waking up via PTT only if screen is not locked
                            if not context.is_screen_locked:
                                action_obj = self.activation_manager.evaluate(context)
                                if (
                                    action_obj.action_type
                                    == ActivationActionType.TRIGGER_PTT_START
                                ):
                                    logger.info("Waking up from Sleep via PTT!")
                                    self.tray.mute_until = 0  # Clear timer if any
                                    self._preload_stt_async()
                                    if self.audio_cue_manager:
                                        self.audio_cue_manager.play_cue(CueType.WAKE)
                                    self._enter_listening_state()
                            continue

                        if current_state == JarvisState.SUSPENDED:
                            self._handle_suspended(context)
                            continue

                        if current_state == JarvisState.CONFIRMING_DRY_RUN:
                            if context.is_screen_locked:
                                logger.info(
                                    "Lock screen engaged during confirmation. Cancelling confirmation."
                                )
                                self.confirmation_frames = []
                                active_dialog = getattr(
                                    self.dispatcher, "active_dialog", None
                                )
                                if active_dialog is not None and hasattr(
                                    active_dialog, "reject"
                                ):
                                    try:
                                        active_dialog.reject()
                                    except Exception as e:
                                        logger.debug(
                                            f"Error rejecting active confirmation dialog: {e}"
                                        )
                                state_manager.set_state(JarvisState.SUSPENDED)
                                continue
                            if self._is_tts_busy():
                                self.ui.update(status="Aguardando Confirmação...")
                                continue
                            self._handle_confirmation(pcm, rms, now)
                            continue

                        if current_state in (
                            JarvisState.THINKING,
                            JarvisState.EXECUTING,
                            JarvisState.ERROR,
                        ):
                            self._handle_busy_state(current_state)
                            continue

                        if current_state == JarvisState.LISTENING:
                            if context.is_screen_locked:
                                logger.info(
                                    "Lock screen engaged during listening. Aborting listening."
                                )
                                self.command_frames = []
                                self.silence_start = None
                                state_manager.set_state(JarvisState.SUSPENDED)
                                continue

                            # PTT Check: if we are in PTT hold mode and key is released, stop
                            action_obj = self.activation_manager.evaluate(context)
                            if (
                                action_obj.action_type
                                == ActivationActionType.TRIGGER_PTT_STOP
                            ):
                                self._stop_listening_and_process(now)
                                continue

                            if self._is_tts_busy():
                                self.ui.update(status="Aguardando...")
                                continue

                            self._handle_listening(pcm, rms, now)
                            continue

                        if current_state == JarvisState.CALIBRATING:
                            self._handle_calibration(pcm, rms, context)
                            continue

                        if current_state == JarvisState.IDLE:
                            self._handle_idle(pcm, rms, context)

        except Exception as e:
            logger.error(f"Controller loop error: {e}", exc_info=True)
        finally:
            self._cleanup()

    def _on_state_change(
        self,
        old_state: JarvisState,
        new_state: JarvisState,
        context: dict[str, Any] | None,
    ) -> None:
        # 1. Resource Management (Memory Optimization)
        if new_state in (
            JarvisState.MUTED,
            JarvisState.SUSPENDED,
            JarvisState.SLEEPING,
        ):
            # Unload heavy models asynchronously when entering muted, suspended, or sleeping state
            threading.Thread(target=stt_engine.unload, daemon=True).start()
            if self.model and hasattr(self.model, "reset"):
                try:
                    with self._model_lock:
                        self.model.reset()
                except Exception as e:
                    logger.debug(f"Resetting wakeword model during suspend: {e}")
        elif (
            old_state
            in (JarvisState.MUTED, JarvisState.SUSPENDED, JarvisState.SLEEPING)
            and new_state == JarvisState.IDLE
        ):
            # Proactively reload models asynchronously when coming back to IDLE if lazy loading disabled
            stt_conf = self.config.get("stt", {})
            if not stt_conf.get("lazy_load", True):
                self._preload_stt_async()

        # 2. State-specific Logic
        if new_state == JarvisState.CONFIRMING_DRY_RUN:
            self.ignore_audio_until = 0
            logger.info("Entering Confirmation: Listening immediately.")

        if (
            old_state
            in (
                JarvisState.EXECUTING,
                JarvisState.THINKING,
                JarvisState.CONFIRMING_DRY_RUN,
                JarvisState.ERROR,
            )
            and new_state == JarvisState.IDLE
        ):
            logger.info(
                f"Transition {old_state.name} -> IDLE. Resetting buffers and applying cooldown."
            )
            try:
                if self.model and hasattr(self.model, "reset"):
                    with self._model_lock:
                        self.model.reset()
                now = time.time()
                self.ignore_audio_until = now + 0.8
                self.cooldown = now + self.cooldown_seconds
            except Exception as e:
                logger.error(f"Error during post-execution reset: {e}")

    def _handle_confirmation(self, pcm: np.ndarray, rms: float, now: float) -> None:
        self.ui.update(status="Aguardando Confirmação...")
        self.confirmation_frames.append(pcm.tobytes())

        if self.confirmation_start_time is None:
            self.confirmation_start_time = now

        silence_rms_threshold = (
            self.config.get("voice_activation", {})
            .get("thresholds", {})
            .get("silence_rms", 15.0)
        )
        silence_duration = 0.5
        max_confirmation_timeout = 4.0

        if rms < silence_rms_threshold:
            if self.confirmation_silence_start is None:
                self.confirmation_silence_start = now
        else:
            self.confirmation_silence_start = None

        should_transcribe = False
        if (
            self.confirmation_silence_start is not None
            and now - self.confirmation_silence_start >= silence_duration
            and len(self.confirmation_frames) > 5
        ):
            should_transcribe = True
        elif now - self.confirmation_start_time >= max_confirmation_timeout:
            should_transcribe = True

        if should_transcribe and self.confirmation_frames:
            audio_chunk = b"".join(self.confirmation_frames)
            self.confirmation_frames = []
            self.confirmation_silence_start = None
            self.confirmation_start_time = None

            try:
                # Provide confirmation-specific contextual hints to the STT model
                confirmation_prompt = stt_engine.build_contextual_prompt(
                    ["sim", "confirma", "executa", "não", "cancela", "esquece"]
                )
                text = stt_engine.transcribe(
                    audio_chunk, initial_prompt=confirmation_prompt
                )
                decision = evaluate_voice_confirmation(text)
                dialog = getattr(self.dispatcher, "active_dialog", None)
                if decision == "approve":
                    logger.info(f"Voice confirmation: APPROVED ('{text}')")
                    if dialog is not None:
                        dialog.approve()
                    self.ignore_audio_until = time.time() + 0.3
                elif decision == "reject":
                    logger.info(f"Voice confirmation: REJECTED ('{text}')")
                    if dialog is not None:
                        dialog.reject()
                    self.ignore_audio_until = time.time() + 0.3
                else:
                    logger.debug(
                        f"Voice confirmation unaligned: '{text}'. Still listening..."
                    )
            except Exception as e:
                logger.error(f"STT Error during confirmation: {e}")

    def _handle_busy_state(self, current_state: JarvisState) -> None:
        status_map = {
            JarvisState.THINKING: "Processando...",
            JarvisState.EXECUTING: "Executando...",
            JarvisState.ERROR: "Erro Detectado!",
        }
        self.ui.update(status=status_map.get(current_state, "Ocupado"))

    @staticmethod
    def _preload_stt_async() -> None:
        """Preloads Faster-Whisper in a background thread without stalling audio capture."""
        if stt_engine.model is None:
            threading.Thread(target=stt_engine.load, daemon=True).start()

    def _is_tts_busy(self) -> bool:
        """Returns True while TTS is speaking or actively synthesizing/queued."""
        return bool(self.tts_engine.is_speaking) or (
            getattr(self.tts_engine, "has_pending_speech", False) is True
        )

    def _reset_capture_windows(self) -> None:
        """Clears partial pre-prompt audio buffers and timers after Jarvis finishes speaking."""
        self.command_frames.clear()
        self.command_start_time = None
        self.silence_start = None
        self.confirmation_frames.clear()
        self.confirmation_silence_start = None
        self.confirmation_start_time = None

    def _enter_listening_state(self) -> None:
        """Transitions cleanly into LISTENING and speaks the configured response phrase."""
        if hasattr(self.tts_engine, "clear_queue"):
            self.tts_engine.clear_queue()
        self.tts_engine.speak(self.response_phrase)
        state_manager.set_state(JarvisState.LISTENING)
        self.command_frames = []
        self.confirmation_frames = []
        self.silence_start = None
        # Anchor command_start_time on the first un-ignored listening frame
        self.command_start_time = None

    def _handle_listening(self, pcm: np.ndarray, rms: float, now: float) -> None:
        self.ui.update(status="Gravando...")
        if self.command_start_time is None:
            self.command_start_time = now
        self.command_frames.append(pcm.tobytes())

        stop_recording = False
        silence_rms_threshold = (
            self.config.get("voice_activation", {})
            .get("thresholds", {})
            .get("silence_rms", 15.0)
        )
        silence_end_timeout = (
            self.config.get("voice_activation", {})
            .get("timeouts", {})
            .get("silence_end_seconds", 1.5)
        )
        max_listening_timeout = (
            self.config.get("voice_activation", {})
            .get("timeouts", {})
            .get("max_listening_seconds", 10.0)
        )

        if rms < silence_rms_threshold:
            if self.silence_start is None:
                self.silence_start = now
            elif now - self.silence_start > silence_end_timeout:
                stop_recording = True
        else:
            self.silence_start = None

        if (
            self.command_start_time is not None
            and now - self.command_start_time > max_listening_timeout
        ):
            logger.warning("Listening timeout reached.")
            stop_recording = True

        if stop_recording:
            self._stop_listening_and_process(now)

    def _stop_listening_and_process(self, now: float) -> None:
        if self.audio_cue_manager:
            self.audio_cue_manager.play_cue(CueType.COMMAND_RECOGNIZED)
        if hasattr(self.tts_engine, "warmup_async"):
            self.tts_engine.warmup_async()
        audio_bytes = b"".join(self.command_frames)
        state_manager.set_state(JarvisState.THINKING)
        self.task_queue.put(Job(type=JobType.LLM_DYNAMIC, payload=audio_bytes))
        self.command_frames = []
        self.silence_start = None

    def _handle_suspended(self, context: ActivationContext) -> None:
        if context.is_screen_locked:
            self.ui.update(status="Suspenso (Tela Bloqueada)")
        else:
            self.ui.update(status="Suspenso (Tela Cheia)")
        action_obj = self.activation_manager.evaluate(context)
        if action_obj.action_type == ActivationActionType.TRIGGER_PTT_START:
            logger.info("Waking up from Suspended via PTT!")
            self._preload_stt_async()
            if self.audio_cue_manager:
                self.audio_cue_manager.play_cue(CueType.WAKE)
            self._enter_listening_state()
            self.cooldown = context.timestamp + self.cooldown_seconds
        elif action_obj.action_type == ActivationActionType.RESUME:
            logger.info("Resuming from suspend to IDLE.")
            state_manager.set_state(JarvisState.IDLE)

    def _handle_idle(
        self, pcm: np.ndarray, rms: float, context: ActivationContext
    ) -> None:
        tts_busy = self._is_tts_busy()
        if tts_busy:
            self.ui.update(status="Respondendo...")
        elif getattr(self.audio_manager, "is_signal_dead", False):
            self.ui.update(status="Sem sinal do microfone")
        else:
            self.ui.update(
                status="Pronto"
                if context.timestamp > self.cooldown
                else "Aguardando..."
            )

        highest_score = 0.0
        detected_wakeword = None
        speech_rms_threshold = (
            self.config.get("voice_activation", {})
            .get("thresholds", {})
            .get("speech_rms", 20.0)
        )

        wakeword_active = (
            self.model is not None
            and self.activation_manager.mode in ("hybrid", "always_listening")
            and self.activation_manager.ww_config.get("enabled", True)
        )

        if (
            wakeword_active
            and rms > speech_rms_threshold
            and context.timestamp > self.cooldown
        ):
            with self._model_lock:
                prediction = self.model.predict(pcm)
            for model_key, score in prediction.items():
                if score > highest_score:
                    highest_score = float(score)
                    detected_wakeword = model_key

            if highest_score > 0.1:
                logger.debug(f"Prediction debug (RMS: {rms:.1f}): {prediction}")

        self.ui.update(score=highest_score)

        # Clean the wake word name (e.g., 'hey_jarvis_v0.1' -> 'hey_jarvis')
        ww_name_clean = None
        if detected_wakeword:
            ww_name_clean = next(
                (n for n in self.loaded_names if n in detected_wakeword),
                detected_wakeword,
            )

        # Update context with wake word info before delegation
        context.wakeword_score = highest_score
        context.wakeword_detected = ww_name_clean

        # Delegate activation decision to Manager
        action_obj = self.activation_manager.evaluate(context)

        if action_obj.action_type == ActivationActionType.SUSPEND:
            if tts_busy and not context.is_screen_locked:
                return
            if state_manager.get_state() == JarvisState.IDLE:
                state_manager.set_state(JarvisState.SUSPENDED)
            return

        if action_obj.action_type in (
            ActivationActionType.TRIGGER_WAKE,
            ActivationActionType.TRIGGER_PTT_START,
        ):
            if hasattr(self.tts_engine, "clear_queue"):
                self.tts_engine.clear_queue()
            source = action_obj.source
            if source == "WAKE_WORD":
                ww_name_clean = context.wakeword_detected
                logger.info(
                    f"Wake word '{ww_name_clean}' detected! (Score: {highest_score:.2f})"
                )
                if self.audio_cue_manager:
                    self.audio_cue_manager.play_cue(CueType.WAKE)

                configured_keyword = (
                    self.config.get("voice_activation", {})
                    .get("wake_word", {})
                    .get("keyword", "hey_jarvis")
                )
                if ww_name_clean == configured_keyword:
                    self._enter_listening_state()
                else:
                    self.tts_engine.speak(self.response_phrase)
                    self.task_queue.put(
                        Job(
                            type=JobType.WAKEWORD,
                            payload=(ww_name_clean, highest_score),
                        )
                    )
                    state_manager.set_state(JarvisState.EXECUTING)

            elif source == "PTT":
                logger.info("PTT Activation triggered!")
                if self.audio_cue_manager:
                    self.audio_cue_manager.play_cue(CueType.WAKE)
                self._enter_listening_state()

            self.cooldown = context.timestamp + self.cooldown_seconds

    def _handle_calibration(
        self, pcm: np.ndarray, rms: float, context: ActivationContext
    ) -> None:
        self.ui.update(status="Calibrando...")

        highest_score = 0.0
        if self.model is not None:
            with self._model_lock:
                prediction = self.model.predict(pcm)
            configured_keyword = (
                self.config.get("voice_activation", {})
                .get("wake_word", {})
                .get("keyword", "hey_jarvis")
            )
            target_scores = [
                float(score)
                for k, score in prediction.items()
                if configured_keyword in k or k in configured_keyword
            ]
            highest_score = (
                max(target_scores)
                if target_scores
                else max((float(s) for s in prediction.values()), default=0.0)
            )

        if hasattr(self.ui, "update_calibration"):
            self.ui.update_calibration(score=highest_score, rms=rms)

    def apply_audio_calibration(
        self,
        threshold: float,
        volume_multiplier: float,
        speech_rms: float | None = None,
    ) -> None:
        """Applies dynamic audio calibration parameters in memory immediately."""
        self.threshold = float(threshold)
        self.config.setdefault("voice_activation", {}).setdefault("wake_word", {})[
            "threshold"
        ] = float(threshold)
        self.activation_manager.ww_config["threshold"] = float(threshold)

        self.audio_manager.set_volume_multiplier(volume_multiplier)
        self.config.setdefault("voice_activation", {})["volume_multiplier"] = float(
            volume_multiplier
        )

        if speech_rms is not None:
            self.config.setdefault("voice_activation", {}).setdefault("thresholds", {})[
                "speech_rms"
            ] = float(speech_rms)

        logger.info(
            f"Applied live audio calibration: threshold={self.threshold:.2f}, "
            f"volume_multiplier={volume_multiplier:.2f}x"
            + (f", speech_rms={speech_rms:.1f}" if speech_rms is not None else "")
        )

    def _cleanup(self) -> None:
        self.audio_manager.cleanup()
