from unittest.mock import MagicMock

from core.audio.audio_engine import (
    record_command_audio,
    safe_reset_audio,
    try_open_audio_stream,
)


def test_try_open_audio_stream_returns_none_when_no_device(monkeypatch):
    fake_pa = MagicMock()
    fake_pa.open.side_effect = OSError("No Default Input Device Available")
    terminated: list[MagicMock] = []
    monkeypatch.setattr("core.audio.audio_engine.create_pyaudio", lambda: fake_pa)
    monkeypatch.setattr(
        "core.audio.audio_engine.terminate_pyaudio",
        lambda pa: terminated.append(pa),
    )

    pa, stream = try_open_audio_stream({"voice_activation": {}})

    assert (pa, stream) == (None, None)
    assert terminated == [fake_pa]


def test_try_open_audio_stream_returns_none_when_create_pyaudio_fails(monkeypatch):
    monkeypatch.setattr(
        "core.audio.audio_engine.create_pyaudio",
        MagicMock(side_effect=OSError("PortAudio init failed")),
    )

    pa, stream = try_open_audio_stream({"voice_activation": {}})

    assert (pa, stream) == (None, None)


def test_safe_reset_audio_returns_none_tuple_when_reopen_fails(monkeypatch):
    old_pa = MagicMock()
    old_stream = MagicMock()
    monkeypatch.setattr("core.audio.audio_engine.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "core.audio.audio_engine.try_open_audio_stream",
        lambda cfg=None: (None, None),
    )

    pa, stream = safe_reset_audio(old_pa, old_stream)

    assert (pa, stream) == (None, None)
    old_stream.stop_stream.assert_called_once()
    old_stream.close.assert_called_once()


def test_record_command_audio_returns_empty_bytes_when_stream_is_none():
    assert record_command_audio(None) == b""  # type: ignore[arg-type]
