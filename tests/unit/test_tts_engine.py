from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from core.audio.tts_engine import TTSEngine


def test_tts_engine_lifecycle():
    config = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        assert engine.is_speaking is False
        engine.speak("Test speech")
        assert engine._speech_queue.get() == (0, "Test speech", None)
        engine.stop()
        assert engine._stop_tts.is_set()


def test_tts_engine_sentence_pipelining():
    config = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        multi = "Primeira frase. Segunda frase! Terceira frase?"
        engine.speak(multi)

        assert engine._speech_queue.get() == (0, "Primeira frase.", None)
        assert engine._speech_queue.get() == (0, "Segunda frase!", None)
        assert engine._speech_queue.get() == (0, "Terceira frase?", None)
        assert engine._speech_queue.empty()


def test_tts_engine_clear_queue():
    config = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        engine._preview_voice_override = "jarvis_mk3"
        engine.speak("Frase um. Frase dois.")
        assert not engine._speech_queue.empty()
        engine.clear_queue()
        assert engine._speech_queue.empty()
        assert engine._preview_voice_override is None


def test_tts_engine_evict_cached_models():
    config = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        engine._piper_cache["test_model"] = object()
        assert "test_model" in engine._piper_cache
        engine.evict_cached_models()
        assert len(engine._piper_cache) == 0


def test_tts_engine_debounce_duplicate_speech():
    config = {"tts": {"voice_keyword": "maria", "cooldown_seconds": 2.0}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        # First call enqueues
        engine.speak("Fala idêntica")
        assert engine._speech_queue.qsize() == 1

        # Second rapid consecutive call with same text is debounced
        engine.speak("Fala idêntica")
        assert engine._speech_queue.qsize() == 1

        # Call with different text is queued
        engine.speak("Outra fala")
        assert engine._speech_queue.qsize() == 2


def test_tts_engine_rate_to_length_scale_and_preview():
    config = {"tts": {"voice_keyword": "maria", "active_voice_id": "sapi5_default"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(config)
        # Positive rate speeds up speech (smaller length_scale)
        fast_scale = engine.rate_to_length_scale(5, base_scale=1.0)
        slow_scale = engine.rate_to_length_scale(-5, base_scale=1.0)
        assert fast_scale < 1.0 < slow_scale

        engine.speak("Frase antiga")
        engine.speak_preview("Teste de voz. Segunda parte!", voice_id="jarvis_mk3")
        assert engine._preview_voice_override == "jarvis_mk3"
        assert engine._speech_queue.get() == (1, "Teste de voz.", "jarvis_mk3")
        assert engine._speech_queue.get() == (1, "Segunda parte!", "jarvis_mk3")


def test_trim_pcm_silence_removes_outer_silence_with_margin():
    sample_rate = 1000  # 1 sample == 1 ms for simple boundary assertions
    lead = np.zeros(200, dtype=np.int16)
    speech = np.full(100, 3000, dtype=np.int16)
    tail = np.zeros(500, dtype=np.int16)
    pcm = np.concatenate([lead, speech, tail])

    trimmed = TTSEngine.trim_pcm_silence(
        pcm, sample_rate=sample_rate, threshold=250, margin_ms=25.0
    )
    # 100 active samples + 25 leading + 25 trailing = 150 samples
    assert trimmed.size == 150
    assert np.all(trimmed[:25] == 0)
    assert np.all(trimmed[25:125] == 3000)
    assert np.all(trimmed[125:] == 0)

    # All-silent input is returned untouched without crashing
    silent = np.zeros(100, dtype=np.int16)
    assert TTSEngine.trim_pcm_silence(silent, sample_rate=sample_rate).size == 100


def test_piper_cache_evicts_inactive_session_in_ram(tmp_path):
    onnx_a = tmp_path / "a.onnx"
    json_a = tmp_path / "a.onnx.json"
    onnx_b = tmp_path / "b.onnx"
    json_b = tmp_path / "b.onnx.json"
    for p in (onnx_a, json_a, onnx_b, json_b):
        p.write_bytes(b"dummy")

    config = {"tts": {"voice_keyword": "maria"}}
    with (
        patch("core.audio.tts_engine.threading.Thread"),
        patch("core.audio.tts_engine.Piper", side_effect=["sess_a", "sess_b"]),
    ):
        engine = TTSEngine(config)
        first = engine._get_or_load_piper("voice_a", str(onnx_a), str(json_a))
        assert first == "sess_a"
        assert list(engine._piper_cache.keys()) == ["voice_a"]

        second = engine._get_or_load_piper("voice_b", str(onnx_b), str(json_b))
        assert second == "sess_b"
        assert list(engine._piper_cache.keys()) == ["voice_b"]
        # Disk files for evicted RAM session must remain intact
        assert onnx_a.exists() and json_a.exists()
        assert onnx_b.exists() and json_b.exists()


def test_prewarm_active_voice_respects_lazy_load_profile():
    # Balanced profile (lazy_load_secondary_modules=True) must NOT prewarm on boot
    balanced_cfg = {
        "tts": {"active_voice_id": "jarvis_mk3"},
        "runtime": {"memory_optimization": {"lazy_load_secondary_modules": True}},
    }
    with (
        patch("core.audio.tts_engine.threading.Thread"),
        patch.object(TTSEngine, "_get_or_load_piper") as mock_load,
    ):
        engine = TTSEngine(balanced_cfg)
        engine._prewarm_active_voice_if_configured()
        mock_load.assert_not_called()

    # Performance profile (lazy_load_secondary_modules=False) DOES prewarm installed voice
    perf_cfg = {
        "tts": {"active_voice_id": "jarvis_mk3"},
        "runtime": {"memory_optimization": {"lazy_load_secondary_modules": False}},
    }
    with (
        patch("core.audio.tts_engine.threading.Thread"),
        patch.object(TTSEngine, "_get_or_load_piper") as mock_load,
    ):
        engine = TTSEngine(perf_cfg)
        engine.voice_manager = MagicMock()
        engine.voice_manager.get_model_paths.return_value = (
            Path("jarvis_mk3.onnx"),
            Path("jarvis_mk3.onnx.json"),
        )
        engine._prewarm_active_voice_if_configured()
        mock_load.assert_called_once_with(
            "jarvis_mk3", "jarvis_mk3.onnx", "jarvis_mk3.onnx.json"
        )


def test_tts_worker_sets_is_speaking_only_during_playback():
    cfg = {"tts": {"active_voice_id": "jarvis_mk3", "rate": 2, "volume": 100}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    observed_during_synth: list[bool] = []
    observed_during_play: list[bool] = []

    def fake_synth(**_kwargs):
        observed_during_synth.append(engine.is_speaking)
        return np.ones(100, dtype=np.int16), 22050

    def fake_play(*_args, **_kwargs):
        observed_during_play.append(engine.is_speaking)
        engine._stop_tts.set()

    engine.speak("Sim?")
    with (
        patch("core.audio.tts_engine.pythoncom.CoInitialize"),
        patch("core.audio.tts_engine.pythoncom.CoUninitialize"),
        patch("core.audio.tts_engine.win32com.client.Dispatch"),
        patch("core.audio.tts_engine.create_pyaudio", return_value=MagicMock()),
        patch("core.audio.tts_engine.terminate_pyaudio"),
        patch.object(engine, "_synthesize_neural", side_effect=fake_synth),
        patch.object(engine, "_play_pcm_int16", side_effect=fake_play),
    ):
        engine._tts_worker()

    assert observed_during_synth == [False]
    assert observed_during_play == [True]
    assert engine.is_speaking is False


def test_has_pending_speech_lifecycle_and_clear_queue():
    cfg = {"tts": {"active_voice_id": "jarvis_mk3", "rate": 2, "volume": 100}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    assert engine.has_pending_speech is False
    engine.speak("Frase um. Frase dois.")
    assert engine.has_pending_speech is True

    engine.clear_queue()
    assert engine.has_pending_speech is False

    observed_pending_in_synth: list[bool] = []

    def fake_synth(**_kwargs):
        observed_pending_in_synth.append(engine.has_pending_speech)
        return np.ones(100, dtype=np.int16), 22050

    def fake_play(*_args, **_kwargs):
        engine._stop_tts.set()

    engine._abort_current.clear()
    engine._stop_tts.clear()
    engine.speak("Sim?")
    assert engine.has_pending_speech is True
    with (
        patch("core.audio.tts_engine.pythoncom.CoInitialize"),
        patch("core.audio.tts_engine.pythoncom.CoUninitialize"),
        patch("core.audio.tts_engine.win32com.client.Dispatch"),
        patch("core.audio.tts_engine.create_pyaudio", return_value=MagicMock()),
        patch("core.audio.tts_engine.terminate_pyaudio"),
        patch.object(engine, "_synthesize_neural", side_effect=fake_synth),
        patch.object(engine, "_play_pcm_int16", side_effect=fake_play),
    ):
        engine._tts_worker()

    assert observed_pending_in_synth == [True]
    assert engine.has_pending_speech is False


def test_play_pcm_int16_stream_reuse_rate_change_and_fallback():
    cfg = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    pa = MagicMock()
    stream_22k = MagicMock()
    stream_22k.get_output_latency.return_value = 0.01
    stream_16k = MagicMock()
    stream_16k.get_output_latency.return_value = 0.01
    pa.open.side_effect = [stream_22k, stream_16k]

    pcm = np.full(100, 1000, dtype=np.int16)

    # 1. First call opens stream; second call at same rate reuses it without stop/close
    engine._play_pcm_int16(pcm, 22050, pa=pa)
    engine._play_pcm_int16(pcm, 22050, pa=pa)
    assert pa.open.call_count == 1
    assert stream_22k.write.call_count >= 2
    stream_22k.stop_stream.assert_not_called()
    stream_22k.get_output_latency.assert_called()

    # 2. Sample rate change closes previous stream and opens a new one
    engine._play_pcm_int16(pcm, 16000, pa=pa)
    assert pa.open.call_count == 2
    stream_22k.stop_stream.assert_called_once()
    stream_22k.close.assert_called_once()

    # 3. Write failure closes cached stream and triggers winsound fallback
    stream_16k.write.side_effect = OSError("audio device reset")
    with patch("core.audio.tts_engine.winsound.PlaySound") as mock_winsound:
        engine._play_pcm_int16(pcm, 16000, pa=pa)
    stream_16k.stop_stream.assert_called_once()
    stream_16k.close.assert_called_once()
    assert engine._output_stream is None
    mock_winsound.assert_called_once()


def test_synthesize_neural_short_phrase_length_scale():
    cfg = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    fake_piper = MagicMock()
    fake_piper.config = {
        "espeak": {"voice": "pt-br"},
        "inference": {"length_scale": 1.0},
    }
    fake_piper.phoneme_id_map = None
    fake_piper.create.return_value = (np.zeros(200, dtype=np.float32), 22050)

    with (
        patch.object(
            engine.voice_manager,
            "get_model_paths",
            return_value=(Path("jarvis_mk3.onnx"), Path("jarvis_mk3.onnx.json")),
        ),
        patch.object(engine, "_get_or_load_piper", return_value=fake_piper),
        patch("core.audio.tts_engine.phonemize", return_value="sˈĩ"),
        patch(
            "core.audio.tts_engine.apply_voice_dsp",
            side_effect=lambda s, _sr, _p: s,
        ),
    ):
        engine._synthesize_neural("Sim?", "jarvis_mk3", rate=2, volume=100)
        fast_scale = fake_piper.create.call_args.kwargs["length_scale"]
        assert fast_scale < 1.0

        engine._synthesize_neural("Sim?", "jarvis_mk3", rate=0, volume=100)
        default_scale = fake_piper.create.call_args.kwargs["length_scale"]
        assert default_scale == 1.04


def test_tts_worker_handles_null_runtime_and_tts_config():
    cfg = {"runtime": None, "tts": None}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    # Must not raise AttributeError when config keys are explicitly None
    engine._prewarm_active_voice_if_configured()

    engine._stop_tts.set()
    with (
        patch("core.audio.tts_engine.pythoncom.CoInitialize"),
        patch("core.audio.tts_engine.pythoncom.CoUninitialize"),
        patch("core.audio.tts_engine.win32com.client.Dispatch"),
        patch("core.audio.tts_engine.create_pyaudio", return_value=MagicMock()),
        patch("core.audio.tts_engine.terminate_pyaudio"),
    ):
        engine._tts_worker()


def test_warmup_async_loads_neural_voice_and_espeak_once():
    import threading

    cfg = {
        "tts": {"active_voice_id": "jarvis_mk3"},
        "runtime": {"memory_optimization": {"lazy_load_secondary_modules": True}},
    }
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    fake_piper = MagicMock()
    fake_piper.config = {"espeak": {"voice": "pt-br"}}
    done = threading.Event()

    def fake_load(model_key, onnx_path, json_path):
        engine._piper_cache[model_key] = fake_piper
        return fake_piper

    def fake_phonemize(*_args, **_kwargs):
        done.set()
        return "a"

    engine.voice_manager = MagicMock()
    engine.voice_manager.get_model_paths.return_value = (
        Path("jarvis_mk3.onnx"),
        Path("jarvis_mk3.onnx.json"),
    )

    with (
        patch.object(engine, "_get_or_load_piper", side_effect=fake_load) as mock_load,
        patch("core.audio.tts_engine.phonemize", side_effect=fake_phonemize) as mock_ph,
    ):
        engine.warmup_async()
        assert done.wait(timeout=2.0)
        # Wait briefly for warmup thread finally block to release _warming_up
        import time

        time.sleep(0.05)
        # Second call after cache + espeak warmed is a no-op
        engine.warmup_async()

    mock_load.assert_called_once_with(
        "jarvis_mk3", "jarvis_mk3.onnx", "jarvis_mk3.onnx.json"
    )
    mock_ph.assert_called_once()


def test_tts_pipeline_prefetches_next_sentence_and_discards_stale_generation():
    import threading

    cfg = {"tts": {"active_voice_id": "jarvis_mk3", "rate": 0, "volume": 100}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    synth_started_second = threading.Event()
    allow_play_first_finish = threading.Event()
    drain_flags: list[bool] = []
    played_texts: list[str] = []

    def fake_synth(*, text, **_kwargs):
        if text == "Segunda frase.":
            synth_started_second.set()
        return np.ones(100, dtype=np.int16), 22050

    def fake_play(pcm, sr, pa=None, drain=True):
        drain_flags.append(drain)
        if len(drain_flags) == 1:
            # Wait for synth thread to prefetch Sentence 2 while Sentence 1 is playing!
            assert synth_started_second.wait(timeout=2.0)
            allow_play_first_finish.set()
        else:
            engine._stop_tts.set()

    orig_play_prepared = engine._play_prepared_utterance

    def track_play(item, voice, pa, drain=True):
        played_texts.append(item.text)
        return orig_play_prepared(item, voice, pa, drain=drain)

    engine.speak_stream_chunk("Primeira frase.")
    engine.speak_stream_chunk("Segunda frase.")

    with (
        patch("core.audio.tts_engine.pythoncom.CoInitialize"),
        patch("core.audio.tts_engine.pythoncom.CoUninitialize"),
        patch("core.audio.tts_engine.win32com.client.Dispatch"),
        patch("core.audio.tts_engine.create_pyaudio", return_value=MagicMock()),
        patch("core.audio.tts_engine.terminate_pyaudio"),
        patch.object(engine, "_synthesize_neural", side_effect=fake_synth),
        patch.object(engine, "_play_pcm_int16", side_effect=fake_play),
        patch.object(engine, "_play_prepared_utterance", side_effect=track_play),
    ):
        t_synth = threading.Thread(target=engine._synth_worker, daemon=True)
        t_play = threading.Thread(target=engine._playback_worker, daemon=True)
        t_synth.start()
        t_play.start()
        t_play.join(timeout=3.0)
        engine._stop_tts.set()
        t_synth.join(timeout=3.0)

    assert allow_play_first_finish.is_set()
    assert played_texts == ["Primeira frase.", "Segunda frase."]
    # Sentence 1 skips output latency drain because Sentence 2 is already prefetched;
    # Sentence 2 drains because it ends the turn.
    assert drain_flags == [False, True]


def test_speak_stream_chunk_bypasses_duplicate_debounce_and_clear_queue_drops_prepared():
    from core.audio.tts_engine import _PreparedUtterance

    cfg = {"tts": {"voice_keyword": "maria", "cooldown_seconds": 5.0}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    engine.speak_stream_chunk("Sim.")
    engine.speak_stream_chunk("Sim.")
    assert engine._speech_queue.qsize() == 2

    # Inject a pre-synthesized item into _playback_queue and verify clear_queue drains both
    stale = _PreparedUtterance(
        generation=engine._queue_generation,
        text="Antiga.",
        voice_id="jarvis_mk3",
        rate=0,
        volume=100,
        synth=(np.ones(10, dtype=np.int16), 22050),
        synth_ms=10.0,
    )
    engine._playback_queue.put(stale)
    engine._prepared_count += 1
    prev_gen = engine._queue_generation

    engine.clear_queue()

    assert engine._queue_generation == prev_gen + 1
    assert engine._speech_queue.empty()
    assert engine._playback_queue.empty()
    assert engine.has_pending_speech is False


def test_sapi5_speak_aborts_promptly_on_clear_queue():
    from core.audio.tts_engine import _PreparedUtterance

    cfg = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    voice = MagicMock()
    waits = 0

    def fake_wait_until_done(_ms: int) -> bool:
        nonlocal waits
        waits += 1
        if waits >= 2:
            engine._abort_current.set()
        return False

    voice.WaitUntilDone.side_effect = fake_wait_until_done
    item = _PreparedUtterance(
        generation=engine._queue_generation,
        text="Frase longa para testar interrupção.",
        voice_id="sapi5_default",
        rate=2,
        volume=100,
        synth=None,
        synth_ms=0.0,
    )
    engine._play_prepared_utterance(item=item, voice=voice, pa=None, drain=True)
    voice.Speak.assert_any_call("Frase longa para testar interrupção.", 1)
    voice.Speak.assert_any_call("", 3)


def test_sapi5_dispatch_failure_does_not_kill_neural_playback_worker():
    import threading

    cfg = {"tts": {"active_voice_id": "jarvis_mk3"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    played: list[str] = []

    def fake_play(pcm, sr, pa=None, drain=True):
        played.append("ok")
        engine._stop_tts.set()

    from core.audio.tts_engine import _PreparedUtterance

    engine._playback_queue.put(
        _PreparedUtterance(
            generation=engine._queue_generation,
            text="Oi",
            voice_id="jarvis_mk3",
            rate=0,
            volume=100,
            synth=(np.ones(10, dtype=np.int16), 22050),
            synth_ms=1.0,
        )
    )
    engine._prepared_count = 1

    with (
        patch("core.audio.tts_engine.pythoncom.CoInitialize"),
        patch("core.audio.tts_engine.pythoncom.CoUninitialize"),
        patch(
            "core.audio.tts_engine.win32com.client.Dispatch",
            side_effect=RuntimeError("SAPI broken"),
        ),
        patch.object(engine, "_play_pcm_int16", side_effect=fake_play),
    ):
        t = threading.Thread(target=engine._playback_worker, daemon=True)
        t.start()
        t.join(timeout=2.0)

    assert played == ["ok"]
    assert engine.has_pending_speech is False


def test_piper_construction_runs_outside_cache_lock():
    cfg = {"tts": {"active_voice_id": "jarvis_mk3"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    lock_acquired_during_piper = []

    def fake_piper(**_kwargs):
        acquired = engine._cache_lock.acquire(blocking=False)
        lock_acquired_during_piper.append(acquired)
        if acquired:
            engine._cache_lock.release()
        return MagicMock()

    with patch("core.audio.tts_engine.Piper", side_effect=fake_piper):
        engine._get_or_load_piper("k1", "a.onnx", "a.onnx.json")

    assert lock_acquired_during_piper == [True]


def test_speech_queue_items_carry_generation_and_voice_override_tuple():
    cfg = {"tts": {"active_voice_id": "jarvis_mk3"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    engine.speak_preview("Teste", voice_id="friday_mk50")
    queued = engine._speech_queue.get_nowait()
    assert isinstance(queued, tuple)
    assert len(queued) == 3
    gen, text, voice_override = queued
    assert gen == engine._queue_generation
    assert text == "Teste"
    assert voice_override == "friday_mk50"


def test_trim_pcm_silence_supports_asymmetric_tail_margin_and_soft_threshold():
    sample_rate = 1000  # 1 sample == 1 ms
    lead = np.zeros(200, dtype=np.int16)
    speech = np.full(100, 3000, dtype=np.int16)
    quiet_ending = np.full(40, 160, dtype=np.int16)  # soft Portuguese final syllable
    tail = np.zeros(300, dtype=np.int16)
    pcm = np.concatenate([lead, speech, quiet_ending, tail])

    trimmed = TTSEngine.trim_pcm_silence(
        pcm,
        sample_rate=sample_rate,
        threshold=120,
        margin_ms=25.0,
        tail_margin_ms=110.0,
    )
    # 25 lead + 100 speech + 40 quiet_ending + 110 trailing = 275 samples
    assert trimmed.size == 275
    assert np.all(trimmed[:25] == 0)
    assert np.all(trimmed[125:165] == 160)
    assert np.all(trimmed[165:] == 0)

    # Default threshold (120) also retains amplitude-160 soft endings
    default_trimmed = TTSEngine.trim_pcm_silence(pcm, sample_rate=sample_rate)
    assert np.any(default_trimmed == 160)


def test_play_pcm_int16_uses_140ms_cold_lead_40ms_warm_lead_and_160ms_tail():
    cfg = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    pa = MagicMock()
    stream = MagicMock()
    stream.get_output_latency.return_value = 0.01
    pa.open.return_value = stream

    sample_rate = 1000
    pcm = np.full(100, 1000, dtype=np.int16)

    # First call (cold stream open): 140ms lead + 100ms speech + 160ms tail = 400 samples
    engine._play_pcm_int16(pcm, sample_rate, pa=pa)
    cold_bytes = b"".join(call.args[0] for call in stream.write.call_args_list)
    cold_samples = np.frombuffer(cold_bytes, dtype=np.int16)
    assert cold_samples.size == 400
    assert np.all(cold_samples[:140] == 0)
    assert np.all(cold_samples[-160:] == 0)

    # Second call (warm reused stream): 40ms lead + 100ms speech + 160ms tail = 300 samples
    stream.write.reset_mock()
    engine._play_pcm_int16(pcm, sample_rate, pa=pa)
    warm_bytes = b"".join(call.args[0] for call in stream.write.call_args_list)
    warm_samples = np.frombuffer(warm_bytes, dtype=np.int16)
    assert warm_samples.size == 300
    assert np.all(warm_samples[:40] == 0)
    assert np.all(warm_samples[-160:] == 0)


def test_strip_leading_carrier_slices_after_silence_valley_and_falls_back():
    sr = 1000  # 10 samples == 10ms frame
    lead = np.zeros(50, dtype=np.int16)
    carrier = np.full(350, 12000, dtype=np.int16)  # 50..400ms
    valley = np.zeros(80, dtype=np.int16)  # 400..480ms
    utterance = np.full(300, 9000, dtype=np.int16)  # 480..780ms
    pcm = np.concatenate([lead, carrier, valley, utterance])

    sliced = TTSEngine.strip_leading_carrier(pcm, sample_rate=sr, length_scale=1.0)
    assert sliced is not None
    # Cuts ~20ms before utterance onset (460ms), keeping 20ms valley + 300ms utterance = 320 samples
    assert sliced.size == 320
    assert np.all(sliced[:20] == 0)
    assert np.all(sliced[20:] == 9000)

    # Without a clean silence valley, returns None so caller falls back safely without leaking carrier
    continuous = np.full(700, 12000, dtype=np.int16)
    assert TTSEngine.strip_leading_carrier(continuous, sample_rate=sr) is None


def test_synthesize_neural_normalizes_all_sage_endings_and_uses_preset_noise():
    cfg = {"tts": {"voice_keyword": "maria"}}
    with patch("core.audio.tts_engine.threading.Thread"):
        engine = TTSEngine(cfg)

    # Waveform containing a carrier burst + silence valley + real utterance
    sr = 1000
    carrier_plus_utterance = np.concatenate(
        [
            np.zeros(50, dtype=np.float32),
            np.full(350, 0.5, dtype=np.float32),
            np.zeros(80, dtype=np.float32),
            np.full(100, 0.5, dtype=np.float32),
            np.full(40, 160.0 / 32767.0, dtype=np.float32),
            np.zeros(300, dtype=np.float32),
        ]
    )

    fake_piper = MagicMock()
    fake_piper.config = {
        "espeak": {"voice": "pt-br"},
        "inference": {"length_scale": 1.0, "noise_scale": 0.667, "noise_w": 0.8},
    }
    fake_piper.phoneme_id_map = None
    fake_piper.create.return_value = (carrier_plus_utterance, sr)

    cases = [
        ("prˈõtu!", "ɔkˈeɪ: prˈõtu,"),
        ("podɛɾˈia ʁepeˈtʃi, seɲˈoɾ?", "ɔkˈeɪ: podɛɾˈia ʁepeˈtʃi, seɲˈoɾ,"),
        ("awˈaɾdu...", "ɔkˈeɪ: awˈaɾdu,"),
        ("awˈaɾdu…", "ɔkˈeɪ: awˈaɾdu,"),
        ("kõkluˈidu", "ɔkˈeɪ: kõkluˈidu,"),
        ("ˈɔla, tˈudu bˈẽj.", "ɔkˈeɪ: ˈɔla, tˈudu bˈẽj,"),
        ("ˈɔla,", "ɔkˈeɪ: ˈɔla,"),
        ("ˈɔla;", "ɔkˈeɪ: ˈɔla;"),
        ("prˈõtu! ", "ɔkˈeɪ: prˈõtu,"),
    ]
    with (
        patch.object(
            engine.voice_manager,
            "get_model_paths",
            return_value=(Path("sage.onnx"), Path("sage.onnx.json")),
        ),
        patch.object(engine, "_get_or_load_piper", return_value=fake_piper),
        patch(
            "core.audio.tts_engine.apply_voice_dsp",
            side_effect=lambda s, _sr, _p: s,
        ),
    ):
        for raw_phonemes, expected_phonemes in cases:
            with patch("core.audio.tts_engine.phonemize", return_value=raw_phonemes):
                engine._synthesize_neural("texto", "piper_sage", rate=0, volume=100)
            call_args, call_kwargs = fake_piper.create.call_args
            assert call_args[0] == expected_phonemes
            assert call_kwargs["noise_scale"] == 0.333
            assert call_kwargs["noise_w"] == 0.333

        # Fallback safety: if carrier valley is not detected, re-synthesizes cleanly without carrier
        fake_piper.create.reset_mock()
        fake_piper.create.return_value = (np.full(500, 0.5, dtype=np.float32), sr)
        with patch("core.audio.tts_engine.phonemize", return_value="prˈõtu!"):
            engine._synthesize_neural("Pronto!", "piper_sage", rate=0, volume=100)
        assert fake_piper.create.call_count == 2
        assert fake_piper.create.call_args_list[0].args[0] == "ɔkˈeɪ: prˈõtu,"
        assert fake_piper.create.call_args_list[1].args[0] == "prˈõtu,"

        # Non-Sage voice keeps default 0.333/0.333, untouched punctuation, and no carrier
        fake_piper.create.reset_mock()
        fake_piper.create.return_value = (np.zeros(200, dtype=np.float32), 22050)
        with patch("core.audio.tts_engine.phonemize", return_value="prˈõtu!"):
            engine._synthesize_neural("Pronto!", "piper_faber", rate=0, volume=100)
        call_args, call_kwargs = fake_piper.create.call_args
        assert call_args[0] == "prˈõtu!"
        assert call_kwargs["noise_scale"] == 0.333
        assert call_kwargs["noise_w"] == 0.333

        # Direct ONNX fast-path: bind real Piper._create_input to verify official BOS+PAD
        # token sequence [1, 0, ..., 2], actual scales tensor [noise_scale, length_scale, noise_w],
        # carrier stripping, and end-to-end 40ms lead + 110ms tail margins.
        from piper_onnx import Piper

        fast_piper = MagicMock()
        fast_piper.config = {
            "espeak": {"voice": "pt-br"},
            "inference": {"length_scale": 1.0},
        }
        fast_piper.phoneme_id_map = {
            "^": [1],
            "_": [0],
            "$": [2],
            " ": [3],
            "ɔ": [100],
            "k": [23],
            "ˈ": [120],
            "e": [18],
            "ɪ": [74],
            ":": [11],
            ",": [8],
            "a": [14],
        }
        fast_piper.sample_rate = sr
        fast_piper.sess_inputs_names = []
        fast_piper._create_input = Piper._create_input.__get__(fast_piper, Piper)
        fast_piper.sess.run.return_value = [carrier_plus_utterance.reshape(1, 1, -1)]

        with (
            patch.object(engine, "_get_or_load_piper", return_value=fast_piper),
            patch("core.audio.tts_engine.phonemize", return_value="a!"),
        ):
            synth_result = engine._synthesize_neural(
                "A!", "piper_sage", rate=0, volume=100
            )
        assert synth_result is not None
        pcm_out, sr_out = synth_result
        assert sr_out == sr
        # Carrier stripped -> 20ms valley (clamped by 40ms lead) + 100ms speech + 40ms soft ending + 110ms tail = 270 samples
        assert pcm_out.size == 270

        sess_inputs = fast_piper.sess.run.call_args[0][1]
        # Official BOS+PAD + carrier 'ɔkˈeɪ: ' + 'a,' + EOS
        expected_ids = [
            1,
            0,
            100,
            0,
            23,
            0,
            120,
            0,
            18,
            0,
            74,
            0,
            11,
            0,
            3,
            0,
            14,
            0,
            8,
            0,
            2,
        ]
        assert sess_inputs["input"][0].tolist() == expected_ids
        assert np.allclose(sess_inputs["scales"], [0.333, 1.04, 0.333])
