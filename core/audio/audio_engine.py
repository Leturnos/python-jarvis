import ctypes
import ctypes.wintypes
import glob
import os
import sys
import time
from typing import Any

import numpy as np
import openwakeword
import pyaudio
from openwakeword.model import Model

from core.audio.portaudio_lock import (
    create_pyaudio,
    enumerate_pyaudio_devices,
    open_pyaudio_stream,
    terminate_pyaudio,
)
from core.infra.config import config as global_config
from core.infra.logger_config import logger
from core.shared.paths import get_app_root

IGNORED_DEVICE_PATTERNS = (
    "mapeador de som",
    "sound mapper",
    "driver de captura",
    "primary sound capture",
    "mixagem est",
    "stereo mix",
    "wave out",
    "what u hear",
    "steam streaming",
    "line in",
    "line input",
    "linha de entrada",
    "entrada (realtek",
)


def _clean_device_name(name: str) -> str:
    """Repairs encoding issues (e.g. CP1252 bytes interpreted as UTF-8) and strips whitespace."""
    if "Ã" in name:
        try:
            name = name.encode("cp1252").decode("utf-8")
        except Exception:
            pass
    return name.strip()


class _WAVEINCAPSW(ctypes.Structure):
    """Win32 WAVEINCAPSW struct for fast read-only live input device queries."""

    _fields_ = [
        ("wMid", ctypes.wintypes.WORD),
        ("wPid", ctypes.wintypes.WORD),
        ("vDriverVersion", ctypes.wintypes.UINT),
        ("szPname", ctypes.wintypes.WCHAR * 32),
        ("dwFormats", ctypes.wintypes.DWORD),
        ("wChannels", ctypes.wintypes.WORD),
        ("wReserved1", ctypes.wintypes.WORD),
    ]


def get_live_wavein_devices() -> tuple[str, ...]:
    """Queries live Windows MME capture devices without re-initializing PortAudio.

    Index 0 corresponds to the current Windows default recording device.
    Returns an empty tuple on non-Windows platforms or if no capture devices exist.
    """
    if sys.platform != "win32":
        return ()
    try:
        winmm = ctypes.windll.winmm
        count = int(winmm.waveInGetNumDevs())
        if count <= 0:
            return ()
        devices: list[str] = []
        for i in range(count):
            caps = _WAVEINCAPSW()
            if winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                name = _clean_device_name(str(caps.szPname))
                if name:
                    devices.append(name)
        return tuple(devices)
    except Exception:
        return ()


def get_active_input_device_name(
    pa: Any, config: dict[str, Any] | None = None
) -> str | None:
    """Returns the cleaned name of the active/configured input device, or None."""
    if pa is None:
        return None
    if config is None:
        config = global_config
    try:
        device_index = config.get("voice_activation", {}).get("device_index")
        if device_index is not None:
            info = pa.get_device_info_by_index(int(device_index))
        else:
            info = pa.get_default_input_device_info()
        name = _clean_device_name(str(info.get("name", "")))
        return name or None
    except Exception:
        return None


def get_input_devices() -> list[tuple[int, str]]:
    """Discovers available audio input devices (microphones) on the system.

    Filters out virtual loopbacks (Stereo Mix), OS sound mappers, and duplicates
    across Host APIs (MME, DirectSound, WASAPI) to present a clean microphone list.

    Returns:
        list[tuple[int, str]]: List of (device_index, device_name) tuples.
    """
    devices: list[tuple[int, str]] = []
    seen_names: set[str] = set()
    pa = None
    try:
        pa = create_pyaudio()
        for i, info in enumerate_pyaudio_devices(pa):
            try:
                if int(info.get("maxInputChannels", 0)) > 0:
                    raw_name = str(info.get("name", ""))
                    name = _clean_device_name(raw_name)
                    if not name or name in ("Input ()", "Input"):
                        continue

                    name_lower = name.lower()
                    if any(pat in name_lower for pat in IGNORED_DEVICE_PATTERNS):
                        continue

                    # Deduplicate physical devices across host APIs (keeps first/MME index)
                    if name_lower not in seen_names:
                        seen_names.add(name_lower)
                        devices.append((i, name))
            except Exception as e:
                logger.debug(f"Error querying audio device {i}: {e}")
    except Exception as e:
        logger.warning(f"Error enumerating PyAudio input devices: {e}")
    finally:
        if pa is not None:
            try:
                terminate_pyaudio(pa)
            except Exception:
                pass
    return devices


def get_audio_stream(
    config: dict[str, Any] | None = None,
) -> tuple[pyaudio.PyAudio, pyaudio.Stream]:
    """Initializes and returns the PyAudio stream."""
    if config is None:
        config = global_config

    voice_act = config.get("voice_activation", {})
    device_index = voice_act.get("device_index")
    frames_per_buffer = voice_act.get("frames_per_buffer", 1280)

    pa = create_pyaudio()
    stream_kwargs = {
        "rate": 16000,
        "channels": 1,
        "format": pyaudio.paInt16,
        "input": True,
        "frames_per_buffer": frames_per_buffer,
    }
    if device_index is not None:
        stream_kwargs["input_device_index"] = int(device_index)

    try:
        stream = open_pyaudio_stream(pa, **stream_kwargs)
    except Exception as e:
        if device_index is not None:
            logger.warning(
                f"Failed to open audio stream on device_index={device_index} ({e}). "
                "Falling back to system default input device."
            )
            stream_kwargs.pop("input_device_index", None)
            try:
                stream = open_pyaudio_stream(pa, **stream_kwargs)
            except Exception:
                try:
                    terminate_pyaudio(pa)
                except Exception:
                    pass
                raise
        else:
            try:
                terminate_pyaudio(pa)
            except Exception:
                pass
            raise
    return pa, stream


def try_open_audio_stream(
    config: dict[str, Any] | None = None,
) -> tuple[pyaudio.PyAudio | None, pyaudio.Stream | None]:
    """Opens the PyAudio input stream without raising if no microphone is available."""
    try:
        return get_audio_stream(config)
    except Exception as e:
        logger.warning(
            f"Unable to open audio input stream ({e}). Continuing without microphone."
        )
        return None, None


def load_wakeword_model(
    config: dict[str, Any] | None = None,
) -> tuple[Model | None, list[str]]:
    """Loads openWakeWord models (defaults and custom from models/ folder)."""
    if config is None:
        config = global_config

    voice_act = config.get("voice_activation", {})
    wake_word_config = voice_act.get("wake_word", {})
    keyword = wake_word_config.get("keyword", "hey_jarvis")

    # Pre-trained paths from openwakeword package
    pretrained_paths = openwakeword.get_pretrained_model_paths()

    models_dir_cfg = config.get("paths", {}).get("models_dir", "models")
    models_dir = str(get_app_root() / models_dir_cfg)
    custom_paths = glob.glob(os.path.join(models_dir, "*.onnx"))

    selected_paths: list[str] = []
    loaded_names: list[str] = []

    # 1. Look for the keyword model in custom_paths first
    for p in custom_paths:
        if keyword in os.path.basename(p):
            selected_paths.append(p)
            loaded_names.append(keyword)
            break

    # 2. If not found in custom_paths, look in openwakeword pretrained_paths
    if not selected_paths:
        for p in pretrained_paths:
            if keyword in os.path.basename(p):
                selected_paths.append(p)
                loaded_names.append(keyword)
                break

    # 3. Load any other user-provided models from 'models/' directory for offline shortcuts
    for p in custom_paths:
        if p in selected_paths:
            continue
        name = os.path.splitext(os.path.basename(p))[0]
        if name not in loaded_names and keyword not in name:
            selected_paths.append(p)
            loaded_names.append(name)

    if not selected_paths:
        logger.error("No valid models found to load.")
        return None, []

    logger.info(f"Loading wakeword models: {loaded_names}")
    return Model(wakeword_model_paths=selected_paths), loaded_names


def safe_reset_audio(
    pa: pyaudio.PyAudio | None,
    stream: pyaudio.Stream | None,
    config: dict[str, Any] | None = None,
) -> tuple[pyaudio.PyAudio | None, pyaudio.Stream | None]:
    """Deep cleanup and re-initialization of the PyAudio engine."""
    logger.info("Performing hard reset of the audio engine...")
    if stream is not None:
        try:
            stream.stop_stream()
        except Exception as e:
            logger.error(f"Error stopping audio stream during cleanup: {e}")
        try:
            stream.close()
        except Exception as e:
            logger.error(f"Error closing audio stream during cleanup: {e}")
    if pa is not None:
        try:
            terminate_pyaudio(pa)
        except Exception as e:
            logger.error(f"Error terminating PyAudio during cleanup: {e}")

    time.sleep(1.0)  # Grace period for OS to release resources
    return try_open_audio_stream(config)


def record_command_audio(
    stream: pyaudio.Stream | None,
    max_seconds: int = 10,
    silence_duration: float = 1.5,
    silence_threshold: float = 15.0,
    stop_event: Any = None,
    volume_multiplier: float = 1.0,
) -> bytes:
    """Utility to record audio synchronously. Used by background threads (e.g. Security Dialog)."""
    if stream is None:
        logger.warning("Cannot record command audio: microphone stream is unavailable.")
        return b""
    logger.info("Recording command...")
    frames = []
    start_time = time.time()
    silence_start = None

    while time.time() - start_time < max_seconds:
        if stop_event and stop_event.is_set():
            logger.info("Stop event detected. Stopping recording.")
            break
        try:
            data = stream.read(1280, exception_on_overflow=False)
            pcm = np.frombuffer(data, dtype=np.int16)

            if volume_multiplier != 1.0:
                pcm = (pcm * volume_multiplier).clip(-32768, 32767).astype(np.int16)

            frames.append(pcm.tobytes())

            rms = np.sqrt(np.mean(pcm.astype(np.float32) ** 2))

            if rms < silence_threshold:
                if silence_start is None:
                    silence_start = time.time()
                elif time.time() - silence_start > silence_duration:
                    logger.info("Silence detected. Stopping recording.")
                    break
            else:
                silence_start = None
        except Exception as e:
            logger.error(f"Error recording audio: {e}")
            break

    return b"".join(frames)
