from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core.audio.audio_loop import AudioLoopManager


@pytest.fixture
def base_components():
    config = {
        "jarvis": {"volume_multiplier": 1.5},
        "voice_activation": {"thresholds": {"max_zero_rms_frames": 1}},
    }
    dispatcher = MagicMock()
    ui = MagicMock()
    pa = MagicMock()
    stream = MagicMock()
    return config, dispatcher, ui, pa, stream


def test_audio_loop_manager_read_frame_success(base_components):
    config, dispatcher, ui, pa, stream = base_components

    # Create fake 1280 sample PCM buffer
    fake_pcm = np.ones(1280, dtype=np.int16) * 10
    stream.read.return_value = fake_pcm.tobytes()

    manager = AudioLoopManager(config, dispatcher, ui, pa, stream)
    pcm, rms = manager.read_frame()

    # Verify mock read and calculations
    assert pcm is not None
    assert len(pcm) == 1280
    assert pcm[0] == 15  # 10 * 1.5 volume multiplier
    assert rms > 0.0
    stream.read.assert_called_once_with(1280, exception_on_overflow=False)


@patch("core.audio.audio_loop.safe_reset_audio")
def test_audio_loop_manager_read_frame_reset_on_error(mock_reset, base_components):
    config, dispatcher, ui, pa, stream = base_components
    stream.read.side_effect = Exception("Hardware disconnected")

    new_pa = MagicMock()
    new_stream = MagicMock()
    mock_reset.return_value = (new_pa, new_stream)

    stop_event = MagicMock()
    stop_event.is_set.return_value = False

    manager = AudioLoopManager(
        config, dispatcher, ui, pa, stream, stop_event=stop_event
    )
    pcm, rms = manager.read_frame()

    assert pcm is None
    assert rms == 0.0
    mock_reset.assert_called_once_with(pa, stream, config=config)
    assert manager.pa == new_pa
    assert manager.stream == new_stream
    assert dispatcher.audio_stream == new_stream


@patch("core.audio.audio_loop.safe_reset_audio")
def test_audio_loop_manager_self_healing_dead_silence(mock_reset, base_components):
    config, dispatcher, ui, pa, stream = base_components
    mock_reset.return_value = (pa, stream)

    manager = AudioLoopManager(config, dispatcher, ui, pa, stream)
    model = MagicMock()

    # Zero volume frames
    # First frame of zero (consecutive_zero_rms becomes 1, 1 > 1 is False)
    healing_triggered = manager.check_dead_silence(0.0, model)
    assert healing_triggered is False

    # Second frame of zero (consecutive_zero_rms becomes 2, 2 > 1 is True) -> triggers healing
    healing_triggered = manager.check_dead_silence(0.0, model)
    assert healing_triggered is True

    mock_reset.assert_called_once_with(pa, stream, config=config)
    model.reset.assert_called_once()
    assert manager.consecutive_zero_rms == 0


def test_audio_loop_manager_read_frame_error_with_stop_event(base_components):
    config, dispatcher, ui, pa, stream = base_components
    stream.read.side_effect = Exception("Hardware closed on shutdown")

    stop_event = MagicMock()
    stop_event.is_set.return_value = True

    manager = AudioLoopManager(
        config, dispatcher, ui, pa, stream, stop_event=stop_event
    )

    with patch("core.audio.audio_loop.safe_reset_audio") as mock_reset:
        pcm, rms = manager.read_frame()
        assert pcm is None
        assert rms == 0.0
        # Should not reset audio device if stop event is set
        mock_reset.assert_not_called()


def test_audio_loop_manager_cleanup_success(base_components):
    config, dispatcher, ui, pa, stream = base_components
    manager = AudioLoopManager(config, dispatcher, ui, pa, stream)

    manager.cleanup()

    stream.stop_stream.assert_called_once()
    stream.close.assert_called_once()
    pa.terminate.assert_called_once()


def test_audio_loop_manager_cleanup_exception_handling(base_components):
    config, dispatcher, ui, pa, stream = base_components
    stream.stop_stream.side_effect = Exception("PyAudio hardware lock")

    manager = AudioLoopManager(config, dispatcher, ui, pa, stream)

    # Should not raise exception
    try:
        manager.cleanup()
    except Exception as e:
        pytest.fail(f"cleanup raised an exception: {e}")


def test_audio_loop_manager_read_frame_no_volume_multiplier(base_components):
    config, dispatcher, ui, pa, stream = base_components
    config["jarvis"]["volume_multiplier"] = 1.0

    fake_pcm = np.ones(1280, dtype=np.int16) * 10
    stream.read.return_value = fake_pcm.tobytes()

    manager = AudioLoopManager(config, dispatcher, ui, pa, stream)
    pcm, rms = manager.read_frame()

    assert pcm is not None
    assert pcm[0] == 10  # multiplier 1.0, value is unchanged


def test_read_frame_survives_failed_reset(monkeypatch):
    stream = MagicMock()
    stream.read.side_effect = OSError("device lost")
    monkeypatch.setattr(
        "core.audio.audio_loop.safe_reset_audio", lambda *a, **k: (None, None)
    )
    monkeypatch.setattr("core.audio.audio_loop.time.sleep", lambda _s: None)
    ui = MagicMock()
    dispatcher = MagicMock()
    mgr = AudioLoopManager({}, dispatcher, ui, MagicMock(), stream)

    assert mgr.read_frame() == (None, 0.0)
    assert mgr.is_available is False
    assert dispatcher.audio_stream is None


def test_read_frame_reconnects_after_interval_when_stream_missing(monkeypatch):
    new_stream = MagicMock()
    new_stream.read.return_value = b"\x00\x01" * 1280
    calls: list[int] = []
    monkeypatch.setattr(
        "core.audio.audio_loop.try_open_audio_stream",
        lambda cfg: calls.append(1) or (MagicMock(), new_stream),
    )
    clock = iter([100.0, 101.0, 106.0, 106.0])
    monkeypatch.setattr("core.audio.audio_loop.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("core.audio.audio_loop.time.sleep", lambda _s: None)
    ui = MagicMock()
    dispatcher = MagicMock()
    mgr = AudioLoopManager({}, dispatcher, ui, None, None)
    mgr._last_reconnect_attempt = 100.0

    assert mgr.read_frame() == (None, 0.0)  # 1s elapsed: no attempt
    assert calls == []
    ui.update.assert_called_with(status="Microfone indisponível")

    pcm, rms = mgr.read_frame()  # 6s elapsed: attempt + success
    assert calls == [1]
    assert mgr.is_available is True
    assert dispatcher.audio_stream is new_stream
    assert pcm is not None
    assert rms > 0.0


def test_check_dead_silence_and_cleanup_noop_when_stream_none():
    mgr = AudioLoopManager({}, MagicMock(), MagicMock(), None, None)
    model = MagicMock()
    assert mgr.check_dead_silence(0.0, model) is False
    assert mgr.check_dead_silence(0.0, model) is False
    mgr.cleanup()  # Must not raise


def test_check_dead_silence_detects_windows_dither_no_signal_and_recovers(monkeypatch):
    monkeypatch.setattr(
        "core.audio.audio_loop.get_live_wavein_devices",
        lambda: ("Microphone (Camo)",),
    )
    monkeypatch.setattr(
        "core.audio.audio_loop.get_active_input_device_name",
        lambda _pa, _cfg: "Microphone (Camo)",
    )
    mock_reset = MagicMock()
    monkeypatch.setattr("core.audio.audio_loop.safe_reset_audio", mock_reset)

    cfg = {"voice_activation": {"thresholds": {"dead_signal_frames": 20}}}
    ui = MagicMock()
    notifier = MagicMock()
    mgr = AudioLoopManager(
        cfg, MagicMock(), ui, MagicMock(), MagicMock(), notifier=notifier
    )
    model = MagicMock()

    # Simulate Windows MME ±1 LSB resampler dither (rms ~ 0.48, max(|pcm|) == 1)
    dither_pcm = np.zeros(1280, dtype=np.int16)
    dither_pcm[::4] = -1
    dither_rms = float(np.sqrt(np.mean(dither_pcm.astype(np.float32) ** 2)))

    for _ in range(19):
        assert mgr.check_dead_silence(dither_rms, model, pcm=dither_pcm) is False
    assert mgr.is_signal_dead is False

    # 20th consecutive dither-only frame flags "Sem sinal do microfone" and notifies once
    assert mgr.check_dead_silence(dither_rms, model, pcm=dither_pcm) is False
    assert mgr.is_signal_dead is True
    ui.update.assert_called_with(status="Sem sinal do microfone")
    notifier.notify.assert_called_once()
    assert "Microphone (Camo)" in notifier.notify.call_args.kwargs["message"]

    # Additional dither frames must NOT spam notifications or reset PyAudio in a loop
    for _ in range(10):
        mgr.check_dead_silence(dither_rms, model, pcm=dither_pcm)
    assert notifier.notify.call_count == 1
    mock_reset.assert_not_called()

    # The very first real audio frame immediately clears dead-signal state
    live_pcm = np.full(1280, 60, dtype=np.int16)
    assert mgr.check_dead_silence(60.0, model, pcm=live_pcm) is False
    assert mgr.is_signal_dead is False
    ui.update.assert_called_with(status="Pronto")
    # Signal restoration also notifies the user near the Windows clock
    assert notifier.notify.call_count == 2
    assert "reconectado" in notifier.notify.call_args.kwargs["title"].lower()


def test_mid_session_mic_signal_loss_still_sends_desktop_notification(monkeypatch):
    monkeypatch.setattr(
        "core.audio.audio_loop.get_live_wavein_devices",
        lambda: ("Microfone (Realtek(R) Audio)",),
    )
    monkeypatch.setattr(
        "core.audio.audio_loop.get_active_input_device_name",
        lambda _pa, _cfg: "Microfone (Realtek(R) Audio)",
    )
    clock = iter([100.0, 105.0, 110.0, 115.0, 120.0])
    monkeypatch.setattr("core.audio.audio_loop.time.monotonic", lambda: next(clock))

    cfg = {"voice_activation": {"thresholds": {"dead_signal_frames": 10}}}
    ui = MagicMock()
    notifier = MagicMock()
    mgr = AudioLoopManager(
        cfg, MagicMock(), ui, MagicMock(), MagicMock(), notifier=notifier
    )
    model = MagicMock()

    # Mic was working normally first (sets _has_received_signal_on_stream = True)
    live_pcm = np.full(1280, 80, dtype=np.int16)
    mgr.check_dead_silence(80.0, model, pcm=live_pcm)
    assert mgr._has_received_signal_on_stream is True
    notifier.notify.assert_not_called()

    # Now user unplugs the mic mid-session -> continuous ±1 LSB dither (threshold = int(10 * 1.6) = 16)
    dither_pcm = np.zeros(1280, dtype=np.int16)
    dither_pcm[::4] = -1
    dither_rms = float(np.sqrt(np.mean(dither_pcm.astype(np.float32) ** 2)))
    for _ in range(16):
        mgr.check_dead_silence(dither_rms, model, pcm=dither_pcm)

    assert mgr.is_signal_dead is True
    ui.update.assert_called_with(status="Sem sinal do microfone")
    notifier.notify.assert_called_once()
    assert notifier.notify.call_args.kwargs["duration"] == 5
    assert notifier.notify.call_args.kwargs["level"] == "warning"


def test_read_frame_reopens_stream_when_windows_default_mic_changes(monkeypatch):
    live_state = {"devices": ("Microfone (Realtek(R) Audio)", "Microphone (Camo)")}
    monkeypatch.setattr(
        "core.audio.audio_loop.get_live_wavein_devices",
        lambda: live_state["devices"],
    )
    monkeypatch.setattr(
        "core.audio.audio_loop.get_active_input_device_name",
        lambda _pa, _cfg: live_state["devices"][0] if live_state["devices"] else None,
    )

    old_stream = MagicMock()
    new_stream = MagicMock()
    new_stream.read.return_value = (np.zeros(1280, dtype=np.int16)).tobytes()
    mock_reset = MagicMock(return_value=(MagicMock(), new_stream))
    monkeypatch.setattr("core.audio.audio_loop.safe_reset_audio", mock_reset)

    clock = iter([100.0, 102.5, 102.5])
    monkeypatch.setattr("core.audio.audio_loop.time.monotonic", lambda: next(clock))

    ui = MagicMock()
    dispatcher = MagicMock()
    mgr = AudioLoopManager({}, dispatcher, ui, MagicMock(), old_stream)
    mgr._has_received_signal_on_stream = True

    # Simulate headset mic unplugged -> Windows promotes Camo to default input
    live_state["devices"] = ("Microphone (Camo)",)
    pcm, _rms = mgr.read_frame()

    mock_reset.assert_called_once()
    assert mgr.stream is new_stream
    assert dispatcher.audio_stream is new_stream
    assert mgr.active_device_name == "Microphone (Camo)"
    assert mgr._has_received_signal_on_stream is False
    assert pcm is not None
