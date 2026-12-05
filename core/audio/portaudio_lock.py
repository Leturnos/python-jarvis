"""Thread-safe synchronization helpers for PortAudio initialization and teardown.

PortAudio's C functions Pa_Initialize() and Pa_Terminate() are not thread-safe on
Windows and can raise an Access Violation (0xC0000005) when invoked concurrently
from multiple threads (e.g., audio input stream setup and TTS worker startup).
"""

import threading
from typing import Any

import pyaudio

PORTAUDIO_LOCK = threading.RLock()


def create_pyaudio() -> pyaudio.PyAudio:
    """Instantiate pyaudio.PyAudio serialized under PORTAUDIO_LOCK."""
    with PORTAUDIO_LOCK:
        return pyaudio.PyAudio()


def terminate_pyaudio(pa: Any) -> None:
    """Terminate a PyAudio instance serialized under PORTAUDIO_LOCK."""
    if pa is None:
        return
    with PORTAUDIO_LOCK:
        pa.terminate()


def open_pyaudio_stream(pa: Any, **kwargs: Any) -> Any:
    """Open a PyAudio stream serialized under PORTAUDIO_LOCK."""
    with PORTAUDIO_LOCK:
        return pa.open(**kwargs)


def close_pyaudio_stream(stream: Any) -> None:
    """Stop and close a PyAudio stream serialized under PORTAUDIO_LOCK."""
    if stream is None:
        return
    with PORTAUDIO_LOCK:
        try:
            stream.stop_stream()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass


def enumerate_pyaudio_devices(pa: Any) -> list[tuple[int, dict[str, Any]]]:
    """Snapshot all PyAudio device descriptors under PORTAUDIO_LOCK."""
    if pa is None:
        return []
    devices: list[tuple[int, dict[str, Any]]] = []
    with PORTAUDIO_LOCK:
        count = pa.get_device_count()
        for idx in range(count):
            devices.append((idx, dict(pa.get_device_info_by_index(idx))))
    return devices
