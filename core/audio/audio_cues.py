import atexit
import io
import math
import struct
import threading
import time
import wave
import winsound
from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum
from functools import lru_cache
from typing import Any

from core.infra.logger_config import logger


class CueType(StrEnum):
    WAKE = "wake"
    COMMAND_RECOGNIZED = "command_recognized"
    ACTION_COMPLETED = "action_completed"


_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="AudioCueWorker")
atexit.register(_executor.shutdown, wait=False)


@lru_cache(maxsize=16)
def _build_tone_wav(
    frequency: int,
    duration_ms: int,
    volume: float = 0.30,
    sample_rate: int = 22050,
    lead_in_ms: int = 35,
    tail_ms: int = 25,
) -> bytes:
    """Synthesizes a smooth mono 16-bit PCM WAV sine chime in memory.

    Includes a short silent lead-in so virtual audio enhancers (such as FxSound)
    and USB headsets wake their output buffer before the tone attack starts.
    """
    freq = max(100, min(int(frequency), 8000))
    tone_ms = max(40, int(duration_ms))
    amp = max(0.05, min(float(volume), 1.0)) * 32767.0

    lead_samples = int(sample_rate * max(0, lead_in_ms) / 1000)
    tone_samples = int(sample_rate * tone_ms / 1000)
    tail_samples = int(sample_rate * max(0, tail_ms) / 1000)
    fade_samples = min(tone_samples // 4, int(sample_rate * 0.010))

    pcm = bytearray((lead_samples + tone_samples + tail_samples) * 2)
    two_pi_f_over_sr = 2.0 * math.pi * freq / sample_rate
    offset = lead_samples * 2
    for i in range(tone_samples):
        env = 1.0
        if fade_samples > 0:
            if i < fade_samples:
                env = 0.5 * (1.0 - math.cos(math.pi * i / fade_samples))
            elif i >= tone_samples - fade_samples:
                rem = tone_samples - 1 - i
                env = 0.5 * (1.0 - math.cos(math.pi * rem / fade_samples))
        sample = int(amp * env * math.sin(two_pi_f_over_sr * i))
        struct.pack_into("<h", pcm, offset + i * 2, max(-32768, min(32767, sample)))

    wav_buf = io.BytesIO()
    with wave.open(wav_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return wav_buf.getvalue()


def _play_sound_async(frequency: int, duration: int) -> None:
    try:
        wav_bytes = _build_tone_wav(frequency, duration)
        winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except Exception as e:
        logger.debug(f"Audio cue PlaySound error ({e}); falling back to winsound.Beep.")
        try:
            winsound.Beep(frequency, duration)
        except Exception as beep_err:
            logger.debug(f"Audio cue playback error: {beep_err}")


class AudioCueManager:
    """Manages debounced non-blocking audio cue sound effects."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config.setdefault("audio_cues", {})
        self.debounce_ms = self.config.get("debounce_ms", 200)
        self.last_cue_time = float("-inf")
        self._lock = threading.Lock()

        freq_config = self.config.get("frequencies", {})
        self.cue_frequencies = {
            CueType.WAKE: (
                freq_config.get("wake", [800, 80])[0],
                freq_config.get("wake", [800, 80])[1],
            ),
            CueType.COMMAND_RECOGNIZED: (
                freq_config.get("command_recognized", [1000, 60])[0],
                freq_config.get("command_recognized", [1000, 60])[1],
            ),
            CueType.ACTION_COMPLETED: (
                freq_config.get("action_completed", [1200, 100])[0],
                freq_config.get("action_completed", [1200, 100])[1],
            ),
        }

    @property
    def enabled(self) -> bool:
        """Dynamically check if audio cues are enabled in config."""
        return bool(self.config.get("enabled", True))

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self.config["enabled"] = value

    def play_cue(self, cue_type: CueType) -> bool:
        if not self.enabled:
            return False

        with self._lock:
            now = time.monotonic() * 1000.0
            if now - self.last_cue_time < self.debounce_ms:
                logger.debug(f"Audio cue '{cue_type}' debounced.")
                return False
            self.last_cue_time = now

        freq, dur = self.cue_frequencies.get(cue_type, (800, 80))
        _executor.submit(_play_sound_async, freq, dur)
        return True
