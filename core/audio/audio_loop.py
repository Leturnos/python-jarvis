import threading
import time
from typing import Any

import numpy as np

from core.audio.audio_engine import (
    get_active_input_device_name,
    get_live_wavein_devices,
    safe_reset_audio,
    try_open_audio_stream,
)
from core.audio.portaudio_lock import terminate_pyaudio
from core.infra.logger_config import logger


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
        notifier: Any = None,
    ) -> None:
        self.config = config
        self.dispatcher = dispatcher
        self.ui = ui
        self.pa = pa
        self.stream = stream
        self.stop_event = stop_event
        self.notifier = notifier
        self.consecutive_zero_rms = 0
        self.consecutive_silent_signal_frames = 0
        self._has_received_signal_on_stream = False
        self._signal_dead = False
        self._notified_no_signal_for_stream = False
        self._self_healed_this_silence_episode = False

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
        self.dead_signal_threshold_frames = max(
            10,
            int(
                config.get("voice_activation", {})
                .get("thresholds", {})
                .get("dead_signal_frames", 38)
            ),
        )
        self.reconnect_interval_seconds: float = float(
            config.get("voice_activation", {})
            .get("timeouts", {})
            .get("mic_reconnect_seconds", 5.0)
        )
        self.device_check_interval_seconds: float = float(
            config.get("voice_activation", {})
            .get("timeouts", {})
            .get("mic_device_check_seconds", 2.0)
        )
        self._last_reconnect_attempt: float = time.monotonic()
        self._last_device_check: float = self._last_reconnect_attempt
        self._last_no_signal_notify: float = 0.0
        self.no_signal_notify_cooldown_seconds: float = 30.0
        self._last_wavein_devices: tuple[str, ...] = get_live_wavein_devices()
        self.active_device_name: str | None = (
            get_active_input_device_name(pa, config) if stream is not None else None
        )

    @property
    def is_available(self) -> bool:
        """Returns True when an active microphone stream is available."""
        return self.stream is not None

    @property
    def is_signal_dead(self) -> bool:
        """Returns True when the open microphone stream is only emitting digital silence/dither."""
        return self._signal_dead

    def _reset_signal_tracking(self) -> None:
        """Resets silence/no-signal trackers after opening or re-initializing a stream."""
        self.consecutive_zero_rms = 0
        self.consecutive_silent_signal_frames = 0
        self._has_received_signal_on_stream = False
        self._signal_dead = False
        self._notified_no_signal_for_stream = False
        self._self_healed_this_silence_episode = False

    def _notify(
        self,
        title: str,
        message: str,
        level: str = "warning",
        duration: int = 5,
    ) -> None:
        if self.notifier is None:
            return
        try:
            self.notifier.notify(
                title=title, message=message, duration=duration, level=level
            )
        except TypeError:
            try:
                self.notifier.notify(title=title, message=message)
            except Exception:
                pass
        except Exception:
            pass

    def _check_default_device_changed(self, now: float) -> bool:
        """Detects Windows default recording device plug/unplug events via winmm.

        Returns True if the stream became unavailable after re-initialization.
        """
        if self.config.get("voice_activation", {}).get("device_index") is not None:
            return False
        if now - self._last_device_check < self.device_check_interval_seconds:
            return False
        self._last_device_check = now

        live_devices = get_live_wavein_devices()
        old_default = (
            self._last_wavein_devices[0] if self._last_wavein_devices else None
        )
        new_default = live_devices[0] if live_devices else None
        self._last_wavein_devices = live_devices

        if old_default == new_default:
            return False

        logger.info(
            f"Windows default microphone changed: {old_default!r} -> {new_default!r}. "
            "Re-initializing audio stream..."
        )
        self.pa, self.stream = safe_reset_audio(
            self.pa, self.stream, config=self.config
        )
        self.dispatcher.audio_stream = self.stream
        self._reset_signal_tracking()
        self.active_device_name = (
            get_active_input_device_name(self.pa, self.config)
            if self.stream is not None
            else None
        )
        if self.stream is None:
            self._last_reconnect_attempt = now
            self.ui.update(status="Microfone indisponível")
            self._notify(
                "Jarvis - Microfone desconectado",
                "Nenhum microfone disponível. A Paleta de Comandos (Ctrl+Shift+P) continua disponível.",
            )
            return True

        self.ui.update(status="Pronto")
        return False

    def read_frame(self) -> tuple[np.ndarray | None, float]:
        """Reads a frame of audio from the input stream and calculates its RMS.

        If a stream error occurs, it attempts to safely reset the audio device.
        When no stream is available, retries opening periodically without crashing.
        """
        just_reconnected = False
        if self.stream is None:
            if self.stop_event is not None and self.stop_event.is_set():
                return None, 0.0
            now = time.monotonic()
            devices_appeared = False
            if now - self._last_device_check >= self.device_check_interval_seconds:
                self._last_device_check = now
                live_devices = get_live_wavein_devices()
                devices_appeared = bool(live_devices) and (
                    live_devices != self._last_wavein_devices
                )
                self._last_wavein_devices = live_devices

            if (
                now - self._last_reconnect_attempt >= self.reconnect_interval_seconds
                or devices_appeared
            ):
                self._last_reconnect_attempt = now
                pa, stream = try_open_audio_stream(self.config)
                if stream is not None:
                    self.pa, self.stream = pa, stream
                    self.dispatcher.audio_stream = self.stream
                    self._reset_signal_tracking()
                    self.active_device_name = get_active_input_device_name(
                        pa, self.config
                    )
                    just_reconnected = True
                    logger.info("Microphone reconnected successfully.")
                    self.ui.update(status="Microfone reconectado")
                    self._notify(
                        "Jarvis - Microfone reconectado",
                        "O microfone voltou a responder.",
                        level="success",
                        duration=3,
                    )
                else:
                    self.ui.update(status="Microfone indisponível")
                    time.sleep(0.2)
                    return None, 0.0
            else:
                self.ui.update(status="Microfone indisponível")
                time.sleep(0.2)
                return None, 0.0

        if not just_reconnected and self._check_default_device_changed(
            time.monotonic()
        ):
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
            self.pa, self.stream = safe_reset_audio(
                self.pa, self.stream, config=self.config
            )
            self.dispatcher.audio_stream = self.stream
            self._reset_signal_tracking()
            self._last_wavein_devices = get_live_wavein_devices()
            self.active_device_name = (
                get_active_input_device_name(self.pa, self.config)
                if self.stream is not None
                else None
            )
            if self.stream is None:
                self._last_reconnect_attempt = time.monotonic()
                self.ui.update(status="Microfone indisponível")
                self._notify(
                    "Jarvis - Microfone desconectado",
                    "O microfone foi desconectado. A Paleta de Comandos (Ctrl+Shift+P) continua disponível.",
                )
            time.sleep(1)
            return None, 0.0

    def check_dead_silence(
        self, rms: float, model: Any, pcm: np.ndarray | None = None
    ) -> bool:
        """Verifies if the stream is dead silent (0.0 RMS or ±1 LSB Windows dither).

        Performs at most one PyAudio self-heal per zero-RMS silence episode (avoiding
        infinite reset loops) and surfaces a clear 'Sem sinal do microfone' status
        when an open stream (such as a disconnected virtual mic) delivers no real signal.
        """
        if self.stream is None:
            return False

        if pcm is not None and len(pcm) > 0:
            is_digital_silence = int(np.max(np.abs(pcm.astype(np.int32)))) <= 1
        else:
            is_digital_silence = rms == 0.0

        if not is_digital_silence:
            if self._signal_dead:
                self._signal_dead = False
                self._notified_no_signal_for_stream = False
                logger.info("Microphone audio signal restored.")
                self.ui.update(status="Pronto")
                self._notify(
                    "Jarvis - Microfone reconectado",
                    "Sinal de microfone restabelecido.",
                    level="success",
                    duration=3,
                )
            self._has_received_signal_on_stream = True
            self.consecutive_zero_rms = 0
            self.consecutive_silent_signal_frames = 0
            self._self_healed_this_silence_episode = False
            return False

        self.consecutive_silent_signal_frames += 1
        if rms == 0.0:
            self.consecutive_zero_rms += 1
        else:
            self.consecutive_zero_rms = 0

        if (
            self.consecutive_zero_rms > self.max_zero_rms_before_reset
            and not self._self_healed_this_silence_episode
        ):
            logger.warning(
                "Dead silence (0.0 RMS) detected! Self-healing audio stream..."
            )
            self.ui.update(status="Self-Healing...")
            self.pa, self.stream = safe_reset_audio(
                self.pa, self.stream, config=self.config
            )
            self.dispatcher.audio_stream = self.stream
            self.consecutive_zero_rms = 0
            self._self_healed_this_silence_episode = True
            self.active_device_name = (
                get_active_input_device_name(self.pa, self.config)
                if self.stream is not None
                else None
            )
            if self.stream is None:
                self._last_reconnect_attempt = time.monotonic()
                self.ui.update(status="Microfone indisponível")
            if model and hasattr(model, "reset"):
                try:
                    model.reset()
                except Exception as e:
                    logger.debug(f"Resetting model during audio self-healing: {e}")
            return True

        threshold = (
            self.dead_signal_threshold_frames
            if not self._has_received_signal_on_stream
            else int(self.dead_signal_threshold_frames * 1.6)
        )
        if self.consecutive_silent_signal_frames >= threshold and not self._signal_dead:
            self._signal_dead = True
            self.ui.update(status="Sem sinal do microfone")
            dev_label = (
                f"dispositivo: {self.active_device_name}"
                if self.active_device_name
                else "dispositivo padrão"
            )
            logger.warning(f"No microphone audio signal detected ({dev_label}).")
            now = time.monotonic()
            if not self._notified_no_signal_for_stream and (
                self._last_no_signal_notify == 0.0
                or now - self._last_no_signal_notify
                >= self.no_signal_notify_cooldown_seconds
            ):
                self._notified_no_signal_for_stream = True
                self._last_no_signal_notify = now
                self._notify(
                    "Jarvis - Sem sinal do microfone",
                    f"Nenhum áudio detectado ({dev_label}). Verifique seu microfone; "
                    "a Paleta de Comandos (Ctrl+Shift+P) continua disponível.",
                    level="warning",
                    duration=5,
                )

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
        if self.stream is not None:
            try:
                self.stream.stop_stream()
            except Exception as e:
                logger.debug(f"Error stopping audio stream: {e}")
            try:
                self.stream.close()
            except Exception as e:
                logger.debug(f"Error closing audio stream: {e}")
        if self.pa is not None:
            try:
                terminate_pyaudio(self.pa)
            except Exception as e:
                logger.debug(f"Error terminating PyAudio: {e}")
