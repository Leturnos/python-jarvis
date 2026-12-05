from unittest.mock import ANY, MagicMock, patch

from core.audio.audio_engine import (
    get_audio_stream,
    load_wakeword_model,
    safe_reset_audio,
)


@patch("core.audio.audio_engine.pyaudio.PyAudio")
def test_get_audio_stream(mock_pyaudio):
    mock_pa_instance = MagicMock()
    mock_pyaudio.return_value = mock_pa_instance
    mock_stream = MagicMock()
    mock_pa_instance.open.return_value = mock_stream

    pa, stream = get_audio_stream()

    assert pa == mock_pa_instance
    assert stream == mock_stream
    mock_pa_instance.open.assert_called_once_with(
        rate=16000, channels=1, format=ANY, input=True, frames_per_buffer=1280
    )


@patch("core.audio.audio_engine.pyaudio.PyAudio")
def test_get_audio_stream_with_config(mock_pyaudio):
    mock_pa_instance = MagicMock()
    mock_pyaudio.return_value = mock_pa_instance
    mock_stream = MagicMock()
    mock_pa_instance.open.return_value = mock_stream

    custom_config = {"voice_activation": {"device_index": 3, "frames_per_buffer": 2048}}

    pa, stream = get_audio_stream(custom_config)

    assert pa == mock_pa_instance
    assert stream == mock_stream
    mock_pa_instance.open.assert_called_once_with(
        rate=16000,
        channels=1,
        format=ANY,
        input=True,
        frames_per_buffer=2048,
        input_device_index=3,
    )


@patch("core.audio.audio_engine.get_audio_stream")
def test_safe_reset_audio(mock_get_stream):
    mock_pa = MagicMock()
    mock_stream = MagicMock()

    mock_new_pa = MagicMock()
    mock_new_stream = MagicMock()
    mock_get_stream.return_value = (mock_new_pa, mock_new_stream)

    # Patch time.sleep to speed up tests
    with patch("core.audio.audio_engine.time.sleep"):
        new_pa, new_stream = safe_reset_audio(mock_pa, mock_stream)

    mock_stream.stop_stream.assert_called_once()
    mock_stream.close.assert_called_once()
    mock_pa.terminate.assert_called_once()
    assert new_pa == mock_new_pa
    assert new_stream == mock_new_stream


@patch("core.audio.audio_engine.pyaudio.PyAudio")
def test_safe_reset_audio_handles_none(mock_pyaudio):
    # If pa and stream are None
    with patch("core.audio.audio_engine.time.sleep"):
        with patch(
            "core.audio.audio_engine.get_audio_stream",
            return_value=(MagicMock(), MagicMock()),
        ):
            safe_reset_audio(None, None)
    # Should not raise exception


@patch("core.audio.audio_engine.openwakeword.get_pretrained_model_paths")
@patch("core.audio.audio_engine.Model")
def test_load_wakeword_model_with_config(mock_model_class, mock_get_paths):
    mock_get_paths.return_value = [
        "models/hey_jarvis.onnx",
        "models/custom_word.onnx",
    ]

    custom_config = {"voice_activation": {"wake_word": {"keyword": "custom_word"}}}

    # We patch glob to avoid reading actual filesystem models directory
    with patch("core.audio.audio_engine.glob.glob", return_value=[]):
        model, loaded_names = load_wakeword_model(custom_config)

    assert loaded_names == ["custom_word"]
    mock_model_class.assert_called_once_with(
        wakeword_model_paths=["models/custom_word.onnx"]
    )


def test_safe_reset_audio_terminates_pa_even_when_stop_stream_raises(monkeypatch):
    stream = MagicMock()
    stream.stop_stream.side_effect = OSError(-9999)
    pa = MagicMock()
    term_mock = MagicMock()
    monkeypatch.setattr("core.audio.audio_engine.terminate_pyaudio", term_mock)
    monkeypatch.setattr(
        "core.audio.audio_engine.try_open_audio_stream", lambda cfg=None: (None, None)
    )
    monkeypatch.setattr("core.audio.audio_engine.time.sleep", lambda _s: None)
    safe_reset_audio(pa, stream)
    stream.close.assert_called_once()
    term_mock.assert_called_once_with(pa)


def test_portaudio_lock_helpers_exist_and_delegate():
    from core.audio.portaudio_lock import (
        close_pyaudio_stream,
        enumerate_pyaudio_devices,
        open_pyaudio_stream,
    )

    pa = MagicMock()
    pa.get_device_count.return_value = 1
    pa.get_device_info_by_index.return_value = {"name": "Mic"}
    stream = MagicMock()
    pa.open.return_value = stream

    assert open_pyaudio_stream(pa, rate=16000) is stream
    assert enumerate_pyaudio_devices(pa) == [(0, {"name": "Mic"})]
    close_pyaudio_stream(stream)
    stream.stop_stream.assert_called_once()
    stream.close.assert_called_once()
