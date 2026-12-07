# Design Specification: v1.0.0 Release Readiness, Runtime Hardening & Background Efficiency

**Date:** 2026-11-29  
**Status:** Implemented (v1.0.0)  
**Target:** `python-jarvis`

---

## 1. Overview & Problem Statement

A pre-v1.0.0 readiness review of `v0.10.0` combined with a background Win32/UI efficiency audit uncovered nine structural gaps across bootstrap resilience, configuration durability, updater supply-chain integrity, plugin isolation, background CPU/Win32 behavior, window UX, and release automation:

1. **Crash on Missing or Hot-Unplugged Microphone & Silent Missing-Model Exit:**
   - `main.py` invoked `get_audio_stream(config)` directly, crashing on startup when no input device was connected. Mid-session device loss caused `AudioLoopManager.read_frame()` to fail when `safe_reset_audio()` could not reopen the device, and active `LISTENING` / `CONFIRMING_DRY_RUN` states could stall until reconnection.
   - Missing wakeword models triggered `sys.exit(1)` before `QApplication` existed, failing silently in `--noconsole` PyInstaller binaries.
2. **Non-Atomic & Silently No-Op `config.yaml` Writes:**
   - Dedicated writers (`update_yaml_active_provider`, `update_yaml_weather_city`, `update_yaml_voice_mode`, `update_yaml_bool_setting`) wrote directly via `open(yaml_path, "w")` and only edited pre-existing keys — silently dropping changes on older `0.9.x`/`0.10.x` configs missing newer keys or risking corruption on crash/lock.
3. **Unverified Auto-Updater Downloads:**
   - `UpdateManager.download_asset()` accepted arbitrary URLs and redirects without host validation and extracted downloaded ZIP archives without SHA-256 checksum verification.
4. **Developer-Local Defaults & Runtime Env-Var Failures in Plugins:**
   - Shipped `config.yaml` included a machine-specific absolute path in `allowed_workspaces`, `plugins/devtools.yaml` included a personal terminal command (`agy`), and `pyproject.toml` still held the placeholder description.
   - Plugin intents referencing unset `${VAR}` placeholders were still registered and failed at execution time with no UI hint.
5. **User Plugins Overwritten on Binary Updates:**
   - Custom YAML plugins lived inside the installation `plugins/` folder, risking overwrite on upgrades, with no dedicated `%APPDATA%\Jarvis\plugins` / `custom_plugins/` override mechanism.
6. **Background Win32 Polling, Keyboard Hook & Idle UI Overhead:**
   - Every 80 ms audio frame (~12.5 Hz) called `is_screen_locked()` via `SwitchDesktop(desk)` (a `win32k` desktop-switch syscall) and `is_foreground_fullscreen()` (instantiating `psutil.Process(pid)` repeatedly).
   - Exiting a borderless game (`SUSPENDED -> IDLE`) under `lazy_load: False` called `stt_engine.load()` synchronously on the controller thread.
   - The audio loop emitted up to 3 Qt signals per frame (~37.5/s), triggering ~150 `setStyleSheet(...)` calls/sec in `StatusCardWidget` even while minimized to tray, while `PulsingMicOrb` ticked its 45 ms `QTimer` while hidden.
   - `QtAppController` always installed a global `WH_KEYBOARD_LL` hook (`keyboard.add_hotkey`) even when the Command Palette shortcut was already covered by physical `GetAsyncKeyState` polling.
7. **Window Positioning & Spurious Shutdown Tray Notification:**
   - Opening the dashboard (first launch, tray activation, or re-launching `Jarvis.exe` while already running) did not center the window on the active monitor.
   - `QtAppController.quit_app()` called `clear_notification_bridge()` and then `self.main_window.close()`, triggering `MainWindow.closeEvent` → `_show_minimized_message()` → `plyer` fallback (`"O Jarvis continua rodando em segundo plano."`) during exit.
8. **Release Packaging & Tag-Driven CI Gaps:**
   - `scripts/create_release_zip.py` excluded all of `data/` (dropping `data/media/*.json`) and did not generate `SHA256SUMS.txt`.
   - No automated tag-driven GitHub release workflow existed to enforce lint/type/test/tag-match gates and publish `Jarvis-windows-x64.zip` + `SHA256SUMS.txt`.

This specification defines the hardening, background efficiency, UX polish, and automated release pipeline delivered in **v1.0.0**.

---

## 2. Architecture & Data Flow

```mermaid
flowchart TD
    subgraph AudioResilience ["Resilient Audio Bootstrap & Recovery"]
        Boot["main.py: try_open_audio_stream()"] -->|"stream is None"| NoMic["Keep Alive + Toast + Visible Dashboard Amber State"]
        Boot -->|"stream OK"| Loop["AudioLoopManager.read_frame()"]
        Loop -->|"Hot-Unplug / Error"| Reset["safe_reset_audio() -> Reset LISTENING to IDLE"]
        Reset -->|"5s Throttled Retry"| Loop
    end

    subgraph BackgroundRuntime ["Low-Overhead Win32 Polling & Batched Idle UI"]
        Ctrl["JarvisController.start() (80ms Frame)"] --> EnvGate["ActivationManager (0.5s Throttle)"]
        EnvGate --> LockQ["OpenInputDesktop(READOBJECTS) + UOI_NAME"]
        EnvGate --> FgQ["is_foreground_fullscreen() + (hwnd, pid) Cache"]
        Ctrl -->|"SUSPENDED -> IDLE"| AsyncSTT["_preload_stt_async()"]
        Ctrl --> Batch["with ui.batch(): Coalesce <= 1 Signal/Frame"]
        Batch --> MainWin{"MainWindow.isVisible()?"}
        MainWin -->|No| Defer["Store _latest_snapshot; Pause PulsingMicOrb Timer"]
        MainWin -->|Yes| Card["StatusCardWidget (Cached QSS Keys)"]
    end

    subgraph ConfigPluginsUpdater ["Durable Config, User Plugins & Verified Releases"]
        Cfg["config.py: _write_yaml_lines_atomic (.tmp + fsync + os.replace)"]
        Plg["PluginManager: builtin -> user override (%APPDATA%/Jarvis/plugins)"]
        Plg --> EnvFilter["find_unresolved_env_vars() -> Skip Intent + PluginCard Warning"]
        Tag["Git Tag v1.0.0"] --> RelCI[".github/workflows/release.yml"]
        RelCI --> Zip["create_release_zip (incl. data/media) + write_checksums()"]
        Zip --> Upd["UpdateManager.download_and_verify() (Host Allowlist + SHA-256)"]
    end
```

---

## 3. Core Component Specifications & Contracts

### 3.1 Resilient Audio Bootstrap & Hot-Unplug Recovery (`core/audio/`, `core/controller.py`, `main.py`)
- **`try_open_audio_stream(config=None) -> tuple[PyAudio | None, Stream | None]` (`core/audio/audio_engine.py`):**
  - Never raises; wraps `get_audio_stream()`, terminates any half-initialized `PyAudio` instance on stream-open failure, logs a warning, and returns `(None, None)`.
  - `safe_reset_audio()` delegates to `try_open_audio_stream()`. `record_command_audio()` guards `stream is None` and returns `b""`.
- **`AudioLoopManager` (`core/audio/audio_loop.py`):**
  - Exposes `is_available: bool` (`self.stream is not None`) and `reconnect_interval_seconds: float` (default `5.0`, configurable via `voice_activation.timeouts.mic_reconnect_seconds`).
  - When `self.stream is None`, sleeps `0.2s`, emits `"Microfone indisponível"`, and retries `try_open_audio_stream(self.config)` once per interval; on recovery updates `dispatcher.audio_stream` and emits `"Microfone reconectado"`.
  - `check_dead_silence()` and `cleanup()` safely no-op when `stream`/`pa` are `None`.
- **Controller & Bootstrap UX (`core/controller.py`, `core/ui/widgets/status_card.py`, `main.py`):**
  - `JarvisController.start()` detects `pcm is None` with `not self.audio_manager.is_available` during `LISTENING` / `CONFIRMING_DRY_RUN`, clearing active capture buffers and returning to `IDLE`.
  - `StatusCardWidget.update_from_snapshot()` visibly renders `"Estado: Microfone indisponível"` in amber (`#f39c12`) on `state_label` whenever `status == "Microfone indisponível"`.
  - `main.py` constructs `QApplication` before validating wakeword models (showing `QMessageBox.critical` if none exist) and notifies the user via `JarvisNotifier` if booting without a microphone while keeping the Command Palette active.

### 3.2 Atomic & Never-Silent `config.yaml` Persistence (`core/infra/config.py`)
- **`_write_yaml_lines_atomic(yaml_path: Path, lines: list[str]) -> None`:**
  - Writes to sibling `<name>.tmp` in UTF-8, flushes, calls `os.fsync(f.fileno())`, and atomically swaps via `os.replace()`; cleans up `.tmp` on error while leaving the original file untouched.
  - Replaces every direct `open(yaml_path, "w")` across `config.py`.
- **Fallback Insertion & List Semantics:**
  - `update_yaml_active_provider`, `update_yaml_weather_city`, and `update_yaml_voice_mode` delegate to `update_yaml_str_setting`, ensuring missing sections/keys from older configs are inserted while preserving comments.
  - `update_yaml_bool_setting` gains the same fallback-insertion branch, inline comment preservation, and in-memory `config` synchronization.
  - `update_yaml_plugin_preset(preset_id, enabled, list_key="enabled_presets")` supports both `enabled_presets` and `disabled_presets`, rewriting emptied block lists as `[]` (never `None`) and handling inline `null`/`~` headers cleanly.

### 3.3 Updater Integrity & Host Allowlist (`core/infra/updater.py`, `core/ui/tabs/settings_tab.py`)
- **`ALLOWED_UPDATE_HOSTS` & `is_allowed_update_url(url)`:**
  - Restricts update and checksum requests to `https` URLs whose hostname is in `{"github.com", "api.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}`.
  - Validated both before opening the request and on the final post-redirect URL (`resp.geturl()`).
- **Checksum Verification (`ReleaseInfo.checksum_url`, `fetch_expected_sha256`, `download_and_verify`):**
  - `check_for_updates()` extracts `SHA256SUMS.txt` into `ReleaseInfo.checksum_url` and selects `.zip` assets preferring names containing `"windows"`.
  - `fetch_expected_sha256()` parses standard `sha256sum` lines (`<64-hex>  <filename>`) and raises `SecurityError` if missing.
  - `download_and_verify()` requires `checksum_url`, verifies the downloaded ZIP with `hmac.compare_digest`, deletes the archive on mismatch, and raises a pt-BR `SecurityError`. `SettingsTab`'s update worker invokes `download_and_verify()` directly.

### 3.4 Ship-Clean Defaults, Env-Var Guard & User Plugins Directory (`core/shared/paths.py`, `core/plugins/`, `core/ui/tabs/plugins_tab.py`)
- **Clean Shipped Defaults:** Removed absolute developer path from `config.yaml` (`allowed_workspaces: ["."]`), removed personal `agy` step from `plugins/devtools.yaml`, and replaced the placeholder description in `pyproject.toml`.
- **Unresolved Env-Var Filtering:** `find_unresolved_env_vars(actions)` scans resolved action trees with `\$\{([A-Z0-9_]+)\}`. Intents containing unresolved placeholders are skipped at load time instead of failing at execution time, and `available_plugins[id]["missing_env"]` drives a yellow `CaptionLabel` (`"⚠️ Requer configurar no .env: ..."`) in `PluginCard`.
- **Update-Safe User Plugins (`get_user_plugins_dir`):**
  - Resolves to `%APPDATA%\Jarvis\plugins` in frozen non-portable mode and `<app_root>/custom_plugins` in dev/portable mode (`custom_plugins/.gitkeep` tracked, user files gitignored), keeping `core/shared/paths.py` free of logger/high-level imports.
  - `PluginManager` loads `plugins_dir` (`source="builtin"`) followed by `user_plugins_dir` (`source="user"`). A user plugin sharing a built-in `id` drops stale built-in intents and overrides metadata; brand-new user-only plugins default to enabled unless explicitly recorded in `plugins.disabled_presets` (with non-list defensive coercion in `set_plugin_enabled`).
  - `PluginsTab`'s folder button opens the user plugins directory directly.

### 3.5 Background Win32 Polling, Keyboard Hook & Idle UI Efficiency (`core/activation.py`, `core/controller.py`, `core/ui/`)
- **Read-Only Lock Detection & Throttled Win32 Queries (`core/activation.py`):**
  - `is_screen_locked()` opens the input desktop read-only via `OpenInputDesktop(0, False, 0x0001)` (`DESKTOP_READOBJECTS`) and reads `UOI_NAME` via `GetUserObjectInformationW` (`c_void_p` 64-bit safe, `CloseDesktop` in `finally`), eliminating `SwitchDesktop` syscalls.
  - `ActivationManager` throttles `is_screen_locked()` and `is_fullscreen()` to `env_poll_interval_seconds = 0.5` (`time.monotonic()`), and `is_foreground_fullscreen()` caches `(hwnd, pid, proc_name)` to avoid repeated `psutil.Process(pid)` instantiation.
- **Async STT Resume & Per-Frame Signal Batching (`core/controller.py`, `core/ui/adapter.py`):**
  - `JarvisController._on_state_change()` calls `_preload_stt_async()` instead of blocking `stt_engine.load()` on `MUTED/SUSPENDED/SLEEPING -> IDLE`.
  - `JarvisUIAdapter.update()` deduplicates unchanged fields, and `JarvisUIAdapter.batch()` wraps each loop iteration in `JarvisController.start()` so at most one `visual_state_updated` signal is emitted per 80 ms frame.
- **Zero-Waste Minimized UI & Physical Hotkey Polling (`status_card.py`, `main_window.py`, `app_controller.py`):**
  - `StatusCardWidget` caches `_last_button_style_key` and `_last_state_color_key` to skip redundant `setStyleSheet(...)` re-parses.
  - `PulsingMicOrb` starts its 45 ms `QTimer` in `showEvent` and stops it in `hideEvent`.
  - `MainWindow` stores `_latest_snapshot` while hidden and flushes it in `showEvent`.
  - `QtAppController` expands `_resolve_physical_vks()` with `F1`–`F12` and skips installing `keyboard.add_hotkey()` (`WH_KEYBOARD_LL`) whenever the Command Palette shortcut is pollable via `GetAsyncKeyState`, keeping `keyboard.add_hotkey` strictly as a fallback for unmapped key names.

### 3.6 Centered Dashboard Activation & Clean Quit Teardown (`main.py`, `core/ui/main_window.py`, `core/ui/app_controller.py`)
- **`MainWindow.center_on_screen()`:** Computes centered geometry on the active cursor screen (`QGuiApplication.screenAt(QCursor.pos())` falling back to `primaryScreen()`) via `calculate_screen_position(..., "center")` on init and in `QtAppController.show_window()` (calling `showNormal()` before centering when minimized; tray clicks restore minimized windows instead of hiding them).
- **`bring_existing_window_to_center(hwnd)` (`main.py`):** When a second launch hits `ERROR_ALREADY_EXISTS`, restores iconic windows (`SW_RESTORE`) *before* reading `GetWindowRect(hwnd)`, computes the center of the cursor monitor's `Work` area (falling back to primary `GetSystemMetrics`), moves via `SetWindowPos(..., SWP_NOSIZE | SWP_SHOWWINDOW)`, and calls `SetForegroundWindow(hwnd)`.
- **Clean Shutdown (`QtAppController.quit_app()`):** Sets `self._is_quitting = True` before closing `main_window` so `_show_minimized_message()` never dispatches the `"O Jarvis continua rodando em segundo plano."` toast (or its `plyer` fallback thread) during application exit.

### 3.7 Release Packaging, Tag-Driven CI & v1.0.0 Documentation (`scripts/`, `.github/workflows/release.yml`)
- **Packaging (`scripts/create_release_zip.py`, `scripts/build_exe.py`):** Ships `data/media/*.json` inside `Jarvis-windows-x64.zip` while continuing to exclude runtime databases/logs under `data/` and `logs/`, and emits `dist/SHA256SUMS.txt` via `write_checksums()`.
- **Release Workflow (`scripts/check_version_tag.py`, `.github/workflows/release.yml`):** Triggers on `v*` tag pushes and `workflow_dispatch` (dry-run artifact upload); runs `uv sync --locked`, `ruff check`, `ruff format --check`, `mypy`, `pytest --cov=core --cov-fail-under=70`, tag-vs-`pyproject.toml` validation, `ensure_default_wakeword_model()` verification, `scripts/build_exe.py`, and publishes `dist/Jarvis-windows-x64.zip` + `dist/SHA256SUMS.txt` via `softprops/action-gh-release@v2`.
- **Release Docs & Version Bump:** Added `CHANGELOG.md`, updated `README.md` (user plugins folder, 2h/24h update intervals, SmartScreen note), `tests/manual/MANUAL_TEST_CHECKLIST.md` (pt-BR tray labels, `Ctrl + Shift + P`, sections 9–12), `AGENTS.md` knowledge base, and bumped `pyproject.toml` + `uv.lock` to `1.0.0`.

---

## 4. Safety, Guardrails & Compatibility

| Guardrail | Mechanism | Purpose |
| :--- | :--- | :--- |
| **Crash-Free No-Mic Operation** | `try_open_audio_stream()` + `AudioLoopManager.is_available` | Keeps Jarvis and the Command Palette operational without a microphone and auto-recovers on replug. |
| **Atomic Config Persistence** | `_write_yaml_lines_atomic()` (`.tmp` + `fsync` + `os.replace`) | Prevents truncated or half-written `config.yaml` files and ensures upgrades never silently drop UI settings. |
| **Release Supply-Chain Integrity** | `ALLOWED_UPDATE_HOSTS` (pre/post-redirect) + `SHA256SUMS.txt` (`hmac.compare_digest`) | Rejects untrusted redirect hosts and corrupted/tampered release packages before ZIP extraction. |
| **Update-Safe Plugin Isolation** | `%APPDATA%\Jarvis\plugins` + `disabled_presets: []` normalization | Preserves user plugins across updates without `NoneType` toggle failures on empty YAML lists. |
| **Zero `SwitchDesktop` Side Effects** | `OpenInputDesktop(DESKTOP_READOBJECTS)` + `GetUserObjectInformationW` | Detects Windows lock screens read-only at 2 Hz instead of issuing `SwitchDesktop` syscalls at 12.5 Hz. |
| **Clean Shutdown & Window Focus** | `_is_quitting` guard + restore-before-`GetWindowRect` centering | Eliminates spurious exit toasts/`plyer` threads and avoids off-center placement from minimized `(-32000, -32000)` rects. |

---

## 5. Verification & Testing

All **742 automated tests** pass with **0 warnings** and **80.38% total coverage** (`uv run pytest -q --cov=core --cov-fail-under=70` under `QT_QPA_PLATFORM=offscreen`), alongside clean `ruff check`, `ruff format --check` (207 files), and `mypy` (108 source files, 0 issues):

1. **`tests/unit/test_audio_engine_bootstrap.py` & `tests/unit/test_audio_loop.py`:** Covers `try_open_audio_stream()` failure cleanup, `record_command_audio(None)`, hot-unplug survival, 5s throttled reconnection, and `stream=None` no-op guards.
2. **`tests/unit/test_config.py`:** Covers `_write_yaml_lines_atomic()`, rollback preservation when `os.replace` fails, comment preservation, missing-key insertion for string/bool writers, and `disabled_presets` empty-list (`[]`) round-trips.
3. **`tests/unit/test_updater.py`:** Covers `is_allowed_update_url()`, post-redirect host rejection, `SHA256SUMS.txt` parsing, missing-checksum rejection, corrupted-archive deletion, and verified downloads.
4. **`tests/unit/test_paths_data_dir.py`, `tests/unit/test_plugin_manager.py`, `tests/unit/test_plugins_tab_ui.py`, `tests/unit/test_release_hygiene.py`:** Covers `get_user_plugins_dir()` across frozen/portable/dev modes, user override by `id`, default-enabled user-only plugins with `None`-safe disabling, `find_unresolved_env_vars()`, `PluginCard` warning label, and shipped config/plugin/pyproject hygiene.
5. **`tests/unit/test_lock_screen_activation.py`, `tests/unit/test_active_mode_ui.py`, `tests/unit/test_ui_adapter.py`, `tests/unit/test_app_controller_integration.py`, `tests/unit/test_main_onboarding.py`, `tests/integration/test_controller.py`:** Covers read-only `is_screen_locked()`, 0.5s Win32 throttling, async STT preload on `SUSPENDED -> IDLE`, mid-listening mic-unplug reset, `JarvisUIAdapter` deduplication and `batch()`, `StatusCardWidget` QSS caching and amber `"Microfone indisponível"` state, `PulsingMicOrb` hidden timer pause, `MainWindow` deferred updates and screen centering, `bring_existing_window_to_center()` restore-before-rect ordering, fallback-only `WH_KEYBOARD_LL` registration, and silent `quit_app()` teardown.
6. **`tests/unit/test_build_spec.py` & `tests/unit/test_check_version_tag.py`:** Covers `data/media` packaging, `write_checksums()`, `check_version_tag()`, and `.github/workflows/release.yml` integrity.
