# Changelog

All notable changes to **Python Jarvis** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-26

### Added
- **Local-First Spotify Playlist Routing & Tiered Playback Resolution:** Added a pre-LLM local playlist gate (`MediaIntentProcessor.match_local_playlist`) and tiered Spotify search/playback resolution (`core/media/spotify.py`) that matches curated playlists in `playlists.json` (by key, alias, or genre) locally before consulting the LLM, performs direct Spotify search for artists/tracks/albums, and falls back to Liked Songs (`spotify:collection:tracks`) when no match or playback target is available.

### Fixed
- **Media Resolver & Music Query Preservation:** Narrowed media fuzzy matching in `IntentResolver` so music playback queries (e.g., genres, playlists, artists) are preserved for the local playlist gate and media pipeline instead of collapsing into generic media commands.
- **Neural TTS Onset & Ending Stabilization (Piper / Sage):** Aligned Piper ONNX phoneme input sequences with the official `[BOS, PAD, ..., EOS]` layout, added per-voice VITS noise overrides (`noise_scale`/`noise_w`), expanded sentence-ending punctuation normalization and silence-trim/tail margins, added adaptive cold/warm playback lead silence (`140ms`/`40ms`), and introduced a pre-phonemized warm-up carrier (`leading_carrier_phonemes` + `strip_leading_carrier`) for the `piper_sage` voice to eliminate clipped openings and endings.
- **Windows Autostart Override Handling:** Respected and cleared Windows `StartupApproved\Run` disabled overrides so re-enabling Jarvis autostart reliably takes effect on Windows 10/11.

## [1.0.0] - 2026-12-05

### Added
- **Offline Wake Word & Hybrid Activation:** Local `openwakeword` detection paired with Push-to-Talk (`ctrl+alt`), full-screen/lock-screen auto-suspend (`core/activation.py`), and a global Command Palette (`ctrl+shift+p`).
- **Low-Latency Voice Pipeline:** `faster-whisper` Speech-to-Text with Silero VAD filtering, dynamic contextual `initial_prompt`, homophone normalization, and streaming sentence-by-sentence Text-to-Speech (Windows SAPI5 + optional neural Piper ONNX voices with J.A.R.V.I.S. Mark III / F.R.I.D.A.Y. Mark L DSP personas).
- **Multi-Stage Command Routing & Tools:** Exact/fuzzy YAML plugin matching (`PluginManager`), local media NLP + OpenCV/Spotify automation, and multi-provider LLM fallback (`LiteLLMProvider` supporting Gemini, OpenAI, Anthropic, DeepSeek, and OpenRouter) with SQLite SHA-256 response caching and `ToolRegistry` integrations (`weather`, `finance`, `dev_port`, `notes`, `calendar`, `clipboard`, `timer`, `calculator`, `youtube`, `web_search`, `project`, `git`, `github`).
- **PySide6 Fluent Dashboard & Tray UX:** Frameless dark-theme dashboard (`MainWindow`) with Status, History, Plugins, and Settings tabs, graphical onboarding for API keys via Windows Keyring, audio calibration wizard, floating voice HUD, and `QSystemTrayIcon` controls.
- **Persistent User Storage & Auto-Updater:** `%APPDATA%\Jarvis` storage for user `config.yaml`, SQLite databases, logs, and custom plugins (`portable.flag` override for self-contained portable runs), plus SHA-256 verified GitHub Releases auto-updating.
- **Macros & Extensibility:** End-to-end macro recording from execution history into `%APPDATA%\Jarvis\plugins\macros.yaml` (or `custom_plugins/macros.yaml`) with canonical Plugin DSL generation.

### Security & Hardening
- **Sandboxed File & App Operations (`PathGuard`):** Anchored relative workspaces to `get_app_root()`, blocked runtime env-var expansion exfiltration, null bytes, NTFS Alternate Data Streams, drive-relative paths, reserved DOS device names, and symlink escapes.
- **Unified Execution & Confirmation Gate:** Routed all execution plans through `ActionDispatcher.handle_plan()` and `PromptGuard` (pt-BR + multiline injection detection, null-safe output sanitization, minimum risk floor for OS commands), hardened `SecurityDialogWidget` (`PlainText`, fade-out lock, auto-reject at `0s`), and enforced reject-first tokenized voice confirmation (`evaluate_voice_confirmation`).
- **Durable Config & Data Integrity:** Serialized atomic YAML updates with JSON-encoded scalars (preventing Windows backslash corruption), Keyring-first secret resolution, atomic DB+WAL legacy migration, and locked `UpdatePreferenceManager` state.
- **Safe HTTPS Transfers & Locale-Safe Updater:** Enforced pre-hop HTTPS-only redirect validation (`build_validated_https_opener` with `certifi`) for updates and neural voice downloads, `chcp 65001` + env-passed paths in `updater.bat`, and clean staging extraction.
- **Leak-Free Release Packaging & CI:** Allowlisted packaged resources (`*.ico`, `*.png`, `*.qss`) and `plugins/*.yaml`, excluded test/dev tooling and local `.lnk`/`.vbs`/`portable.flag` artifacts, fixed fallback ICO generation, scoped GitHub Actions `contents: write` permissions to the release job with `RELEASE_TAG` env passing and RC `prerelease` detection, and eliminated Win32 registry/mutex/audio handle leaks.
