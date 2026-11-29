import logging
import threading
import time
from typing import Any

import numpy as np

from core.audio.audio_engine import safe_reset_audio, try_open_audio_stream
from core.audio.portaudio_lock import terminate_pyaudio

logger = logging.getLogger(__name__)


class AudioLoopManager:
    """Manages the physical audio hardware stream, volume multipliers, and self-healing.

    This class isolates PyAudio dependencies and raw device recovery logic from the main controller.
    """

    def __init__(
        self,
        config: dict[str, Any],
        dispatcher: Any,
        ui: Any,
        pa: Any,
        stream: Any,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.config = config
        self.dispatcher = dispatcher
        self.ui = ui
        self.pa = pa
        self.stream = stream
        self.stop_event = stop_event
        self.consecutive_zero_rms = 0

        self.frame_size = config.get("voice_activation", {}).get(
            "frames_per_buffer", 1280
        )
        self.volume_multiplier = float(
            config.get("voice_activation", {}).get(
                "volume_multiplier",
                config.get("jarvis", {}).get("volume_multiplier", 1.0),
            )
        )
        self.max_zero_rms_before_reset = (
            config.get("voice_activation", {})
            .get("thresholds", {})
            .get("max_zero_rms_frames", 30)
        )
        self.reconnect_interval_seconds: float = float(
            config.get("voice_activation", {})
            .get("timeouts", {})
            .get("mic_reconnect_seconds", 5.0)
        )
        self._last_reconnect_attempt: float = time.monotonic()

    @property
    def is_available(self) -> bool:
        """Returns True when an active microphone stream is available."""
        return self.stream is not None

    def read_frame(self) -> tuple[np.ndarray | None, float]:
        """Reads a frame of audio from the input stream and calculates its RMS.

        If a stream error occurs, it attempts to safely reset the audio device.
        When no stream is available, retries opening periodically without crashing.
        """
        if self.stream is None:
            if self.stop_event is not None and self.stop_event.is_set():
                return None, 0.0
            now = time.monotonic()
            if now - self._last_reconnect_attempt >= self.reconnect_interval_seconds:
                self._last_reconnect_attempt = now
                pa, stream = try_open_audio_stream(self.config)
                if stream is not None:
                    self.pa, self.stream = pa, stream
                    self.dispatcher.audio_stream = self.stream
                    self.consecutive_zero_rms = 0
                    logger.info("Microphone reconnected successfully.")
                    self.ui.update(status="Microfone reconectado")
                else:
                    self.ui.update(status="Microfone indisponível")
                    time.sleep(0.2)
                    return None, 0.0
            else:
                self.ui.update(status="Microfone indisponível")
                time.sleep(0.2)
                return None, 0.0

        try:
            audio_data = self.stream.read(self.frame_size, exception_on_overflow=False)
            pcm = np.frombuffer(audio_data, dtype=np.int16)

            if self.volume_multiplier != 1.0:
                pcm = (
                    (pcm * self.volume_multiplier).clip(-32768, 32767).astype(np.int16)
                )

            rms = np.sqrt(np.mean(pcm.astype(np.float32) ** 2))
            return pcm, rms
        except Exception as e:
            if self.stop_event is not None and self.stop_event.is_set():
                return None, 0.0
            logger.error(f"Microphone stream error: {e}. Resetting...")
            self.ui.update(status="Resetting Mic...")
            self.pa, self.stream = safe_reset_audio(self.pa, self.stream)
            self.dispatcher.audio_stream = self.stream
            if self.stream is None:
                self._last_reconnect_attempt = time.monotonic()
                self.ui.update(status="Microfone indisponível")
            time.sleep(1)
            return None, 0.0

    def check_dead_silence(self, rms: float, model: Any) -> bool:
        """Verifies if the stream is dead silent (absolute 0.0 RMS) and performs self-healing.

        Args:
            rms (float): The current audio frame volume.
            model (Any): The wake word model to reset on self-heal.
        """
        if self.stream is None:
            return False

        if rms == 0.0:
            self.consecutive_zero_rms += 1
        else:
            self.consecutive_zero_rms = 0

        if self.consecutive_zero_rms > self.max_zero_rms_before_reset:
            logger.warning(
                "Dead silence (0.0 RMS) detected! Self-healing audio stream..."
            )
            self.ui.update(status="Self-Healing...")
            self.pa, self.stream = safe_reset_audio(self.pa, self.stream)
            self.dispatcher.audio_stream = self.stream
            self.consecutive_zero_rms = 0
            if self.stream is None:
                self._last_reconnect_attempt = time.monotonic()
                self.ui.update(status="Microfone indisponível")
            if model and hasattr(model, "reset"):
                try:
                    model.reset()
                except Exception as e:
                    logger.debug(f"Resetting model during audio self-healing: {e}")
            return True
        return False

    def set_volume_multiplier(self, gain: float) -> None:
        """Dynamically updates the microphone volume multiplier."""
        self.volume_multiplier = max(0.1, float(gain))
        logger.info(
            f"Microphone volume multiplier updated to {self.volume_multiplier:.2f}x"
        )

    def cleanup(self) -> None:
        """Safely stops and releases PyAudio resources."""
        logger.info("Cleaning up AudioLoopManager...")
        try:
            if self.stream is not None:
                self.stream.stop_stream()
                self.stream.close()
            if self.pa is not None:
                terminate_pyaudio(self.pa)
        except Exception as e:
            logger.debug(f"Error terminating PyAudio: {e}")
