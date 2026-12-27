import gc
import io
import queue
import re
import threading
import time
import wave
import winsound
from dataclasses import dataclass
from typing import Any

import espeakng_loader
import numpy as np
import pythoncom
import win32com.client
from numpy.typing import NDArray
from phonemizer import phonemize
from phonemizer.backend.espeak.wrapper import EspeakWrapper
from piper_onnx import Piper

from core.audio.portaudio_lock import (
    close_pyaudio_stream,
    create_pyaudio,
    open_pyaudio_stream,
    terminate_pyaudio,
)
from core.audio.voice_catalog import DEFAULT_VOICE_ID, get_voice_preset
from core.audio.voice_dsp import apply_voice_dsp
from core.audio.voice_manager import VoiceManager
from core.infra.logger_config import logger
from core.shared.constants import (
    DEFAULT_SAPI5_LANGS,
    DEFAULT_SAPI5_VOICE,
    DEFAULT_TTS_RATE,
    DEFAULT_TTS_VOLUME,
    Timing,
)

try:
    EspeakWrapper.set_library(espeakng_loader.get_library_path())
    EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
except Exception as e:
    logger.debug(f"Failed to configure espeakng library paths: {e}")


_DEFAULT_VITS_NOISE_SCALE: float = 0.333
_DEFAULT_VITS_NOISE_W: float = 0.333


@dataclass(frozen=True)
class _PreparedUtterance:
    """Synthesized (or SAPI5-deferred) speech item ready for playback."""

    generation: int
    text: str
    voice_id: str
    rate: int
    volume: int
    synth: tuple[NDArray[np.int16], int] | None
    synth_ms: float


class TTSEngine:
    def __init__(
        self,
        config: dict[str, Any],
        voice_manager: VoiceManager | None = None,
    ) -> None:
        self.config = config
        self.voice_manager = voice_manager or VoiceManager()
        self.last_spoken_text = ""
        self.last_spoken_time = 0.0
        self.last_enqueued_time = 0.0
        self.is_speaking = False
        self._speech_queue: queue.Queue[tuple[int, str, str | None]] = queue.Queue()
        self._playback_queue: queue.Queue[_PreparedUtterance] = queue.Queue(maxsize=2)
        self._stop_tts = threading.Event()
        self._abort_current = threading.Event()
        self._preview_voice_override: str | None = None
        self._piper_cache: dict[str, Any] = {}
        self._cache_lock = threading.Lock()
        self._phonemize_lock = threading.Lock()
        self._warmup_lock = threading.Lock()
        self._warming_up = False
        self._espeak_warmed = False
        self._speech_state_lock = threading.Lock()
        self._queue_generation: int = 0
        self._queued_count: int = 0
        self._prepared_count: int = 0
        self._active_utterance: bool = False
        self._active_playback: bool = False
        self._output_stream: Any = None
        self._output_stream_rate: int = 0
        self._synth_thread = threading.Thread(
            target=self._synth_worker, daemon=True, name="TTSSynthWorker"
        )
        self._tts_thread = threading.Thread(
            target=self._playback_worker, daemon=True, name="TTSPlaybackWorker"
        )
        self._synth_thread.start()
        self._tts_thread.start()

    @property
    def has_pending_speech(self) -> bool:
        """Returns True while any speech item is queued, synthesizing, or playing."""
        with self._speech_state_lock:
            return (
                self.is_speaking
                or self._active_utterance
                or self._active_playback
                or self._queued_count > 0
                or self._prepared_count > 0
            )

    def evict_cached_models(self, model_key: str | None = None) -> None:
        """Releases cached ONNX sessions so model files can be safely deleted on Windows."""
        with self._cache_lock:
            if model_key is None:
                self._piper_cache.clear()
            else:
                self._piper_cache.pop(model_key, None)
        gc.collect()

    def _get_or_load_piper(self, model_key: str, onnx_path: str, json_path: str) -> Any:
        """Loads and caches a Piper ONNX session (keeping at most 1 session in RAM)."""
        with self._cache_lock:
            cached = self._piper_cache.get(model_key)
            if cached is not None:
                return cached

        t0 = time.perf_counter()
        instance = Piper(model_path=onnx_path, config_path=json_path)
        load_ms = (time.perf_counter() - t0) * 1000.0

        with self._cache_lock:
            cached = self._piper_cache.get(model_key)
            if cached is not None:
                return cached
            # Evict inactive ONNX sessions from RAM while leaving files on disk intact
            if self._piper_cache:
                self._piper_cache.clear()
                gc.collect()
            logger.info(f"Loaded Piper ONNX model '{model_key}' in {load_ms:.0f}ms.")
            self._piper_cache[model_key] = instance
            return instance

    @staticmethod
    def trim_pcm_silence(
        pcm_int16: NDArray[np.int16],
        sample_rate: int,
        threshold: int = 120,
        margin_ms: float = 25.0,
        tail_margin_ms: float | None = None,
    ) -> NDArray[np.int16]:
        """Trims leading/trailing silence from synthesized PCM while keeping safety margins."""
        if pcm_int16.size == 0 or sample_rate <= 0:
            return pcm_int16

        active_indices = np.flatnonzero(np.abs(pcm_int16.astype(np.int32)) > threshold)
        if active_indices.size == 0:
            return pcm_int16

        lead_samples = max(0, int(round((margin_ms / 1000.0) * sample_rate)))
        effective_tail_ms = margin_ms if tail_margin_ms is None else tail_margin_ms
        tail_samples = max(0, int(round((effective_tail_ms / 1000.0) * sample_rate)))
        start = max(0, int(active_indices[0]) - lead_samples)
        end = min(pcm_int16.size, int(active_indices[-1]) + 1 + tail_samples)
        return pcm_int16[start:end]

    @staticmethod
    def _normalize_phoneme_punctuation(
        phonemes_str: str, substitute: str | None
    ) -> str:
        """Replaces sentence-ending punctuation with a clean-decay token for unstable checkpoints."""
        cleaned = phonemes_str.strip()
        if not substitute or not cleaned:
            return cleaned
        normalized = re.sub(r"[.!?…]+", substitute, cleaned)
        if not normalized.endswith((substitute, ",", ";")):
            normalized = f"{normalized}{substitute}"
        return normalized

    @staticmethod
    def strip_leading_carrier(
        pcm_int16: NDArray[np.int16],
        sample_rate: int,
        length_scale: float = 1.0,
    ) -> NDArray[np.int16] | None:
        """Strips a prepended warm-up carrier word by locating the post-carrier silence valley.

        Returns the sliced PCM starting right before the real utterance, or None if no
        reliable silence boundary is found (signaling caller to synthesize without carrier).
        """
        if pcm_int16.size == 0 or sample_rate <= 0:
            return None

        step = max(1, int(round(sample_rate * 0.01)))  # 10ms frames
        n_frames = pcm_int16.size // step
        if n_frames < 20:
            return None

        trimmed_len = n_frames * step
        frames = np.abs(
            pcm_int16[:trimmed_len].reshape(n_frames, step).astype(np.int32)
        )
        env = frames.max(axis=1)

        loud_frames = np.flatnonzero(env > 3000)
        if loud_frames.size == 0:
            return None

        scale = max(0.55, float(length_scale))
        first_loud = int(loud_frames[0])
        # Skip carrier internal vowel/consonant dip (~150ms * scale)
        start_search = first_loud + int(round(15 * scale))
        max_cut = min(n_frames - 8, first_loud + int(round(105 * scale)))
        if start_search >= max_cut:
            return None

        quiet_run = 0
        valley_start = -1
        for f in range(start_search, max_cut):
            if int(env[f]) < 300:
                if quiet_run == 0:
                    valley_start = f
                quiet_run += 1
            else:
                if quiet_run >= 3:
                    cut_frame = max(valley_start, f - 2)
                    return pcm_int16[cut_frame * step :]
                quiet_run = 0

        return None

    @staticmethod
    def _run_piper_inference(
        piper: Any,
        phonemes_str: str,
        length_scale: float,
        noise_scale: float,
        noise_w: float,
    ) -> tuple[NDArray[np.float32], int]:
        """Runs Piper ONNX inference using the official [BOS, PAD, ..., EOS] token sequence."""
        pmap = getattr(piper, "phoneme_id_map", None)
        if (
            isinstance(pmap, dict)
            and "^" in pmap
            and "_" in pmap
            and "$" in pmap
            and hasattr(piper, "_create_input")
            and hasattr(piper, "sess")
        ):
            ids: list[int] = list(pmap["^"])
            ids.extend(pmap["_"])
            for ch in phonemes_str:
                if ch in pmap:
                    ids.extend(pmap[ch])
                    ids.extend(pmap["_"])
            ids.extend(pmap["$"])
            inputs = piper._create_input(
                ids=ids,
                length_scale=length_scale,
                noise_w=noise_w,
                noise_scale=noise_scale,
                sid=0,
            )
            raw_samples = piper.sess.run(None, inputs)[0].squeeze((0, 1)).squeeze()
            return np.asarray(raw_samples, dtype=np.float32), int(piper.sample_rate)

        samples, sample_rate = piper.create(
            phonemes_str,
            is_phonemes=True,
            length_scale=length_scale,
            noise_scale=noise_scale,
            noise_w=noise_w,
        )
        return np.asarray(samples, dtype=np.float32), int(sample_rate)

    def _warm_espeak_if_needed(self, espeak_voice: str = "pt-br") -> None:
        """Initializes the espeak-ng native library once to avoid first-utterance cold delay."""
        if self._espeak_warmed:
            return
        with self._phonemize_lock:
            if self._espeak_warmed:
                return
            try:
                phonemize(
                    "a",
                    language=espeak_voice,
                    backend="espeak",
                    preserve_punctuation=True,
                    with_stress=True,
                )
                self._espeak_warmed = True
            except Exception as e:
                logger.debug(f"Failed to pre-warm espeak-ng phonemizer: {e}")

    def _prewarm_active_voice_if_configured(self) -> None:
        """Preloads the active neural TTS model on startup only when lazy loading is disabled."""
        if not isinstance(self.config, dict):
            return
        raw_rt = self.config.get("runtime")
        rt_conf = raw_rt if isinstance(raw_rt, dict) else {}
        raw_mem = rt_conf.get("memory_optimization")
        mem_opt = raw_mem if isinstance(raw_mem, dict) else {}
        if mem_opt.get("lazy_load_secondary_modules", True):
            return

        raw_tts = self.config.get("tts")
        tts_conf = raw_tts if isinstance(raw_tts, dict) else {}
        active_voice_id = str(tts_conf.get("active_voice_id", DEFAULT_VOICE_ID))
        preset = get_voice_preset(active_voice_id)
        if preset.provider != "piper_onnx" or preset.model_asset is None:
            return

        paths = self.voice_manager.get_model_paths(preset.voice_id)
        if paths is None:
            return
        onnx_path, json_path = paths
        try:
            piper = self._get_or_load_piper(
                preset.model_asset.model_key, str(onnx_path), str(json_path)
            )
            espeak_voice = (
                piper.config.get("espeak", {}).get("voice", "pt-br")
                if isinstance(getattr(piper, "config", None), dict)
                else "pt-br"
            )
            self._warm_espeak_if_needed(espeak_voice)
            logger.info(
                f"Pre-warmed neural TTS model '{preset.voice_id}' (performance profile)."
            )
        except Exception as e:
            logger.debug(
                f"Failed to pre-warm neural TTS model '{preset.voice_id}': {e}"
            )

    def warmup_async(self) -> None:
        """Just-in-time background warm-up of the active neural voice during LLM/network wait.

        Avoids idle RAM usage on boot while hiding ONNX + espeak-ng cold load (~4s)
        behind concurrent network requests.
        """
        if not isinstance(self.config, dict) or self._stop_tts.is_set():
            return

        raw_tts = self.config.get("tts")
        tts_conf = raw_tts if isinstance(raw_tts, dict) else {}
        active_voice_id = str(
            self._preview_voice_override
            or tts_conf.get("active_voice_id", DEFAULT_VOICE_ID)
        )
        preset = get_voice_preset(active_voice_id)
        if preset.provider != "piper_onnx" or preset.model_asset is None:
            return

        model_key = preset.model_asset.model_key
        with self._cache_lock:
            already_cached = model_key in self._piper_cache
        if already_cached and self._espeak_warmed:
            return

        paths = self.voice_manager.get_model_paths(preset.voice_id)
        if paths is None:
            return

        with self._warmup_lock:
            if self._warming_up:
                return
            self._warming_up = True

        onnx_path, json_path = paths

        def _run_warmup() -> None:
            t0 = time.perf_counter()
            try:
                piper = self._get_or_load_piper(
                    model_key, str(onnx_path), str(json_path)
                )
                espeak_voice = (
                    piper.config.get("espeak", {}).get("voice", "pt-br")
                    if isinstance(getattr(piper, "config", None), dict)
                    else "pt-br"
                )
                self._warm_espeak_if_needed(espeak_voice)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                logger.info(
                    f"JIT warmed neural TTS voice '{preset.voice_id}' in {elapsed_ms:.0f}ms."
                )
            except Exception as e:
                logger.debug(
                    f"JIT warm-up skipped for neural TTS voice '{preset.voice_id}': {e}"
                )
            finally:
                with self._warmup_lock:
                    self._warming_up = False

        threading.Thread(target=_run_warmup, daemon=True, name="TTSVoiceWarmup").start()

    @staticmethod
    def rate_to_length_scale(rate: int, base_scale: float = 1.0) -> float:
        """Converts SAPI5-style rate (-10 to +10) into Piper VITS length_scale."""
        clamped_rate = max(-10, min(10, int(rate)))
        scale = float(base_scale) * (1.0 - (0.04 * clamped_rate))
        return float(max(0.55, min(1.65, scale)))

    def _synthesize_neural(
        self, text: str, voice_id: str, rate: int, volume: int
    ) -> tuple[NDArray[np.int16], int] | None:
        """Synthesizes speech using Piper ONNX and applies the preset DSP profile."""
        preset = get_voice_preset(voice_id)
        if preset.provider != "piper_onnx" or preset.model_asset is None:
            return None

        paths = self.voice_manager.get_model_paths(preset.voice_id)
        if paths is None:
            return None

        onnx_path, json_path = paths
        piper = self._get_or_load_piper(
            preset.model_asset.model_key, str(onnx_path), str(json_path)
        )

        espeak_voice = (
            piper.config.get("espeak", {}).get("voice", "pt-br")
            if isinstance(piper.config, dict)
            else "pt-br"
        )
        with self._phonemize_lock:
            phonemes = phonemize(
                text,
                language=espeak_voice,
                backend="espeak",
                preserve_punctuation=True,
                with_stress=True,
            )
            self._espeak_warmed = True
        phonemes_str = str(phonemes).strip() if phonemes else ""
        if not phonemes_str:
            return None
        phonemes_str = self._normalize_phoneme_punctuation(
            phonemes_str, preset.period_phoneme_substitute
        )

        base_length_scale = float(
            piper.config.get("inference", {}).get("length_scale", 1.0)
        )
        length_scale = self.rate_to_length_scale(rate, base_length_scale)
        if len(phonemes_str) <= 8 and rate <= 0:
            length_scale = max(length_scale, base_length_scale * 1.04)

        noise_scale = (
            float(preset.noise_scale)
            if preset.noise_scale is not None
            else _DEFAULT_VITS_NOISE_SCALE
        )
        noise_w = (
            float(preset.noise_w)
            if preset.noise_w is not None
            else _DEFAULT_VITS_NOISE_W
        )

        carrier = preset.leading_carrier_phonemes
        if carrier:
            samples, sample_rate = self._run_piper_inference(
                piper,
                f"{carrier} {phonemes_str}",
                length_scale=length_scale,
                noise_scale=noise_scale,
                noise_w=noise_w,
            )
            processed = apply_voice_dsp(samples, sample_rate, preset.dsp_profile)
            carrier_pcm = np.clip(processed * 32767.0, -32768, 32767).astype(np.int16)
            stripped_pcm = self.strip_leading_carrier(
                carrier_pcm, sample_rate, length_scale=length_scale
            )
            if stripped_pcm is not None:
                unscaled_pcm = stripped_pcm
            else:
                samples, sample_rate = self._run_piper_inference(
                    piper,
                    phonemes_str,
                    length_scale=length_scale,
                    noise_scale=noise_scale,
                    noise_w=noise_w,
                )
                processed = apply_voice_dsp(samples, sample_rate, preset.dsp_profile)
                unscaled_pcm = np.clip(processed * 32767.0, -32768, 32767).astype(
                    np.int16
                )
        else:
            samples, sample_rate = self._run_piper_inference(
                piper,
                phonemes_str,
                length_scale=length_scale,
                noise_scale=noise_scale,
                noise_w=noise_w,
            )
            processed = apply_voice_dsp(samples, sample_rate, preset.dsp_profile)
            unscaled_pcm = np.clip(processed * 32767.0, -32768, 32767).astype(np.int16)

        trimmed_pcm = self.trim_pcm_silence(
            unscaled_pcm,
            int(sample_rate),
            threshold=120,
            margin_ms=40.0,
            tail_margin_ms=110.0,
        )

        vol_factor = max(0.0, min(1.0, float(volume) / 100.0))
        if vol_factor < 1.0:
            pcm_int16 = np.clip(
                trimmed_pcm.astype(np.float32) * vol_factor, -32768, 32767
            ).astype(np.int16)
        else:
            pcm_int16 = trimmed_pcm
        return pcm_int16, int(sample_rate)

    def _close_output_stream(self) -> None:
        """Safely stops and closes the cached PyAudio output stream if open."""
        stream = self._output_stream
        self._output_stream = None
        self._output_stream_rate = 0
        if stream is not None:
            try:
                close_pyaudio_stream(stream)
            except Exception as e:
                logger.debug(f"Failed to close cached PyAudio output stream: {e}")

    def _play_pcm_int16(
        self,
        pcm_int16: NDArray[np.int16],
        sample_rate: int,
        pa: Any = None,
        drain: bool = True,
    ) -> None:
        """Plays 16-bit mono PCM audio with chunked interruption support and stream reuse."""
        if pcm_int16.size == 0:
            return

        # Lead with silence (longer on cold stream open so Windows/Bluetooth audio
        # hardware finishes waking up before the first syllable) and smooth fades,
        # plus trailing drain silence to avoid clipped endings.
        is_cold_stream = (
            pa is None
            or self._output_stream is None
            or self._output_stream_rate != sample_rate
        )
        padded_pcm = pcm_int16.copy()
        fade_samples = min(padded_pcm.size, max(1, int(sample_rate * 0.015)))
        if padded_pcm.size > fade_samples * 2:
            fade_in_samples = max(1, int(sample_rate * 0.008))
            fade_in = np.linspace(0.0, 1.0, fade_in_samples, dtype=np.float32)
            padded_pcm[:fade_in_samples] = (
                padded_pcm[:fade_in_samples].astype(np.float32) * fade_in
            ).astype(np.int16)
            fade_curve = np.linspace(1.0, 0.0, fade_samples, dtype=np.float32)
            padded_pcm[-fade_samples:] = (
                padded_pcm[-fade_samples:].astype(np.float32) * fade_curve
            ).astype(np.int16)
        lead_silence_sec = 0.14 if is_cold_stream else 0.04
        lead_silence = np.zeros(
            max(1, int(sample_rate * lead_silence_sec)), dtype=np.int16
        )
        tail_silence = np.zeros(max(1, int(sample_rate * 0.16)), dtype=np.int16)
        playback_pcm = np.concatenate([lead_silence, padded_pcm, tail_silence])

        owned_pa = False
        try:
            if pa is None:
                pa = create_pyaudio()
                owned_pa = True

            stream = None
            reusable = not owned_pa
            try:
                if reusable:
                    if (
                        self._output_stream is not None
                        and self._output_stream_rate != sample_rate
                    ):
                        self._close_output_stream()
                    if self._output_stream is None:
                        self._output_stream = open_pyaudio_stream(
                            pa,
                            format=pa.get_format_from_width(2),
                            channels=1,
                            rate=sample_rate,
                            output=True,
                        )
                        self._output_stream_rate = sample_rate
                    stream = self._output_stream
                else:
                    stream = open_pyaudio_stream(
                        pa,
                        format=pa.get_format_from_width(2),
                        channels=1,
                        rate=sample_rate,
                        output=True,
                    )

                chunk_samples = 2048
                total = playback_pcm.size
                idx = 0
                while (
                    idx < total
                    and not self._stop_tts.is_set()
                    and not self._abort_current.is_set()
                ):
                    sub = playback_pcm[idx : idx + chunk_samples]
                    stream.write(sub.tobytes())
                    idx += chunk_samples

                # Reusable streams skip stop_stream(), so wait for the OS output buffer
                # to finish draining at the end of a turn before clearing is_speaking.
                if (
                    drain
                    and reusable
                    and not self._stop_tts.is_set()
                    and not self._abort_current.is_set()
                ):
                    try:
                        latency = stream.get_output_latency()
                        if isinstance(latency, (int, float)) and latency > 0:
                            self._abort_current.wait(timeout=min(0.25, float(latency)))
                    except Exception:
                        pass
            except Exception:
                if reusable:
                    self._close_output_stream()
                raise
            finally:
                if not reusable and stream is not None:
                    try:
                        close_pyaudio_stream(stream)
                    except Exception:
                        pass
                elif reusable and (
                    self._abort_current.is_set() or self._stop_tts.is_set()
                ):
                    self._close_output_stream()
                if owned_pa and pa is not None:
                    terminate_pyaudio(pa)
        except Exception as e:
            if self._abort_current.is_set() or self._stop_tts.is_set():
                return
            logger.debug(f"PyAudio playback fallback to winsound: {e}")
            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(pcm_int16.tobytes())
            if not self._abort_current.is_set() and not self._stop_tts.is_set():
                winsound.PlaySound(wav_buf.getvalue(), winsound.SND_MEMORY)

    @staticmethod
    def _configure_sapi_voice(voice_obj: Any, voice_keyword: str) -> None:
        try:
            available_voices = voice_obj.GetVoices()
            selected_voice = None
            for i in range(available_voices.Count):
                v = available_voices.Item(i)
                desc = v.GetDescription()
                if voice_keyword in desc.lower():
                    selected_voice = v
            if selected_voice:
                voice_obj.Voice = selected_voice
            else:
                for i in range(available_voices.Count):
                    v = available_voices.Item(i)
                    desc = v.GetDescription().lower()
                    if DEFAULT_SAPI5_LANGS[0] in desc or DEFAULT_SAPI5_LANGS[1] in desc:
                        voice_obj.Voice = v
                        break
        except Exception as e:
            logger.debug(f"Default SAPI5 voice will be used: {e}")

    def _prepare_utterance(
        self,
        text: str,
        generation: int,
        voice_override: str | None = None,
    ) -> _PreparedUtterance:
        """Synthesizes neural PCM (if active voice is neural) and measures synthesis latency."""
        raw_tts = self.config.get("tts") if isinstance(self.config, dict) else {}
        tts_conf = raw_tts if isinstance(raw_tts, dict) else {}
        rate = int(tts_conf.get("rate", DEFAULT_TTS_RATE))
        volume = int(tts_conf.get("volume", DEFAULT_TTS_VOLUME))
        active_voice_id = str(
            voice_override
            or self._preview_voice_override
            or tts_conf.get("active_voice_id", DEFAULT_VOICE_ID)
        )

        synth: tuple[NDArray[np.int16], int] | None = None
        synth_ms = 0.0
        preset = get_voice_preset(active_voice_id)
        if preset.provider == "piper_onnx":
            t0 = time.perf_counter()
            try:
                synth = self._synthesize_neural(
                    text=text,
                    voice_id=preset.voice_id,
                    rate=rate,
                    volume=volume,
                )
            except Exception as e:
                logger.error(
                    f"Neural/DSP TTS synthesis error for '{active_voice_id}', falling back to SAPI5: {e}"
                )
            synth_ms = (time.perf_counter() - t0) * 1000.0

        return _PreparedUtterance(
            generation=generation,
            text=text,
            voice_id=active_voice_id,
            rate=rate,
            volume=volume,
            synth=synth,
            synth_ms=synth_ms,
        )

    def _has_more_queued_audio(self) -> bool:
        """Returns True if another sentence is already synthesized or waiting in the pipeline."""
        with self._speech_state_lock:
            return (
                self._prepared_count > 0
                or self._queued_count > 0
                or self._active_utterance
            )

    def _play_prepared_utterance(
        self,
        item: _PreparedUtterance,
        voice: Any,
        pa: Any,
        drain: bool = True,
    ) -> None:
        """Logs actual speech start with synthesis timing and plays prepared audio."""
        with self._speech_state_lock:
            if item.generation != self._queue_generation:
                return
            self._abort_current.clear()

        if self._stop_tts.is_set():
            return

        if item.synth is not None:
            logger.info(
                f"Jarvis is speaking ({item.voice_id}) [synth={item.synth_ms:.0f}ms]: '{item.text}'"
            )
        else:
            logger.info(f"Jarvis is speaking ({item.voice_id}): '{item.text}'")

        self.is_speaking = True
        try:
            if item.synth is not None:
                pcm_int16, sample_rate = item.synth
                self._play_pcm_int16(pcm_int16, sample_rate, pa=pa, drain=drain)
            else:
                if voice is None:
                    logger.warning(
                        "SAPI5 voice unavailable; skipping fallback speech item."
                    )
                    return
                voice.Rate = item.rate
                voice.Volume = item.volume
                voice.Speak(item.text, 1)
                while not self._stop_tts.is_set() and not self._abort_current.is_set():
                    if voice.WaitUntilDone(50):
                        break
                if self._abort_current.is_set() or self._stop_tts.is_set():
                    try:
                        voice.Speak("", 3)
                    except Exception:
                        pass
        finally:
            self.is_speaking = False

        self.last_spoken_time = time.time()

    def _synth_worker(self) -> None:
        """Producer thread: synthesizes upcoming sentences ahead of playback."""
        self._prewarm_active_voice_if_configured()

        while not self._stop_tts.is_set():
            try:
                raw_item = self._speech_queue.get(timeout=Timing.UI_STABILIZATION_LONG)
                if isinstance(raw_item, tuple):
                    item_generation, text, voice_override = raw_item
                else:
                    item_generation = None
                    text = str(raw_item)
                    voice_override = None

                with self._speech_state_lock:
                    self._queued_count = max(0, self._queued_count - 1)
                    generation = (
                        self._queue_generation
                        if item_generation is None
                        else item_generation
                    )
                    if generation != self._queue_generation:
                        self._speech_queue.task_done()
                        continue
                    self._active_utterance = True
                try:
                    item = self._prepare_utterance(
                        text, generation, voice_override=voice_override
                    )

                    enqueued = False
                    while not self._stop_tts.is_set():
                        with self._speech_state_lock:
                            if generation != self._queue_generation:
                                break
                            try:
                                self._playback_queue.put_nowait(item)
                                self._prepared_count += 1
                                enqueued = True
                                break
                            except queue.Full:
                                pass
                        self._stop_tts.wait(0.05)

                    if not enqueued:
                        logger.debug(
                            f"Discarded stale synthesized utterance: '{text[:40]}'"
                        )
                finally:
                    with self._speech_state_lock:
                        self._active_utterance = False
                        if self._queued_count == 0:
                            self._preview_voice_override = None
                    self._speech_queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                logger.error(f"TTS synth worker error: {e}")

        logger.info("TTS Synth worker thread finishing.")

    def _playback_worker(self) -> None:
        """Consumer thread: plays pre-synthesized utterances continuously without synth gaps."""
        pa = None
        voice = None
        co_initialized = False
        try:
            pythoncom.CoInitialize()
            co_initialized = True
            raw_tts_init = (
                self.config.get("tts") if isinstance(self.config, dict) else {}
            )
            tts_init = raw_tts_init if isinstance(raw_tts_init, dict) else {}
            voice_keyword = str(
                tts_init.get("voice_keyword", DEFAULT_SAPI5_VOICE)
                or DEFAULT_SAPI5_VOICE
            ).lower()
            try:
                voice = win32com.client.Dispatch("SAPI.SpVoice")
                self._configure_sapi_voice(voice, voice_keyword)
            except Exception as e:
                voice = None
                logger.warning(f"SAPI5 unavailable in TTS playback worker: {e}")

            while not self._stop_tts.is_set():
                try:
                    item = self._playback_queue.get(
                        timeout=Timing.UI_STABILIZATION_LONG
                    )
                    if pa is None and item.synth is not None:
                        try:
                            pa = create_pyaudio()
                        except Exception as e:
                            pa = None
                            logger.debug(
                                f"PyAudio unavailable in TTS playback worker: {e}"
                            )
                    with self._speech_state_lock:
                        self._prepared_count = max(0, self._prepared_count - 1)
                        self._active_playback = True
                    try:
                        should_drain = not self._has_more_queued_audio()
                        self._play_prepared_utterance(
                            item=item,
                            voice=voice,
                            pa=pa,
                            drain=should_drain,
                        )
                    finally:
                        with self._speech_state_lock:
                            self._active_playback = False
                            no_more_pending = (
                                self._queued_count == 0
                                and self._prepared_count == 0
                                and not self._active_utterance
                            )
                        self._playback_queue.task_done()
                        if no_more_pending:
                            self._preview_voice_override = None
                except queue.Empty:
                    if pa is not None and not self._has_more_queued_audio():
                        self._close_output_stream()
                        try:
                            terminate_pyaudio(pa)
                        except Exception:
                            pass
                        pa = None
                    continue
                except Exception as e:
                    self.is_speaking = False
                    logger.error(f"TTS playback worker error: {e}")
        except Exception as e:
            logger.error(f"Failed to initialize TTS playback worker: {e}")
        finally:
            self._close_output_stream()
            if pa is not None:
                try:
                    terminate_pyaudio(pa)
                except Exception:
                    pass
                pa = None
            voice = None
            if co_initialized:
                pythoncom.CoUninitialize()
            logger.info("TTS Playback worker thread finishing.")

    def _tts_worker(self) -> None:
        """Synchronous single-thread worker kept for direct unit-test invocation."""
        pa = None
        voice = None
        co_initialized = False
        try:
            pythoncom.CoInitialize()
            co_initialized = True
            raw_tts_init = (
                self.config.get("tts") if isinstance(self.config, dict) else {}
            )
            tts_init = raw_tts_init if isinstance(raw_tts_init, dict) else {}
            voice_keyword = str(
                tts_init.get("voice_keyword", DEFAULT_SAPI5_VOICE)
                or DEFAULT_SAPI5_VOICE
            ).lower()
            try:
                voice = win32com.client.Dispatch("SAPI.SpVoice")
                self._configure_sapi_voice(voice, voice_keyword)
            except Exception as e:
                voice = None
                logger.warning(f"SAPI5 unavailable in TTS worker: {e}")

            try:
                pa = create_pyaudio()
            except Exception as e:
                logger.debug(f"PyAudio unavailable in TTS worker: {e}")

            self._prewarm_active_voice_if_configured()

            while not self._stop_tts.is_set():
                try:
                    raw_item = self._speech_queue.get(
                        timeout=Timing.UI_STABILIZATION_LONG
                    )
                    if isinstance(raw_item, tuple):
                        item_generation, text, voice_override = raw_item
                    else:
                        item_generation = None
                        text = str(raw_item)
                        voice_override = None

                    with self._speech_state_lock:
                        self._queued_count = max(0, self._queued_count - 1)
                        generation = (
                            self._queue_generation
                            if item_generation is None
                            else item_generation
                        )
                        if generation != self._queue_generation:
                            self._speech_queue.task_done()
                            continue
                        self._active_utterance = True
                    try:
                        item = self._prepare_utterance(
                            text, generation, voice_override=voice_override
                        )
                        if (
                            not self._abort_current.is_set()
                            and not self._stop_tts.is_set()
                        ):
                            should_drain = self._speech_queue.empty()
                            self._play_prepared_utterance(
                                item=item,
                                voice=voice,
                                pa=pa,
                                drain=should_drain,
                            )
                    finally:
                        with self._speech_state_lock:
                            self._active_utterance = False
                        self._speech_queue.task_done()
                        if self._speech_queue.empty():
                            self._preview_voice_override = None
                except queue.Empty:
                    continue
                except Exception as e:
                    self.is_speaking = False
                    logger.error(f"TTS worker error: {e}")
        except Exception as e:
            logger.error(f"Failed to initialize TTS worker: {e}")
        finally:
            self._close_output_stream()
            if pa is not None:
                try:
                    terminate_pyaudio(pa)
                except Exception:
                    pass
                pa = None
            voice = None
            if co_initialized:
                pythoncom.CoUninitialize()
            logger.info("TTS Worker thread finishing.")

    @staticmethod
    def split_into_sentences(text: str) -> list[str]:
        """Splits multi-sentence text into clean speech chunks at punctuation boundaries."""
        clean = text.strip()
        if not clean:
            return []
        parts = re.split(r"(?<=[.!?\n])\s+", clean)
        return [p.strip() for p in parts if p.strip()]

    def clear_queue(self) -> None:
        """Empties pending speech and pre-synthesized playback items for immediate interruption."""
        with self._speech_state_lock:
            self._abort_current.set()
            self._preview_voice_override = None
            self._queue_generation += 1

            drained_speech = 0
            while not self._speech_queue.empty():
                try:
                    self._speech_queue.get_nowait()
                    self._speech_queue.task_done()
                    drained_speech += 1
                except (queue.Empty, ValueError):
                    break

            drained_prepared = 0
            while not self._playback_queue.empty():
                try:
                    self._playback_queue.get_nowait()
                    self._playback_queue.task_done()
                    drained_prepared += 1
                except (queue.Empty, ValueError):
                    break

            self._queued_count = max(0, self._queued_count - drained_speech)
            self._prepared_count = max(0, self._prepared_count - drained_prepared)

    def _enqueue_sentences(
        self, sentences: list[str], voice_override: str | None = None
    ) -> None:
        """Pushes prepared sentences onto the speech queue while tracking pending count."""
        with self._speech_state_lock:
            generation = self._queue_generation
            self._queued_count += len(sentences)
            for s in sentences:
                self._speech_queue.put((generation, s, voice_override))

    def speak_stream_chunk(self, text: str) -> None:
        """Enqueues a single streamed sentence immediately without duplicate debouncing."""
        clean = text.strip()
        if not clean:
            return
        self._preview_voice_override = None
        self.last_enqueued_time = time.time()
        self._enqueue_sentences([clean])

    def speak(self, text: str) -> None:
        now = time.time()
        raw_tts = self.config.get("tts") if isinstance(self.config, dict) else {}
        tts_conf = raw_tts if isinstance(raw_tts, dict) else {}
        cooldown = float(tts_conf.get("cooldown_seconds", 2.0) or 2.0)
        if text == self.last_spoken_text and (
            self.is_speaking
            or (now - self.last_spoken_time) < cooldown
            or (now - self.last_enqueued_time) < cooldown
        ):
            logger.debug(f"Skipping duplicate speech: {text}")
            return
        self._preview_voice_override = None
        self.last_spoken_text = text
        self.last_enqueued_time = now

        sentences = self.split_into_sentences(text)
        if not sentences:
            return

        self._enqueue_sentences(sentences)

    def speak_preview(self, text: str, voice_id: str | None = None) -> None:
        """Interrupts current speech and immediately speaks a sample using voice_id."""
        clean = text.strip()
        if not clean:
            return
        self.clear_queue()
        self._preview_voice_override = voice_id
        self.last_spoken_text = ""
        sentences = self.split_into_sentences(clean)
        if sentences:
            self._enqueue_sentences(sentences, voice_override=voice_id)

    def stop(self) -> None:
        self._abort_current.set()
        self._stop_tts.set()
        self._synth_thread.join(timeout=2.0)
        self._tts_thread.join(timeout=2.0)
