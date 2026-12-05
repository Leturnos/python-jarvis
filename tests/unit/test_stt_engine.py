from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core.audio.stt_engine import STTEngine


def test_build_initial_prompt_caps_at_150_chars():
    engine = STTEngine.__new__(STTEngine)
    keywords = [
        "VS Code",
        "Warp",
        "Spotify",
        "Terminal",
        "Docker",
        "Python",
        "VeryLongKeywordThatExceedsTheLimitExtremelyLongNames1234567890",
    ] * 10
    prompt = engine.build_initial_prompt(keywords, max_chars=150)
    assert len(prompt) <= 150
    assert "VS Code" in prompt


@pytest.fixture
def mock_whisper():

    with patch("core.audio.stt_engine.WhisperModel") as mock:
        yield mock


def test_stt_transcription_success(mock_whisper):
    # Mock return value of model.transcribe
    mock_model_instance = mock_whisper.return_value

    # segments is an iterable of segment objects with a .text attribute
    segment_mock = MagicMock()
    segment_mock.text = "Olá mundo"
    mock_model_instance.transcribe.return_value = ([segment_mock], MagicMock())

    engine = STTEngine(model_size="tiny")
    try:
        # Dummy audio (1 second of silence at 16k)
        audio_bytes = np.zeros(16000, dtype=np.int16).tobytes()

        result = engine.transcribe(audio_bytes)

        assert result == "Olá mundo"
        mock_model_instance.transcribe.assert_called()
    finally:
        engine.unload()


def test_stt_transcription_empty_audio(mock_whisper):
    mock_model_instance = mock_whisper.return_value
    mock_model_instance.transcribe.return_value = ([], MagicMock())

    engine = STTEngine(model_size="tiny")
    try:
        result = engine.transcribe(b"")

        assert result == ""
    finally:
        engine.unload()


def test_stt_transcription_error(mock_whisper):
    mock_model_instance = mock_whisper.return_value
    mock_model_instance.transcribe.side_effect = Exception("Model crash")

    engine = STTEngine(model_size="tiny")
    try:
        with pytest.raises(Exception) as excinfo:
            engine.transcribe(b"some audio data")

        assert "STT processing failed" in str(excinfo.value)
    finally:
        engine.unload()


def test_stt_engine_initialization_with_config(mock_whisper):
    config_dict = {
        "stt": {
            "model_size": "base",
            "device": "cuda",
            "compute_type": "float16",
            "language": "en",
        }
    }
    engine = STTEngine(config_dict=config_dict)
    assert engine.model_size == "base"
    assert engine.device == "cuda"
    assert engine.compute_type == "float16"
    assert engine.language == "en"


def test_stt_engine_initialization_with_empty_config(mock_whisper):
    config_dict = {
        "stt": {"model_size": "", "device": "", "compute_type": "", "language": ""}
    }
    engine = STTEngine(config_dict=config_dict)
    assert engine.model_size == "tiny"
    assert engine.device == "cpu"
    assert engine.compute_type == "int8"
    assert engine.language == "pt"


def test_stt_engine_initialization_priority(mock_whisper):
    config_dict = {
        "stt": {
            "model_size": "large",
            "device": "cpu",
            "compute_type": "int8",
            "language": "pt",
        }
    }
    engine = STTEngine(model_size="medium", config_dict=config_dict)
    assert engine.model_size == "medium"


def test_stt_engine_lazy_loading(mock_whisper):
    config_dict = {
        "stt": {
            "model_size": "tiny",
            "device": "cpu",
            "compute_type": "int8",
            "lazy_load": True,
            "auto_unload_seconds": 180,
        }
    }
    engine = STTEngine(config_dict=config_dict)
    assert engine.model is None
    mock_whisper.assert_not_called()


def test_stt_engine_auto_unload_timer(mock_whisper):
    import time

    config_dict = {
        "stt": {
            "model_size": "tiny",
            "lazy_load": True,
            "auto_unload_seconds": 1,
        }
    }
    engine = STTEngine(config_dict=config_dict)
    try:
        engine.load()
        assert engine.model is not None
        engine._reset_unload_timer()
        time.sleep(1.2)
        assert engine.model is None
    finally:
        engine.unload()


def test_stt_engine_auto_unload_disabled_when_zero(mock_whisper):
    import time

    config_dict = {
        "stt": {
            "model_size": "tiny",
            "lazy_load": True,
            "auto_unload_seconds": 0,
        }
    }
    engine = STTEngine(config_dict=config_dict)
    try:
        engine.load()
        engine._reset_unload_timer()
        time.sleep(0.3)
        assert engine._unload_timer is None
        assert engine.model is not None
    finally:
        engine.unload()


def test_stt_transcription_with_vad_filter(mock_whisper):
    mock_model_instance = mock_whisper.return_value
    segment_mock = MagicMock()
    segment_mock.text = "Comando de voz"
    mock_model_instance.transcribe.return_value = ([segment_mock], MagicMock())

    config_dict = {
        "stt": {
            "vad_filter": True,
            "vad_min_silence_duration_ms": 400,
        }
    }
    engine = STTEngine(config_dict=config_dict)
    try:
        audio_bytes = np.zeros(16000, dtype=np.int16).tobytes()
        res = engine.transcribe(audio_bytes)
        assert res == "Comando de voz"

        called_kwargs = mock_model_instance.transcribe.call_args[1]
        assert called_kwargs.get("vad_filter") is True
        assert called_kwargs.get("vad_parameters") == {"min_silence_duration_ms": 400}
    finally:
        engine.unload()


def test_stt_engine_init_does_not_synchronously_load_whisper_when_lazy_false(
    monkeypatch,
):
    load_mock = MagicMock()
    monkeypatch.setattr(STTEngine, "load", load_mock)
    STTEngine(config_dict={"stt": {"lazy_load": False}})
    load_mock.assert_not_called()


def test_stt_engine_transcribe_pins_model_against_unload_and_handles_odd_bytes(
    mock_whisper,
):
    import threading

    started = threading.Event()
    allow_finish = threading.Event()
    seg = MagicMock()
    seg.text = "olá"

    def slow_transcribe(_audio, **_kwargs):
        started.set()
        assert allow_finish.wait(timeout=2.0)
        return ([seg], MagicMock())

    mock_whisper.return_value.transcribe.side_effect = slow_transcribe
    engine = STTEngine(
        config_dict={"stt": {"lazy_load": True, "auto_unload_seconds": 0}}
    )
    engine.load()

    res_box: list[str] = []
    # Odd byte length (3 bytes) must not raise ValueError in np.frombuffer
    t = threading.Thread(
        target=lambda: res_box.append(engine.transcribe(b"\x01\x02\x03")),
        daemon=True,
    )
    t.start()
    assert started.wait(timeout=1.0)
    # Concurrent unload must NOT null out engine.model mid-transcription or wait forever
    unload_done = threading.Event()
    t_unload = threading.Thread(
        target=lambda: (engine.unload(), unload_done.set()),
        daemon=True,
    )
    t_unload.start()
    allow_finish.set()
    t.join(timeout=2.0)
    assert unload_done.wait(timeout=2.0)
    assert res_box == ["olá"]
