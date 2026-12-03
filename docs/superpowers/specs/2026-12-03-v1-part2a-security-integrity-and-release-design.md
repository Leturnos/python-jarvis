# Design Specification: v1.0.0 Release Readiness (Part 2A) — Security, Data Integrity & Release Safety

**Date:** 2026-12-03  
**Status:** Proposed (v1.0.0 Part 2A — Blockers)  
**Target:** `python-jarvis`  
**Builds on:** [`2026-11-29-v1-release-readiness-and-runtime-hardening-design.md`](./2026-11-29-v1-release-readiness-and-runtime-hardening-design.md)  
**Companion Spec:** [`2026-12-03-v1-part2b-runtime-ui-audio-and-tools-polish-design.md`](./2026-12-03-v1-part2b-runtime-ui-audio-and-tools-polish-design.md)

---

## 1. Overview & Problem Statement

A full-repository pre-v1.0.0 audit uncovered **critical data-corruption, security-bypass, and release-packaging blockers** that must be closed before tagging `v1.0.0`. To keep execution focused and reviewable, Part 2 is split into two independent deliverables:

- **Part 2A (this spec):** Security boundaries, configuration/database durability, locale-safe auto-updater, end-to-end macros/plugins safety, and leak-free release packaging & CI.
- **Part 2B (companion spec):** Runtime concurrency, UI performance/UX polish, audio/STT/TTS/LLM hardening, and tools/media fixes.

Part 2A resolves six concrete blocker areas (zero new features, zero new runtime dependencies):

1. **Configuration Corruption, Keyring Overwrites & Legacy WAL Migration Risk:**
   - `update_yaml_str_setting()` writes double-quoted YAML strings without escaping `\` or newlines; saving any standard Windows path (e.g., Settings → Notas `C:\Users\Joao\Obsidian`) writes unescaped `\U`/`\t`/`\n`, triggering `yaml.scanner.ScannerError` on next boot and silently resetting all user settings to defaults.
   - `update_yaml_*` writers also corrupt strings containing `#`, can overwrite nested subsection keys when `subsection is None`, lack a write lock around `.tmp`, and `load_config()` assumes `config_raw` is always a `dict`.
   - `KeyringManager.validate_provider_key()` and `main.py` overwrite a newer Keyring secret whenever a stale `.env` key differs, and `set_secret()` swallows errors while `SettingsTab` shows a false-positive success toast.
   - `_migrate_legacy_data()` in `core/shared/paths.py` copies legacy `-wal`/`-shm` sidecars independently of the primary `.db` file, risking `SQLITE_CORRUPT` on later boots; `SQLiteBase` also executes `PRAGMA journal_mode=WAL` on every single connection open; `logger_config.py` attaches `StreamHandler` even when `sys.stderr is None`, omits `OSError` guards around `mkdir`, and uses `delay=True` (causing repeated `PermissionError` spam on every log emit if `jarvis.log` is unwritable).
2. **Workspace Sandbox (`PathGuard`) & Env-Var Exfiltration Gaps:**
   - `PathGuard._add_workspace(".")` resolves against `os.getcwd()` during top-level import (`init_default_tools()` runs before `os.chdir(get_app_root())`), permanently registering `C:\Windows\System32` as the allowed workspace on Windows Autostart launches.
   - `PathGuard.validate_path()` and `WindowManager.open_and_stabilize_app()` expand environment variables on untrusted inputs while `config.py` loads `.env` secrets into `os.environ`, enabling secret exfiltration via URLs or error messages.
   - `PathGuard` also accepts Windows reserved DOS device names (`CON`, `NUL`, `PRN`, `AUX`, `COM1`–`COM9`, `LPT1`–`LPT9`), NTFS Alternate Data Streams (`:`), null bytes (`\x00`), and drive-relative paths (`C:file.txt`), while `ProjectInspectTool` follows symlinks outside allowed workspaces and ignores `workspace` on relative `read_file` paths.
3. **Security Gate, Voice Confirmation & Confirmation Dialog Bypasses:**
   - Voice security confirmation checks `CONFIRMATION_APPROVALS` before `CONFIRMATION_REJECTIONS` using raw substring containment (`word in norm`) without symmetric `normalize_text()`, causing `"não pode"`, `"não autorizo"`, `"não confirma"`, `"não vai"`, and `"assim não"` to **approve** high-risk commands.
   - `SecurityDialogWidget` renders untrusted LLM `action_desc` as Qt Rich Text (`AutoText`), enabling HTML comment step concealment (`<!-- ... -->`), can invert a cancelled dialog to `Accepted` during its 190 ms fade-out animation, never auto-rejects when the 15 s countdown hits `0s`, and leaks `QDialog` instances.
   - `ActionDispatcher.handle()` and `handle_dynamic()` call `execute_plan()` directly, bypassing `PromptGuard` and `dry_run` confirmation for `low`/`medium`/`high` risks; `ExecutionPlan`/`PlanBuilder` fail open to `RiskLevel.SAFE` on unknown risk strings; `PromptGuard.sanitize_output()` ignores `write`/`type_and_enter` text payloads, lacks a minimum risk floor on OS-executing steps, and crashes on JSON `null` step fields.
   - `LLMAgent.synthesize_tool_response()` allows indirect prompt injection in untrusted tool outputs to return arbitrary `type: "action"` plans, and `ActionDispatcher.handle_tool_call()` runs `git commit` without user confirmation; `PromptGuard.is_input_safe()` lacks pt-BR injection patterns and `re.DOTALL`; `HistoryManager.get_last_successful_json()` can return `NULL` `action_json` (breaking replay/explain after `sleep`/`mute`), and `_metrics_worker` omits `task_done()` on the `None` shutdown sentinel.
4. **Updater Batch Encoding/Injection, Pre-Hop Redirect Validation & Staging Cleanup:**
   - `updater.bat` is written in UTF-8 without `chcp 65001 >nul` (breaking accented pt-BR paths like `C:\Users\João\...` or `Área de Trabalho`), breaks on parenthesized paths (`Program Files (x86)`), and interpolates raw paths directly into `cmd.exe` commands under `enabledelayedexpansion`.
   - `extract_archive()` never cleans `%TEMP%\JarvisUpdate\extracted` between updates; `updater.py` and `voice_manager.py` validate redirect URLs only *after* `urllib` has already connected to intermediate/final hosts; `updater.py` omits `get_ssl_context()` (`certifi`); `UpdatePreferenceManager` has cross-instance `.tmp`/TOCTOU races; `VoiceManager` replaces `.onnx.json` before `.onnx` (leaving mismatched assets on Windows file locks), swallows ASCII-normalization `OSError`, and accepts invalid `sample_rate`/`espeak` schema types; `SettingsTab` records update checks even when offline (`info is None`) and allows concurrent `update_checked` signals to clobber an active download.
5. **Broken End-to-End Macro Manager & Unvalidated Plugin Overrides:**
   - `MacroManager` writes `macros.yaml` into built-in `plugins/` (immediately disabled because `"macros"` is not in `enabled_presets`, and overwritten on updates), emits `StepType` names (`open_app`, `command`, `hotkey`) silently dropped by `PlanBuilder`, omits original `steps` from its LLM prompt, and skips `PromptGuard`.
   - `PluginManager` mutates shared dicts during reload without a lock, does not validate known action `type`s or `risk_level`s (defeating broken-override fallback), and expands secret/empty `.env` vars.
6. **Release Packaging Leaks, CI Command Injection & v1.0.0 Docs Drift:**
   - `jarvis.spec` and `scripts/build_exe.py` glob `resources/*`, bundling untracked local `resources/Jarvis.lnk` (leaking developer paths and Windows SID into `dist/Jarvis-windows-x64.zip`), swallow `collect_data_files()` failures, bundle `pytest`/`mypy`/`botocore`/`boto3`/`litellm.proxy`/`ruff`/Tcl-Tk (`excludes=[]`), and `build_exe.py` has a corrupt 22-byte fallback ICO generator.
   - `.github/workflows/release.yml` directly interpolates `${{ github.ref_name }}` into a PowerShell `run:` command inside a `contents: write` job and omits `prerelease` tagging for RC tags (`-rc1`).
   - `core/shared/utils.py` leaks `HKEY` handles in autostart helpers; `main.py` ignores `enable_working_set_trim`, double-closes `PyHANDLE` via untyped `ctypes.CloseHandle`, leaks audio/TTS handles before `sys.exit(1)` when `not model`, and posts `JARVIS_ACTIVATE_MESSAGE` even to console fallback HWNDs; `CHANGELOG.md` is missing and `README.md`, root `AGENTS.md` (Rule #8), and `core/AGENTS.md` contain stale config keys, paths, and package names.

---

## 2. Architecture & Hardened Security Boundaries

```mermaid
flowchart TD
    subgraph Persistence ["1. Durable Config, Keyring & SQLite"]
        Cfg["config.py: json.dumps scalar + lock + selective .env"]
        Kr["KeyringManager: Keyring-first + bool return"]
        Wal["paths.py: Atomic DB+WAL migration (no orphan WAL copy)"]
    end

    subgraph Sandbox ["2. CWD-Free PathGuard & Plugin Validation"]
        Pg["PathGuard: get_app_root() anchor, no runtime expandvars, block CON/ADS/null"]
        Pm["PluginManager & MacroManager: user_plugins_dir + DSL mapping + schema check"]
    end

    subgraph SecurityGate ["3. Unified Execution & Confirmation Gate"]
        Disp["ActionDispatcher: handle() / handle_dynamic() -> handle_plan()"]
        Guard["PromptGuard: null-safe, text/cmd/target, risk floor"]
        Voice["Voice Confirm: tokenized reject-first + symmetric normalize"]
        Modal["SecurityDialogWidget: PlainText + fade-out lock + auto-reject @ 0s"]
        Disp --> Guard --> Modal
        Voice --> Modal
    end

    subgraph Release ["4. Safe Updater, Bundle & CI"]
        Net["network.py: HTTPS-only pre-hop RedirectHandler (certifi)"]
        Bat["updater.bat: chcp 65001 + JARVIS_UPD_* env vars + clean staging"]
        Pkg["jarvis.spec / build_exe.py: allowlist *.ico/*.png/*.qss + excludes"]
        CI["release.yml: env RELEASE_TAG + job-scoped permissions"]
        Net --> Bat
        Pkg --> CI
    end
```

---

## 3. Core Component Specifications & Contracts

### 3.1 Safe YAML Persistence, Keyring Precedence & SQLite Migration (`config.py`, `keyring_manager.py`, `main.py`, `settings_tab.py`, `paths.py`, `sqlite_base.py`)
- **`core/infra/config.py`:**
  - Encode string scalars in `update_yaml_str_setting()` via `json.dumps(raw_val, ensure_ascii=False)` while storing unescaped `raw_val` in memory `config`.
  - Extract trailing inline `#` comments only outside quoted scalars; match keys only at immediate child indentation when `subsection is None`.
  - Guard `if not isinstance(config_raw, dict): config_raw = {}` in `load_config()`.
  - Serialize YAML read-modify-write via module-level `_YAML_WRITE_LOCK = threading.Lock()` and unique temp filename `<name>.<pid>.<tid>.tmp`.
  - Do not inject `.env` secrets (`*_API_KEY`, `*_SECRET`, `*_TOKEN`, `*_PASSWORD`) into `os.environ` via top-level `load_dotenv()`.
- **`core/infra/keyring_manager.py`, `main.py`, `core/ui/tabs/settings_tab.py`:**
  - `KeyringManager.set_secret(...) -> bool` returns `True` on success and `False` on error.
  - Migrate from `.env` in `validate_provider_key()` and `main.py` **only when `not keyring_key`**.
  - `SettingsTab._save_key()` checks the boolean return value and displays an error toast without clearing the input on failure.
- **`core/shared/paths.py`, `core/shared/sqlite_base.py` & `core/infra/logger_config.py`:**
  - `_migrate_legacy_data()` copies `-wal`/`-shm` sidecars *only* when their primary `.db` does not yet exist in `target_dir`.
  - `SQLiteBase` enables `PRAGMA journal_mode=WAL;` once per DB instance and runs `PRAGMA busy_timeout=5000;` per connection.
  - `setup_logger()` guards `resolved_log_dir.mkdir(...)` with `try/except OSError`, attaches `StreamHandler` only when `sys.stderr is not None` (before file handler setup so warnings show), and removes `delay=True` (or probes writability eagerly) so unwritable `jarvis.log` degrades cleanly once without emitting `PermissionError` on every log line.

### 3.2 `PathGuard` Sandbox & Env-Var Containment (`path_guard.py`, `window_manager.py`, `project_tool.py`, `plugins/devtools.yaml`)
- `PathGuard._add_workspace()` anchors relative entries against `get_app_root()` instead of `os.getcwd()`.
- `PathGuard.validate_path()` removes runtime `os.path.expandvars()` / `expanduser()` and rejects `\x00`, NTFS ADS (`:` outside drive prefix), drive-relative paths (`C:rel`), and reserved DOS device stems (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`).
- `WindowManager.open_and_stabilize_app()` checks `is_uri_or_url(target)` *before* calling `os.path.expandvars()`.
- `ProjectInspectTool._list_files()` validates symlink targets through `PathGuard` before listing/recursing, and `read_file()` passes `base_dir=resolved_ws` for relative paths.
- `plugins/devtools.yaml` quotes `cd "${PROJECT_PATH}"`.

### 3.3 Unified Security Gate, Voice Confirmation & `SecurityDialog` Hardening (`voice_responses.py`, `controller.py`, `security_ui.py`, `prompt_guard.py`, `execution_plan.py`, `plan_builder.py`, `dispatcher.py`, `git_tool.py`, `llm_agent.py`)
- **`evaluate_voice_confirmation(text: str) -> Literal["approve", "reject", "unknown"]` (`core/shared/voice_responses.py`):** normalizes lists and input symmetrically via `normalize_text()`, tokenizes on `_`, and evaluates rejections/negations (`nao`, `não`, `cancela`, `aborta`, `esquece`, `negativo`, `para`, `desautorizo`) strictly before approvals (`sim`, `confirma`, `pode`, `autorizo`, `vai`, `executa`). `controller.py` snapshots `dialog` locally and uses fresh `time.time()` after `transcribe()`.
- **`SecurityDialogWidget` (`core/ui/security_ui.py`):** `self.cmd_box.setTextFormat(Qt.TextFormat.PlainText)`; `if self._closing_animated: return` at top of `accept()` and `reject()`; auto-stop countdown timer and call `self.reject()` at `_tick_count == 0`; align `ask_authorization()` timeout to `config.dry_run.timeout_seconds + 2.0`; call `dialog.deleteLater()` in `on_finished()`; serialize `ask_authorization()` with a lock.
- **`PromptGuard` (`core/ai/prompt_guard.py`) & `HistoryManager` (`core/persistence/history_db.py`):**
  - `PromptGuard.is_input_safe()` adds Portuguese (`pt-BR`) prompt-injection patterns and `re.DOTALL` for multiline attacks.
  - `PromptGuard.sanitize_output()` is null-safe on `steps=None` and `null` step fields; inspects `text` (`WRITE`/`TYPE_AND_ENTER`) and `parameters` (`TOOL`); detects normalized destructive shell patterns (flag permutations, PowerShell `Remove-Item -Recurse -Force`, `format`, `shutdown`, `reg delete`); sets minimum risk floor (`medium`) for OS-executing steps and escalates `global_risk`.
  - `HistoryManager.get_last_successful_json()` filters `AND action_json IS NOT NULL` so `sleep`/`mute` entries never break `replay_last_command()` / `explain_last_action()`, and `_metrics_worker` calls `self.metrics_queue.task_done()` when consuming the `None` shutdown sentinel.
- **`ExecutionPlan` / `PlanBuilder` / `ActionDispatcher` / `ScopedGitTool` / `LLMAgent`:**
  - Risk string parsing normalizes `.strip().lower()` and fails **closed** to `RiskLevel.HIGH`; `ExecutionStep.from_dict()` preserves `window_state` on `OPEN_APP` and avoids stringifying `None`.
  - `ActionDispatcher.handle()` and `handle_dynamic()` route built plans through `handle_plan(plan)`; `handle_plan()` / `execute_plan()` log `blocked`, `denied`, and exception paths to `history_manager`.
  - `ScopedGitTool.execute()` requires `authorized: bool = False` for `action == "commit"`; `ActionDispatcher.handle_tool_call()` confirms `git commit` using a shallow copy of `params` (never persisting `"authorized": True` into replay JSON) and returns `bool(self.handle_plan(plan))`.
  - `LLMAgent.synthesize_tool_response()` frames `tool_result` as untrusted data and allows `type == "action"` exclusively for `tool_name == "git"` with a single `git commit` step at risk `>= medium` (coercing all other outputs to `type == "chat"`).

### 3.4 Locale-Safe Updater, Voice Install Integrity & Pre-Hop HTTPS Redirect Validation (`network.py`, `updater.py`, `update_preferences.py`, `voice_manager.py`, `settings_tab.py`)
- Add `build_validated_https_opener(url_validator, max_redirects=5)` in `core/infra/network.py` (HTTPS-only with `get_ssl_context()`, no `HTTPHandler`, pre-hop redirect allowlist validation, rejects userinfo and non-443 ports).
- Use `build_validated_https_opener` in `UpdateManager` (with `2 MB` metadata / `256 KB` checksum size caps and null-safe JSON parsing) and `VoiceManager._download_file_verified()`.
- In `VoiceManager`, swap `onnx_part -> onnx_dest` *before* `json_part -> json_dest` (preventing mismatched models on Windows ONNX file locks), do not swallow `OSError` when rewriting `.onnx.json` as ASCII, and reject `bool`/`<= 0` `sample_rate` or non-`dict` `espeak` in `verify_json_file()`. *(Note: pinning remote HuggingFace commit SHAs and `.onnx.json` SHA-256 digests in `voice_catalog.py` requires online asset verification and is tracked separately for the online release checklist rather than guessed offline.)*
- In `SettingsTab`, call `pref_mgr.record_check()` only when `info is not None`, snapshot `release = self._latest_release` locally, and guard download start/updates with `self._is_downloading_update` so concurrent `update_checked` signals cannot clobber an active download.
- Clean `target_dir` before extracting in `UpdateManager.extract_archive()`.
- Emit `chcp 65001 >nul` in `updater.bat`, pass `JARVIS_UPD_SRC`/`JARVIS_UPD_DST`/`JARVIS_UPD_EXE`/`JARVIS_UPD_LOG` via `subprocess.Popen(..., env=...)` instead of interpolating paths into batch text, and remove staging files on successful sync.
- Share a path-keyed module lock across `UpdatePreferenceManager` instances held across read-modify-write with unique `.tmp` filenames.

### 3.5 End-to-End Macro Manager & Plugin Validation (`macro_manager.py`, `plugin_manager.py`, `plan_builder.py`)
- Default `MacroManager.macros_path` to `get_user_plugins_dir() / "macros.yaml"` with plugin metadata (`id: "macros"`, `category: "Macros"`, `version: "1.0.0"`).
- Include original `steps` in `create_macro_from_recent()`'s prompt, strip markdown fences with regex, and sanitize through `PromptGuard.sanitize_output()` (rejecting `BLOCKED`).
- Map `StepType` to canonical Plugin DSL names on save (`OPEN_APP` → `system_open`, `COMMAND` → `system_exec`, `HOTKEY` → `keyboard_shortcut`, etc.), write atomically via `yaml.safe_dump()`, deduplicate by `intent`, and also accept `StepType` aliases in `PlanBuilder.build_plugin_plan()`.
- Protect `PluginManager` reloads/reads with `threading.RLock`, validate action `type`s and `risk_level`s during load so broken overrides fall back to built-ins, and block secret/empty `.env` expansions in `_expand_vars()`.

### 3.6 Leak-Free Packaging, CI Security, Autostart/Boot Cleanup & v1.0.0 Docs (`jarvis.spec`, `scripts/`, `release.yml`, `pyproject.toml`, `.gitignore`, `utils.py`, `main.py`, Docs)
- Allowlist `resources/*.ico`, `resources/*.png`, `resources/*.qss` and `plugins/*.yaml` in `jarvis.spec` and `scripts/build_exe.py`; fix `scripts/build_exe.py`'s corrupt 22-byte fallback ICO generator to write a valid 70-byte 1x1 32-bit ICO; exclude `.lnk`, `.vbs`, `portable.flag`, `custom_plugins/` in `scripts/create_release_zip.py`; parse `--versioned` only in `__main__`.
- Add `excludes=['pytest', '_pytest', 'mypy', 'tkinter', 'unittest', 'botocore', 'boto3', 'litellm.proxy', 'ruff', 'pre_commit', 'PyInstaller', 'setuptools']`, filter `litellm/proxy/` out of `collect_data_files('litellm')`, remove dead hidden imports (`litellm.providers`, `pyqtdarktheme`) in `jarvis.spec`, and fail loudly on missing critical `collect_data_files()`.
- Fix `.github/workflows/release.yml` to pass `${{ github.ref_name }}` via `env: RELEASE_TAG`, scope `permissions: contents: write` to the job level, and set `prerelease: ${{ contains(github.ref_name, '-') }}`.
- Declare `espeakng-loader` and `phonemizer-fork` in `pyproject.toml`, include `"scripts"` in `[tool.mypy] files`, clean unused mypy overrides, and add `portable.flag` and `.env.*` (`!.env.example`) to `.gitignore`.
- Fix `manage_autostart()` / `is_autostart_enabled_check()` in `core/shared/utils.py` (`with winreg.OpenKey`, minimal permissions, safe `launcher.vbs` unlink); in `main.py`, pass `enable_working_set_trim` to `MemoryMonitor`, close mutex via `mutex.Close()`, set `GetConsoleWindow.restype = ctypes.c_void_p`, close `stream`/`pa`/`tts_engine` before `sys.exit(1)` when `not model`, and invoke `PostMessage` only for the `"Painel do Jarvis"` Qt HWND (letting console fallback HWND fall through to Win32 restore).
- Create `CHANGELOG.md` for `v1.0.0`, update stale config keys/module paths in `README.md` and `core/AGENTS.md`, and update root `AGENTS.md` (distinguish `get_app_root()` from `%APPDATA%` helpers in Rule #8, list `tools/` and `security/`, and update `PyQt-Fluent-Widgets` → `pyside6-fluent-widgets`).

---

## 4. Safety & Verification Gate

| Check | Expected Result |
| :--- | :--- |
| `uv run ruff check` & `uv run ruff format --check` | 0 violations, 0 formatting diffs |
| `uv run mypy` | 0 errors across `core`, `main.py`, `scripts` |
| `QT_QPA_PLATFORM=offscreen uv run pytest -q --cov=core --cov-fail-under=70` | 100% pass, coverage ≥ 70% |
| Bundle inspection (`scripts/build_exe.py`) | Zero `.lnk`/`.vbs`/`.env`/`.db` in `dist/Jarvis-windows-x64.zip`; valid `SHA256SUMS.txt` |
