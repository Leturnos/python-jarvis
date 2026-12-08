import gc
import sys
import threading
from typing import Any

import numpy as np
from faster_whisper import WhisperModel

from core.infra.config import config
from core.infra.logger_config import logger
from core.shared.errors import TechnicalError
from core.shared.utils import post_process_stt_text, trim_working_set

DEFAULT_SPEECH_KEYWORDS: list[str] = [
    "Jarvis",
    "timer",
    "pomodoro",
    "YouTube",
    "GitHub",
    "pull request",
    "PR",
    "clipboard",
    "Obsidian",
    "Spotify",
    "porta",
    "localhost",
    "Docker",
    "Python",
    "VS Code",
    "commit",
    "status",
]


class STTEngine:
    def __init__(
        self, model_size: str | None = None, config_dict: dict | None = None
    ) -> None:
        if config_dict is None:
            stt_conf = config.get("stt", {})
        else:
            stt_conf = config_dict.get("stt", {})

        self.stt_conf = stt_conf
        self.model_size = (
            model_size if model_size is not None else stt_conf.get("model_size", "tiny")
        )
        if not self.model_size:
            self.model_size = "tiny"

        self.device = stt_conf.get("device", "cpu") or "cpu"
        self.compute_type = stt_conf.get("compute_type", "int8") or "int8"
        self.language = stt_conf.get("language", "pt") or "pt"
        self.lazy_load = bool(stt_conf.get("lazy_load", True))
        self.auto_unload_seconds = int(stt_conf.get("auto_unload_seconds", 180))
        self.vad_filter = bool(stt_conf.get("vad_filter", True))
        self.vad_min_silence_duration_ms = int(
            stt_conf.get("vad_min_silence_duration_ms", 500)
        )

        self._lock = threading.RLock()
        self._transcribe_cv = threading.Condition(self._lock)
        self._active_transcriptions = 0
        self._unload_timer: threading.Timer | None = None
        self.model: WhisperModel | None = None

    def load(self) -> None:
        """Loads the Whisper model into memory if not already loaded."""
        with self._lock:
            if self.model is None:
                logger.info(
                    f"Loading Faster Whisper model ({self.model_size}) on {self.device}..."
                )
                try:
                    self.model = WhisperModel(
                        self.model_size,
                        device=self.device,
                        compute_type=self.compute_type,
                    )
                    self._reset_unload_timer()
                except Exception as e:
                    logger.error(f"Failed to load STT model: {e}")

    def unload(self) -> None:
        """Unloads the model and clears memory references."""
        if sys.is_finalizing():
            return
        with self._lock:
            if self._unload_timer is not None:
                self._unload_timer.cancel()
                self._unload_timer = None

            if self._active_transcriptions > 0:
                self._transcribe_cv.wait_for(
                    lambda: self._active_transcriptions == 0, timeout=2.0
                )
            if self._active_transcriptions > 0:
                logger.debug("Deferring STT unload while transcription is active.")
                return

            if self.model is not None:
                logger.info(
                    f"Unloading Faster Whisper model ({self.model_size}) to save resources..."
                )
                # Remove reference and backend objects
                self.model = None

                # Explicitly call garbage collector to free memory
                gc.collect()

                # Trim process working set on Windows to return freed C++ heap pages to OS
                trim_working_set()

    def _reset_unload_timer(self) -> None:
        """Resets or cancels the auto-unload timer based on configured TTL."""
        with self._lock:
            if self._unload_timer is not None:
                self._unload_timer.cancel()
                self._unload_timer = None

            if self.auto_unload_seconds > 0:
                self._unload_timer = threading.Timer(
                    self.auto_unload_seconds, self.unload
                )
                self._unload_timer.daemon = True
                self._unload_timer.start()

    def build_contextual_prompt(self, extra_keywords: list[str] | None = None) -> str:
        """Builds an initial prompt combining default ecosystem keywords and optional contextual terms."""
        keywords: list[str] = []
        if extra_keywords:
            keywords.extend(extra_keywords)
        keywords.extend(DEFAULT_SPEECH_KEYWORDS)
        return self.build_initial_prompt(keywords)

    def build_initial_prompt(
        self, keywords: list[str], max_chars: int | None = None
    ) -> str:
        """Builds a capped initial prompt string for Faster-Whisper."""
        if max_chars is None:
            max_chars = int(self.stt_conf.get("max_prompt_chars", 250))
        unique_keywords = list(dict.fromkeys(keywords))
        prompt_items: list[str] = []
        current_length = 0
        for kw in unique_keywords:
            item_len = len(kw) if not prompt_items else len(kw) + 2
            if current_length + item_len > max_chars:
                break
            prompt_items.append(kw)
            current_length += item_len
        return ", ".join(prompt_items)

    def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        initial_prompt: str | None = None,
    ) -> str:
        pinned = False
        try:
            with self._lock:
                # Ensure model is loaded (safety fallback)
                if self.model is None:
                    self.load()
                model = self.model
                if model is None:
                    return ""
                self._active_transcriptions += 1
                pinned = True

            # Convert raw bytes to numpy float32 array normalized to [-1.0, 1.0]
            usable_bytes = len(audio_bytes) - (len(audio_bytes) % 2)
            audio_np = (
                np.frombuffer(audio_bytes[:usable_bytes], dtype=np.int16).astype(
                    np.float32
                )
                / 32768.0
            )

            logger.info("Transcribing audio with faster-whisper...")
            kwargs: dict[str, Any] = {
                "beam_size": 1,
                "language": self.language,
                "vad_filter": self.vad_filter,
            }
            if self.vad_filter:
                kwargs["vad_parameters"] = {
                    "min_silence_duration_ms": self.vad_min_silence_duration_ms
                }
            prompt_to_use = (
                initial_prompt
                if initial_prompt is not None
                else self.build_contextual_prompt()
            )
            if prompt_to_use:
                kwargs["initial_prompt"] = prompt_to_use

            segments, info = model.transcribe(audio_np, **kwargs)

            raw_text = " ".join([segment.text for segment in segments]).strip()
            text = post_process_stt_text(raw_text)
            logger.info(f"Transcription: '{text}' (raw: '{raw_text}')")

            # Reset auto-unload TTL timer after successful transcription
            self._reset_unload_timer()
            return text
        except Exception as e:
            logger.error(f"STT Error: {e}")
            raise TechnicalError(f"STT processing failed: {e}") from e
        finally:
            if pinned:
                with self._lock:
                    self._active_transcriptions = max(
                        0, self._active_transcriptions - 1
                    )
                    self._transcribe_cv.notify_all()


stt_engine = STTEngine()
