# Design Specification: v1.0.0 Release Readiness (Part 2B) — Runtime Concurrency, UI Performance, Audio & Tools Polish

**Date:** 2026-12-03  
**Status:** Proposed (v1.0.0 Part 2B — Stability & Polish)  
**Target:** `python-jarvis`  
**Builds on:** [`2026-12-03-v1-part2a-security-integrity-and-release-design.md`](./2026-12-03-v1-part2a-security-integrity-and-release-design.md)

---

## 1. Overview & Problem Statement

While **Part 2A** closes all critical security, data-corruption, updater, and release-packaging blockers, **Part 2B** resolves the runtime concurrency, UI performance, audio/STT/TTS/LLM reliability, and tools/media correctness defects uncovered in the pre-v1.0.0 audit:

1. **UI CPU Spin Loop, Invisible Voice HUD & Live Settings Wiring:**
   - `TwoColumnVoiceComboBox.paintEvent()` invokes `QPushButton.setText(self, "")` and `QPushButton.setText(self, saved_text)` on every paint, triggering an infinite ~1,200 Hz repaint/layout loop that pegs a CPU core whenever Settings → *Tela & Voz* is visible.
   - `VoiceOverlayHUD` sets QSS directly on a translucent top-level `QWidget` (before `setObjectName`), leaving its pill background/border invisible (`alpha=0`) and mutating child widgets at 12.5 Hz while hidden in `IDLE`.
   - Changing the Command Palette hotkey in `SettingsTab._save_shortcuts()` looks up `self.window().parent()`, which is always `None`, so the new shortcut never takes effect without restarting.
   - Switching LLM provider from the system tray calls `reload_config()` (`config.clear()` + `update()`), permanently detaching `ActivationManager`'s cached sub-dict references (`self.config`, `self.ptt_config`, `self.ww_config`) from live UI edits.
   - Onboarding lands on `Tela & Voz` instead of `IA & Ferramentas` (`"ai_keys"` / `pane_ai_keys`) and `app_controller.py` hardcodes `"gemini"` instead of `DEFAULT_PROVIDER`; `_is_physical_hotkey_pressed()` lacks AltGr disambiguation; `tray_icon.messageClicked` stays bound to update navigation permanently; `JarvisTrayAdapter` does not clear `mute_until` when unmuting/sleeping via Dashboard; `HistoryTab` cells are accidentally editable on double-click; `AudioCalibrationDialog` leaks widget/detached `QTimer.singleShot` callbacks and fails to restore `SLEEPING`/`SUSPENDED` states.
2. **Command Serialization, Lock-Free `StateManager` Callbacks & Step Execution Reliability:**
   - `StateManager.set_state()` invokes callbacks while holding a non-reentrant `threading.Lock()`, risking deadlock and stalling the Qt GUI thread during `stt_engine.unload()`.
   - `QtCommandPalette._run_command_action()` spawns ad-hoc threads racing `command_worker` over mutable `ActionDispatcher`/`StepExecutor` state, omits `pythoncom.CoUninitialize()`, leaves `last_input_text` stale for plugins, and unconditionally resets `SLEEPING`/`MUTED` back to `IDLE` in `finally`.
   - `command_worker` leaks stale `last_input_source` across commands, ignores `handle_plan()` return status, and fails to detect permanent auth/quota errors when `TechnicalError` is nested.
   - `StepExecutor` returns `True` when `OPEN_APP` fails (allowing subsequent `HOTKEY`/`TYPE_AND_ENTER` steps to type into unrelated foreground windows) and lacks `timeout`/`CREATE_NO_WINDOW` on `StepType.COMMAND`; `WindowManager.wait_for_window()` checks `executable_name` before `window_title_pattern`, captures unrelated global PIDs, and stalls 5 s on already-open apps (`code`, `explorer`, `Warp`).
3. **Activation & Controller State-Machine Defects:**
   - `ActivationManager` exposes `ptt_behavior="toggle"` in Settings, but `evaluate()` only implements `"hold"`, cutting off recording immediately on key release.
   - `is_ptt_active` can get wedged `True` across lock-screen/`SUSPENDED` transitions; `is_foreground_fullscreen()` checks primary monitor size only (missing fullscreen apps on smaller secondary monitors); `is_hotkey_pressed()` omits `space`/`F1`–`F12` in physical VK polling, falling back to `keyboard` hook.
   - `JarvisController` races `openwakeword.Model.reset()` against `predict()`, leaves `SecurityDialog` open for 45 s on lock-screen cancellation during `CONFIRMING_DRY_RUN`, runs ONNX wakeword inference even in `push_to_talk`/`disabled` modes, and emits untranslated English strings to the HUD (`MUTED`, `SLEEPING`, `Cooldown`, `Ignoring Audio`).
4. **Audio, PortAudio, STT & TTS Concurrency / Interruption Bugs:**
   - `TTSEngine._playback_worker` holds a process-lifetime `PyAudio()` handle that keeps PortAudio's global refcount > 0, preventing Windows USB mic hot-plug re-enumeration; `safe_reset_audio()` and `AudioLoopManager.cleanup()` place `stop_stream`/`close`/`terminate` inside one `try` block (leaking handles on unplug); `portaudio_lock.py` does not guard `open`/`close`/device enumeration across GUI, audio, and TTS threads.
   - `STTEngine` loads/downloads Whisper synchronously at module import time in the `performance` profile (before mutex/UI init) and races `transcribe()` against `unload()`.
   - Default SAPI5 TTS uses synchronous blocking `voice.Speak(text, 0)`, making barge-in interruption and clean shutdown impossible; a SAPI5 COM failure kills `_playback_worker` even for neural Piper voices and locks `has_pending_speech=True`; `TTSEngine` constructs `Piper(...)` while holding `_cache_lock` (stalling GUI `evict_cached_models()`) and retains `_output_stream` across device switches; `clear_queue()`, `_enqueue_sentences()`, and `_preview_voice_override` have thread-safety races; `AudioCueManager` plays the Windows default beep fallback on error, lacks thread-safe monotonic cooldown tracking, and never shuts down its executor on exit.
5. **LLM Agent GUI Lock, Error Propagation, Provider/Network Hardening & Cache Drop:**
   - `LLMAgent` holds `self._lock` across network I/O and streaming callbacks, freezing the Qt GUI thread whenever `reinit_provider()` runs on key save / provider switch.
   - `_execute_with_fallback()` iterates unconfigured fallback providers and raises `TechnicalError` without `from last_err`, while `process_instruction()` double-wraps it — breaking `worker.py`'s auth/quota speech feedback and causing 3x5 retry storms; `LiteLLMProvider` crashes on empty `choices` and returns `None` usage counts (breaking SQLite `api_usage.tokens_count`); `LLMAgent` skips `rate_limiter.check_quotas()` outside `process_instruction()`, uses brittle JSON extraction, and calls `plan_action_steps()` even for built-in system intents; `network.py` probes endpoints serially/wedges a 2-worker pool and uses a standalone logger.
   - `SQLiteLLMCache.set()` rejects all entries whose `type != "action"`, silently discarding every `media` and `tool_call` cache write, and `_normalize()` strips arithmetic/path punctuation (`+`, `*`, `/`).
6. **Tools & Media Runtime Bugs on Windows:**
   - `CalendarTool` calls `ZoneInfo("UTC")` without `tzdata` on Windows, silently shifting every UTC `.ics` event by the local UTC offset (+3 h in Brazil), and permits LLM `ics_url` overrides / DNS+redirect SSRF / unbounded reads.
   - `GitHubTool._gh_pr_status()` passes invalid `--json` fields (`currentBranch,createdBy,needsReview`) and always fails; `GitHubTool` and `ScopedGitTool` omit `CREATE_NO_WINDOW` (flashing black consoles in frozen `.exe`).
   - `WeatherTool`, `FinanceTool`, and `WebSearchTool` omit `context=get_ssl_context()` (`certifi`).
   - `CalculatorTool` allows `complex`/`NaN`/`Inf`/`bool` or huge-digit results crashing `json.dumps` and drops Portuguese accents/`°` in unit conversions; `DevPortTool` aborts on `AccessDenied` before fetching `proc.name()`, misses multi-PID port listeners, and does not block `os.getpid()`; `TimerTool` fails on `None`/stringified/infinite inputs, lacks active timer caps, and reads `tts_callback` unlocked; `ToolRegistry` counts failed dicts (`success=False`) as successes and logs unredacted sensitive parameters.
   - Media `NLPProcessor` false-matches short Portuguese stopwords (`a`, `do`, `da`, `com`) and ignores accents; `MediaResolver` executes OS media keys as a side effect leaving `steps=[]` (breaking replay); `SpotifyAutomator` double-scales High-DPI coordinates, truncates 64-bit `HDC` handles, and breaks on secondary monitors; `TemplateMatcher` uses `cv2.imread()`, failing on accented Windows paths.

---

## 2. Architecture & Hardened Runtime Flows

```mermaid
flowchart TD
    subgraph UIPerf ["1. Zero-Waste UI & Live Wiring"]
        Combo["TwoColumnVoiceComboBox: QStylePainter (0 idle paints)"]
        HUD["VoiceOverlayHUD: QFrame#HUDContainer + IDLE skip"]
        Settings["SettingsTab Signal -> QtAppController live rebind + load_config()"]
    end

    subgraph Concurrency ["2. Serialized Commands & Lock-Free State"]
        State["StateManager: Release lock before invoking callbacks"]
        Exec["ActionDispatcher._exec_lock + Worker/Palette safe teardown"]
        Step["StepExecutor: Abort on OPEN_APP fail + COMMAND timeout"]
    end

    subgraph AudioAI ["3. Resilient Audio, STT, TTS & LLM"]
        PA["portaudio_lock: Locked open/close/enum + on-demand TTS PA"]
        STT["STTEngine: Deferred async load + pinned transcribe ref"]
        TTS["TTSEngine: Async interruptible SAPI5 + per-item queue tuples"]
        LLM["LLMAgent: Lock-free I/O + chained __cause__ + Cache media/tools"]
    end

    subgraph ToolsMedia ["4. Windows-Accurate Tools & Media"]
        Cal["CalendarTool: datetime.UTC + tzdata + DNS/redirect SSRF guard"]
        GH["GitHubTool/GitTool: valid --json fields + CREATE_NO_WINDOW"]
        Media["NLP accent/stopword fix + Physical-pixel multi-monitor Spotify"]
    end
```

---

## 3. Core Component Specifications & Contracts

### 3.1 High-Impact UI Fixes & Idle CPU Elimination (`voice_combo_box.py`, `voice_overlay.py`, `settings_tab.py`, `app_controller.py`, `adapter.py`, `history_tab.py`, `audio_calibration_dialog.py`)
- `TwoColumnVoiceComboBox.paintEvent()` paints button chrome via `QStylePainter` + `QStyleOptionButton` (`opt.text = ""`), eliminating `QPushButton.setText()` re-entrancy.
- `VoiceOverlayHUD` wraps its layout in an inner `QFrame` (`objectName="HUDContainer"` set prior to `setStyleSheet()`), short-circuits `IDLE` when already hidden, and repositions only on hidden → visible transitions.
- `SettingsTab` emits `command_palette_hotkey_changed = Signal(str)`, connected in `QtAppController.__init__()` to `update_command_palette_hotkey` (removing broken `win.parent()` reflection).
- `QtAppController._switch_provider()` reads `load_config()` (preserving live `ActivationManager` dict refs), applies `DEFAULT_MODELS` fallback, and deduplicates overlapping clicks with a monotonic generation counter.
- Onboarding explicitly selects `settings_tab.sub_pivot` / `sub_stack` `"ai_keys"` (`pane_ai_keys`) and uses `DEFAULT_PROVIDER` instead of hardcoded `"gemini"`.
- `tray_icon.messageClicked` routes through a single `_active_tray_click_cb` cleared after invocation or on unrelated notifications; `_resolve_physical_vks()` requires ASCII alphanumeric keys and `_is_physical_hotkey_pressed()` disambiguates AltGr (`VK_RMENU` + `VK_LCONTROL`).
- `JarvisTrayAdapter.set_mute(0)` and `SLEEPING` clear `self.mute_until = 0.0`; `HistoryTab` sets `NoEditTriggers`.
- `AudioCalibrationDialog` sets `Qt.WidgetAttribute.WA_DeleteOnClose`, replaces detached `QTimer.singleShot` with a child `QTimer` stopped in `_ensure_idle_state()`, and restores `SLEEPING`/`SUSPENDED` states (not only `MUTED`).

### 3.2 Command Serialization, Lock-Free `StateManager` & Step Safety (`state.py`, `dispatcher.py`, `command_palette_qt.py`, `worker.py`, `step_executor.py`, `window_manager.py`)
- `StateManager.set_state()` copies `context` and snapshots `callbacks` under `self._lock`, then invokes callbacks *outside* `self._lock`; adds `JarvisState.LISTENING` to `SUSPENDED` allowed transitions.
- `ActionDispatcher` adds `self._exec_lock = threading.RLock()` around public entry points (`dispatch`, `handle`, `handle_dynamic`, `handle_plan`, `handle_tool_call`, `handle_media`).
- `QtCommandPalette._run_command_action()` sets `last_input_text`/`last_input_source`/`description` on plugin actions, calls `pythoncom.CoUninitialize()` in `finally`, and resets state only when in `(THINKING, EXECUTING, CONFIRMING_DRY_RUN, ERROR)`.
- `worker.py` always resets `dispatcher.last_input_source = "voice_llm"` at start of `_handle_llm()`, propagates `handle_plan()`'s boolean result, and walks the full exception `__cause__`/`__context__` chain for `LLMAuthenticationError`/`LLMRateLimitError`.
- `StepExecutor` returns `False` when `OPEN_APP` raises; adds `timeout` (default `30.0s`), `stdin=subprocess.DEVNULL`, `capture_output=True`, and `CREATE_NO_WINDOW` to `StepType.COMMAND`; blocks nested shell interpreters (`cmd`/`powershell`/`pwsh`) with metacharacters even when `use_cmd=False`.
- `WindowManager.wait_for_window()` checks `window_title_pattern` with priority over auto-derived `executable_name`; scopes `find_processes()` to target executable and checks existing windows before waiting 5 s; uses case-insensitive `.lower().endswith(...)` and `[expanded_target]` in `subprocess.Popen`.

### 3.3 Activation & Controller State-Machine Hardening (`activation.py`, `controller.py`)
- `ActivationManager.evaluate()` implements rising-edge `ptt_behavior == "toggle"` alongside `"hold"`, clears `is_ptt_active = False` on lock-screen and whenever hotkey is released in `SUSPENDED`.
- `ActivationManager.is_hotkey_pressed()` adds `space`, `tab`, `enter`, `esc`, `f1`–`f12` to `vk_map` and guards empty hotkey; `is_foreground_fullscreen()` uses `MonitorFromWindow` + `GetMonitorInfo`; Win32 ctypes signatures are set once at module load.
- `JarvisController` guards `self.model.predict()`/`reset()` with `self._model_lock`, offloads `stt_engine.unload()` to a daemon thread in `_on_state_change`, calls `active_dialog.reject()` on lock-screen cancellation in `CONFIRMING_DRY_RUN`, skips ONNX `model.predict()` in `push_to_talk`/`disabled` modes, and localizes remaining English HUD statuses to pt-BR.

### 3.4 Audio, PortAudio, STT, TTS & Cue Concurrency (`portaudio_lock.py`, `audio_engine.py`, `audio_loop.py`, `stt_engine.py`, `tts_engine.py`, `audio_cues.py`)
- `portaudio_lock.py` provides locked helpers for `open`, `stop_stream`, `close`, and device enumeration (never holding lock across blocking `read`/`write`).
- `safe_reset_audio()` and `AudioLoopManager.cleanup()` isolate `stop_stream()`, `close()`, and `terminate_pyaudio()` into separate `try/except` blocks; `AudioLoopManager` passes `config=self.config` to `safe_reset_audio()` and uses `np.abs(pcm.astype(np.int32))`.
- `STTEngine.__init__()` removes synchronous `self.load()` (triggered asynchronously from `JarvisController.start()` when `not lazy_load`), and `transcribe()` pins a local model ref under `self._lock` with an active-transcription counter so `unload()` never races with inference.
- `TTSEngine` creates/terminates `PyAudio` per playback burst (closing cached `_output_stream` on idle timeout so USB mic hot-plug and Windows default output switches work cleanly); constructs `Piper(...)` *outside* `self._cache_lock` (preventing GUI freeze during `evict_cached_models()`); switches SAPI5 to interruptible async `Speak(text, 1)` + `WaitUntilDone(50)` + `Speak("", 3)` abort; survives `SAPI.SpVoice` init failure with `voice = None` (releasing `voice = None` before `CoUninitialize()`); passes `(generation, text, voice_override)` queue tuples and synchronizes `clear_queue()`/`_enqueue_sentences()` under `_speech_state_lock`.
- `AudioCueManager` uses `winsound.SND_MEMORY | winsound.SND_NODEFAULT`, guards `last_cue_time` with a lock and `time.monotonic() * 1000`, and registers an `atexit` shutdown for `_executor`.

### 3.5 `LLMAgent`, `LiteLLMProvider`, `network.py` & `SQLiteLLMCache` Reliability (`llm_agent.py`, `litellm_provider.py`, `network.py`, `sqlite_cache.py`)
- `LiteLLMProvider`: guards empty `choices`, coerces `content = str(content or "")`, and coerces usage counts via `int(getattr(response.usage, field, 0) or 0)` so SQLite `api_usage.tokens_count` never stores `NULL`.
- `LLMAgent`: holds `self._lock` only to snapshot/swap `self.provider`, releasing it during network I/O and streaming callbacks; extracts JSON via a shared regex/outermost `{...}` helper + verifies `isinstance(..., dict)`; enforces `rate_limiter.check_quotas()` across `generate_text()`, `plan_action_steps()`, and tool synthesis; skips `plan_action_steps()` for built-in system intents (`sleep`, `mute`, `replay`, `create_macro`, `explain_last_action`).
- `_execute_with_fallback()` / `_stream_with_fallback()` skip providers without API keys and chain `raise TechnicalError(...) from primary_err`; `process_instruction()` re-raises `TechnicalError` without double-wrapping and guards null `content`/`usage`.
- `core/infra/network.py`: probes connectivity endpoints concurrently (prioritizing port 443) without wedging a 2-worker pool, and logs via `core.infra.logger_config.logger`.
- `SQLiteLLMCache.set()` allows `{"action", "media", "tool_call"}` and preserves arithmetic/path symbols (`+`, `-`, `*`, `/`, `=`, `.`, `:`) in `_normalize()`.

### 3.6 Tools & Media Fixes (`calendar_tool.py`, `github_tool.py`, `git_tool.py`, `weather/finance/web_search`, `calculator_tool.py`, `dev_port_tool.py`, `timer_tool.py`, `tool_registry.py`, `nlp.py`, `resolver.py`, `spotify_automator.py`, `cv_matcher.py`, `pyproject.toml`, `jarvis.spec`)
- `CalendarTool`: uses `datetime.UTC` for `Z` timestamps, adds `tzdata` (validated via dependency scan, declared in `pyproject.toml` and collected in `jarvis.spec`) for IANA `TZID`, blocks LLM `ics_url` overrides, validates all `socket.getaddrinfo()` IPs as global, validates redirects via `build_validated_https_opener` (from Part 2A), and caps reads at `5 MB`.
- `GitHubTool`: fixes `_gh_pr_status()` `--json` fields to `"number,title,state,url,headRefName,isDraft,reviewDecision"`; adds `CREATE_NO_WINDOW` to `GitHubTool` and `ScopedGitTool`.
- `WeatherTool`, `FinanceTool`, `WebSearchTool`: pass `context=get_ssl_context()` to `urllib.request.urlopen()`.
- `CalculatorTool`: rejects `complex`/`NaN`/`Inf`/`bool`, caps expression length (256), AST nodes (64), and result size (<1000 digits) so `json.dumps` never fails; strips `°`/`º` and NFKD accents for Portuguese unit conversions (`°C`/`°F`, `quilômetros`, `pés`, `onças`).
- `DevPortTool`: fetches `proc.name()` in its own `try/except` before `memory_info()`/`cmdline()`; collects/kills all unique non-zero PIDs on matched port; blocks `pid == os.getpid()`; validates `int(port)`.
- `TimerTool`: guards `None` on `label`/`timer_id`, coerces stringified numbers, enforces `math.isfinite()` + 24h cap + max 20 active timers, and reads `self.tts_callback` under `self._lock`.
- `ToolRegistry`: checks `isinstance(result, dict) and result.get("success", False)` for success vs error metrics, and redacts sensitive params (`content`, `ics_url`, `message`) in INFO logs.
- `NLPProcessor`: symmetric NFKD accent folding, expanded Portuguese stopwords, multi-word matching, `len(token) >= 4` reverse-prefix guard.
- `MediaResolver`: returns executable media-key step instead of side-effecting during resolution; `dispatcher.handle_media()` returns `False` on resolution/plan failure.
- `SpotifyAutomator` & `TemplateMatcher`: 64-bit ctypes signatures, no double-scaling of physical coordinates, multi-monitor capture via `ImageGrab.grab(bbox=..., all_screens=True)`, and `np.fromfile` + `cv2.imdecode` for accented paths.

---

## 4. Verification & Release Gate

| Check | Expected Result |
| :--- | :--- |
| `uv run ruff check` & `uv run ruff format --check` | 0 violations, 0 diffs |
| `uv run mypy` | 0 errors across `core`, `main.py`, `scripts` |
| `QT_QPA_PLATFORM=offscreen uv run pytest -q --cov=core --cov-fail-under=70` | 100% pass, coverage ≥ 70% |
| Manual Windows smoke check | <2% idle CPU on *Tela & Voz*; visible dark HUD pill; live Palette hotkey rebind; PTT Toggle works; USB mic replug recovers; SAPI5 barge-in interrupts mid-sentence; Calendar UTC times match local clock |
