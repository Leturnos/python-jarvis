import copy
import os
from pathlib import Path
from typing import Any, cast

import yaml
from dotenv import load_dotenv

from core.infra.logger_config import logger
from core.infra.presets import PRESETS, detect_recommended_preset
from core.shared.constants import DEFAULT_MODELS, DEFAULT_PROVIDER
from core.shared.paths import get_app_root, get_user_config_path

load_dotenv(get_app_root() / ".env")


def expand_env_vars(data: Any) -> Any:
    """Recursively expand environment variables in a dictionary."""
    if isinstance(data, dict):
        return {k: expand_env_vars(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [expand_env_vars(i) for i in data]
    elif isinstance(data, str):
        return os.path.expandvars(data)
    else:
        return data


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge two dictionaries, giving priority to override values."""
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_config() -> dict[str, Any]:
    """Loads application configuration, applying performance presets and config.yaml overrides."""
    yaml_path = get_user_config_path(get_app_root())
    try:
        with open(yaml_path, encoding="utf-8") as f:
            config_raw = yaml.safe_load(f) or {}
            user_config = cast(dict[str, Any], expand_env_vars(config_raw))
    except Exception as e:
        logger.error(f"Error loading config.yaml: {e}")
        user_config = {}

    profile_setting = user_config.get("performance_profile", "auto")
    if profile_setting == "auto" or profile_setting not in PRESETS:
        resolved_profile = detect_recommended_preset()
    else:
        resolved_profile = profile_setting

    preset_base = copy.deepcopy(PRESETS.get(resolved_profile, PRESETS["balanced"]))

    common_defaults = {
        "paths": {
            "data_dir": "data",
            "models_dir": "models",
        },
        "jarvis": {
            "threshold": 0.35,
            "cooldown_seconds": 2.0,
            "volume_multiplier": 1.0,
        },
        "voice_activation": {
            "mode": "hybrid",
            "volume_multiplier": 1.0,
            "cooldown_seconds": 2.5,
            "response_phrase": "Sim?",
            "completion_phrase": "Pronto!",
            "no_speech_phrase": "Desculpe, não ouvi nada.",
            "not_understood_phrase": "Desculpe, não entendi.",
            "push_to_talk": {"key": "ctrl+alt", "behavior": "hold"},
            "wake_word": {"enabled": True, "keyword": "hey_jarvis", "threshold": 0.5},
            "auto_suspend": {"fullscreen": True},
            "thresholds": {
                "silence_rms": 15.0,
                "speech_rms": 20.0,
                "max_zero_rms_frames": 500,
            },
            "timeouts": {
                "silence_end_seconds": 1.5,
                "max_listening_seconds": 10.0,
                "post_speech_guard_seconds": 0.18,
            },
            "device_index": None,
            "frames_per_buffer": 1280,
        },
        "command_palette": {
            "key": "ctrl+shift+p",
        },
        "ui": {
            "confirmation_position": "top_center",
            "voice_hud_position": "bottom_center",
        },
        "notifications": {
            "mode": "hybrid",
            "voice_progress_toasts": False,
        },
        "llm": {
            "active_provider": DEFAULT_PROVIDER,
            "timeout_seconds": 5.0,
            "num_retries": 0,
            "providers": {
                "gemini": {"model": DEFAULT_MODELS["gemini"]},
                "openai": {"model": DEFAULT_MODELS["openai"]},
                "anthropic": {"model": DEFAULT_MODELS["anthropic"]},
                "deepseek": {"model": DEFAULT_MODELS["deepseek"]},
                "openrouter": {"model": DEFAULT_MODELS["openrouter"]},
            },
        },
        "tts": {
            "provider": "sapi5",
            "active_voice_id": "sapi5_default",
            "voice_keyword": "maria",
            "rate": 2,
            "volume": 100,
            "cooldown_seconds": 2.0,
        },
        "dry_run": {
            "enabled": True,
            "bypass_for_safe_intents": True,
            "timeout_seconds": 15,
        },
        "timeouts": {
            "process_start": 5.0,
            "window_appear": 10.0,
            "focus": 3.0,
            "focus_retries": 3,
        },
        "quotas": {
            "llm": {
                "max_requests_per_day": 100,
                "max_tokens_per_day": 500000,
            }
        },
        "ai": {
            "nlp": {
                "fuzzy_match_threshold": 0.75,
            }
        },
        "automation": {
            "cv": {
                "template_confidence_high": 0.7,
                "template_confidence_low": 0.4,
            },
            "spotify": {
                "green_hsv_lower": [55, 100, 100],
                "green_hsv_upper": [85, 255, 255],
                "header_offset": 120,
                "search_vertical_offset_ratio": 0.1,
                "search_x_ratio": 0.25,
                "search_y_ratio": 0.35,
                "playlist_play_y_ratio": 0.4,
            },
        },
        "integrations": {"warp": {"path": os.environ.get("WARP_PATH", "")}},
        "wakewords": {
            "hey_jarvis": {
                "action": "warp",
                "commands": [rf"cd {os.environ.get('PROJECT_PATH', '')}", "gemini"],
            }
        },
        "audio_cues": {
            "enabled": True,
            "debounce_ms": 200,
            "frequencies": {
                "wake": [800, 80],
                "command_recognized": [1000, 60],
                "action_completed": [1200, 100],
            },
        },
        "plugins": {
            "enabled_presets": [
                "devtools",
                "windows_system",
                "web_browsing",
                "productivity",
                "media_entertainment",
                "gaming",
            ]
        },
    }

    base_config = deep_merge(common_defaults, preset_base)
    final_config = deep_merge(base_config, user_config)
    final_config["_resolved_profile"] = resolved_profile
    return final_config


config = load_config()


def reload_config() -> dict[str, Any]:
    """Reloads the configuration from config.yaml and updates the global config dict."""
    global config
    new_config = load_config()
    config.clear()
    config.update(new_config)
    return config


def _write_yaml_lines_atomic(yaml_path: Path, lines: list[str]) -> None:
    """Atomically writes YAML lines via a sibling temp file, fsync, and os.replace."""
    tmp_path = yaml_path.with_name(yaml_path.name + ".tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, yaml_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def update_yaml_active_provider(provider_name: str) -> None:
    """Updates the active_provider entry in config.yaml while preserving file structure."""
    update_yaml_str_setting("llm", "active_provider", provider_name)


def update_yaml_weather_city(city: str) -> None:
    """Updates the default_city under tools.weather in config.yaml preserving structure."""
    update_yaml_str_setting("tools", "default_city", city, subsection="weather")


def update_yaml_performance_profile(profile_name: str) -> None:
    """Updates the performance_profile entry in config.yaml while preserving comments and structure."""
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        _write_yaml_lines_atomic(
            yaml_path, [f'performance_profile: "{profile_name}"\n']
        )
        return

    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    updated = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if (
            stripped.startswith("performance_profile:")
            and not line.startswith(" ")
            and not line.startswith("\t")
        ):
            lines[i] = f'performance_profile: "{profile_name}"\n'
            updated = True
            break

    if not updated:
        lines.insert(0, f'performance_profile: "{profile_name}"\n')

    _write_yaml_lines_atomic(yaml_path, lines)


def update_yaml_plugin_preset(
    preset_id: str, enabled: bool, list_key: str = "enabled_presets"
) -> None:
    """Updates a plugin preset list (enabled_presets or disabled_presets) in config.yaml."""
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    try:
        with open(yaml_path, encoding="utf-8") as f:
            lines = f.readlines()

        should_include = enabled if list_key == "enabled_presets" else (not enabled)
        in_plugins_block = False
        in_target_list_block = False
        plugins_idx = -1
        preset_line_idx = -1
        presets_start_idx = -1
        presets_header_indent = "  "
        presets_header_is_null = False
        last_item_idx = -1
        item_count = 0
        indent_str = "    - "

        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("plugins:") and not line.startswith((" ", "\t")):
                in_plugins_block = True
                plugins_idx = i
                continue
            elif in_plugins_block and (
                stripped
                and not line.startswith(" ")
                and not line.startswith("\t")
                and not stripped.startswith("#")
            ):
                in_plugins_block = False
                in_target_list_block = False

            if in_plugins_block:
                if stripped.startswith(f"{list_key}:"):
                    in_target_list_block = True
                    presets_start_idx = i
                    presets_header_indent = line[: len(line) - len(line.lstrip())]
                    rest = stripped[len(f"{list_key}:") :].strip()
                    if rest.startswith("[") and rest.endswith("]"):
                        items = [
                            x.strip().strip("'\"")
                            for x in rest[1:-1].split(",")
                            if x.strip()
                        ]
                        if should_include and preset_id not in items:
                            items.append(preset_id)
                        elif not should_include and preset_id in items:
                            items.remove(preset_id)
                        lines[i] = (
                            f"{presets_header_indent}{list_key}: [{', '.join(repr(x) for x in items)}]\n"
                        )
                        _write_yaml_lines_atomic(yaml_path, lines)
                        return
                    if rest.lower() in ("null", "~"):
                        presets_header_is_null = True
                    continue
                elif in_target_list_block:
                    if stripped.startswith("-"):
                        item_count += 1
                        last_item_idx = i
                        indent_str = line[: line.index("-") + 2]
                        val = stripped.lstrip("-").strip().strip('"').strip("'")
                        if val == preset_id:
                            preset_line_idx = i
                    elif stripped and not stripped.startswith("#"):
                        in_target_list_block = False

        if not should_include and preset_line_idx != -1:
            lines.pop(preset_line_idx)
            if item_count == 1 and presets_start_idx != -1:
                lines[presets_start_idx] = f"{presets_header_indent}{list_key}: []\n"
        elif should_include and preset_line_idx == -1:
            if not indent_str.endswith(" "):
                indent_str += " "
            new_line = f'{indent_str}"{preset_id}"\n'
            if last_item_idx != -1:
                if not lines[last_item_idx].endswith("\n"):
                    lines[last_item_idx] += "\n"
                lines.insert(last_item_idx + 1, new_line)
            elif presets_start_idx != -1:
                if presets_header_is_null:
                    lines[presets_start_idx] = f"{presets_header_indent}{list_key}:\n"
                elif not lines[presets_start_idx].endswith("\n"):
                    lines[presets_start_idx] += "\n"
                lines.insert(presets_start_idx + 1, new_line)
            elif plugins_idx != -1:
                if not lines[plugins_idx].endswith("\n"):
                    lines[plugins_idx] += "\n"
                lines.insert(plugins_idx + 1, f"  {list_key}:\n{new_line}")
            else:
                lines.append(f"\nplugins:\n  {list_key}:\n")
                lines.append(new_line)

        _write_yaml_lines_atomic(yaml_path, lines)
    except Exception as e:
        logger.error(
            f"Failed to update plugin preset '{preset_id}' in config.yaml: {e}"
        )


def update_yaml_ui_position(key_name: str, position: str) -> None:
    """Updates confirmation_position or voice_hud_position under ui in config.yaml."""
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    in_ui_block = False
    updated = False
    ui_line_idx = -1

    for i, line in enumerate(lines):
        stripped = line.strip()
        indent_len = len(line) - len(line.lstrip())
        if stripped.startswith("ui:") and indent_len == 0:
            in_ui_block = True
            ui_line_idx = i
        elif in_ui_block and stripped.startswith(f"{key_name}:"):
            indent = line[:indent_len]
            lines[i] = f'{indent}{key_name}: "{position}"\n'
            updated = True
            break
        elif (
            in_ui_block
            and indent_len == 0
            and stripped
            and not stripped.startswith("#")
        ):
            in_ui_block = False

    if not updated:
        if ui_line_idx != -1:
            lines.insert(ui_line_idx + 1, f'  {key_name}: "{position}"\n')
        else:
            lines.append(f'\nui:\n  {key_name}: "{position}"\n')

    _write_yaml_lines_atomic(yaml_path, lines)


def update_yaml_voice_mode(mode: str) -> None:
    """Updates voice_activation.mode in config.yaml while preserving comments."""
    update_yaml_str_setting("voice_activation", "mode", mode)


def update_yaml_bool_setting(
    section: str, key: str, value: bool, subsection: str | None = None
) -> None:
    """Updates a boolean key inside a section (and optional subsection) in config.yaml."""
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    bool_val = bool(value)
    bool_str = "true" if bool_val else "false"
    in_section = False
    in_subsection = subsection is None
    sub_indent = None
    updated = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        indent_len = len(line) - len(line.lstrip())

        if stripped.startswith(f"{section}:") and indent_len == 0:
            in_section = True
            in_subsection = subsection is None
            sub_indent = None
        elif (
            in_section and indent_len == 0 and stripped and not stripped.startswith("#")
        ):
            in_section = False
            in_subsection = False
        elif in_section:
            if subsection:
                if stripped.startswith(f"{subsection}:") and indent_len > 0:
                    in_subsection = True
                    sub_indent = indent_len
                elif (
                    in_subsection
                    and sub_indent is not None
                    and indent_len <= sub_indent
                    and stripped
                    and not stripped.startswith("#")
                ):
                    in_subsection = False

            if in_subsection and stripped.startswith(f"{key}:"):
                indent = line[:indent_len]
                comment = ""
                if "#" in line:
                    hash_pos = line.index("#")
                    comment = "  " + line[hash_pos:].rstrip()
                lines[i] = f"{indent}{key}: {bool_str}{comment}\n"
                updated = True
                break

    if not updated:
        sec_idx = None
        subsec_idx = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent_len = len(line) - len(line.lstrip())
            if stripped.startswith(f"{section}:") and indent_len == 0:
                sec_idx = i
                break

        if sec_idx is not None:
            if subsection:
                for j in range(sec_idx + 1, len(lines)):
                    curr_line = lines[j]
                    stripped_line = curr_line.strip()
                    line_ind = len(curr_line) - len(curr_line.lstrip())
                    if (
                        line_ind == 0
                        and stripped_line
                        and not stripped_line.startswith("#")
                    ):
                        break
                    if stripped_line.startswith(f"{subsection}:") and line_ind > 0:
                        subsec_idx = j
                        break
                if subsec_idx is not None:
                    lines.insert(subsec_idx + 1, f"    {key}: {bool_str}\n")
                else:
                    lines.insert(
                        sec_idx + 1, f"  {subsection}:\n    {key}: {bool_str}\n"
                    )
            else:
                lines.insert(sec_idx + 1, f"  {key}: {bool_str}\n")
        else:
            lines.append(f"\n{section}:\n")
            if subsection:
                lines.append(f"  {subsection}:\n    {key}: {bool_str}\n")
            else:
                lines.append(f"  {key}: {bool_str}\n")

    _write_yaml_lines_atomic(yaml_path, lines)

    try:
        target = config.setdefault(section, {})
        if subsection:
            target = target.setdefault(subsection, {})
        target[key] = bool_val
    except Exception as e:
        logger.warning(f"Failed to update in-memory config for {section}.{key}: {e}")


def update_yaml_str_setting(
    section: str, key: str, value: str, subsection: str | None = None
) -> None:
    """Updates a string key inside a section (and optional subsection) in config.yaml preserving comments."""
    clean_val = value.strip().strip("\"'").replace('"', '\\"')
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    in_section = False
    in_subsection = subsection is None
    sub_indent = None
    updated = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        indent_len = len(line) - len(line.lstrip())

        if stripped.startswith(f"{section}:") and indent_len == 0:
            in_section = True
            in_subsection = subsection is None
            sub_indent = None
        elif (
            in_section and indent_len == 0 and stripped and not stripped.startswith("#")
        ):
            in_section = False
            in_subsection = False
        elif in_section:
            if subsection:
                if stripped.startswith(f"{subsection}:") and indent_len > 0:
                    in_subsection = True
                    sub_indent = indent_len
                elif (
                    in_subsection
                    and sub_indent is not None
                    and indent_len <= sub_indent
                    and stripped
                    and not stripped.startswith("#")
                ):
                    in_subsection = False

            if in_subsection and stripped.startswith(f"{key}:"):
                indent = line[:indent_len]
                comment = ""
                if "#" in line:
                    hash_pos = line.index("#")
                    comment = "  " + line[hash_pos:].rstrip()
                lines[i] = f'{indent}{key}: "{clean_val}"{comment}\n'
                updated = True
                break

    if updated:
        _write_yaml_lines_atomic(yaml_path, lines)
    else:
        # Fallback insertion: find section or append
        sec_idx = None
        subsec_idx = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent_len = len(line) - len(line.lstrip())
            if stripped.startswith(f"{section}:") and indent_len == 0:
                sec_idx = i
                break

        if sec_idx is not None:
            if subsection:
                for j in range(sec_idx + 1, len(lines)):
                    curr_line = lines[j]
                    stripped_line = curr_line.strip()
                    line_ind = len(curr_line) - len(curr_line.lstrip())
                    if (
                        line_ind == 0
                        and stripped_line
                        and not stripped_line.startswith("#")
                    ):
                        break
                    if stripped_line.startswith(f"{subsection}:") and line_ind > 0:
                        subsec_idx = j
                        break
                if subsec_idx is not None:
                    lines.insert(subsec_idx + 1, f'    {key}: "{clean_val}"\n')
                else:
                    lines.insert(
                        sec_idx + 1, f'  {subsection}:\n    {key}: "{clean_val}"\n'
                    )
            else:
                lines.insert(sec_idx + 1, f'  {key}: "{clean_val}"\n')
        else:
            lines.append(f"\n{section}:\n")
            if subsection:
                lines.append(f'  {subsection}:\n    {key}: "{clean_val}"\n')
            else:
                lines.append(f'  {key}: "{clean_val}"\n')

        _write_yaml_lines_atomic(yaml_path, lines)

    # Update in-memory config dict
    try:
        target = config.setdefault(section, {})
        if subsection:
            target = target.setdefault(subsection, {})
        target[key] = clean_val
    except Exception as e:
        logger.warning(f"Failed to update in-memory config for {section}.{key}: {e}")


def update_yaml_notes_dir(markdown_dir: str) -> None:
    """Updates tools.notes.markdown_dir in config.yaml."""
    update_yaml_str_setting("tools", "markdown_dir", markdown_dir, subsection="notes")


def update_yaml_calendar_url(ics_url: str) -> None:
    """Updates tools.calendar.ics_url in config.yaml."""
    update_yaml_str_setting("tools", "ics_url", ics_url, subsection="calendar")


def update_yaml_float_setting(
    section: str,
    key: str,
    value: float,
    subsection: str | None = None,
    precision: int = 2,
) -> None:
    """Updates a float key inside a section (and optional subsection) in config.yaml preserving comments."""
    float_val = float(value)
    formatted_val = f"{float_val:.{precision}f}"
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    in_section = False
    in_subsection = subsection is None
    sub_indent = None
    updated = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        indent_len = len(line) - len(line.lstrip())

        if stripped.startswith(f"{section}:") and indent_len == 0:
            in_section = True
            in_subsection = subsection is None
            sub_indent = None
        elif (
            in_section and indent_len == 0 and stripped and not stripped.startswith("#")
        ):
            in_section = False
            in_subsection = False
        elif in_section:
            if subsection:
                if stripped.startswith(f"{subsection}:") and indent_len > 0:
                    in_subsection = True
                    sub_indent = indent_len
                elif (
                    in_subsection
                    and sub_indent is not None
                    and indent_len <= sub_indent
                    and stripped
                    and not stripped.startswith("#")
                ):
                    in_subsection = False

            if in_subsection and stripped.startswith(f"{key}:"):
                indent = line[:indent_len]
                comment = ""
                if "#" in line:
                    hash_pos = line.index("#")
                    comment = "  " + line[hash_pos:].rstrip()
                lines[i] = f"{indent}{key}: {formatted_val}{comment}\n"
                updated = True
                break

    if updated:
        _write_yaml_lines_atomic(yaml_path, lines)
    else:
        # Fallback insertion
        sec_idx = None
        subsec_idx = None
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent_len = len(line) - len(line.lstrip())
            if stripped.startswith(f"{section}:") and indent_len == 0:
                sec_idx = i
                break

        if sec_idx is not None:
            if subsection:
                for j in range(sec_idx + 1, len(lines)):
                    curr_line = lines[j]
                    stripped_line = curr_line.strip()
                    line_ind = len(curr_line) - len(curr_line.lstrip())
                    if (
                        line_ind == 0
                        and stripped_line
                        and not stripped_line.startswith("#")
                    ):
                        break
                    if stripped_line.startswith(f"{subsection}:") and line_ind > 0:
                        subsec_idx = j
                        break
                if subsec_idx is not None:
                    lines.insert(subsec_idx + 1, f"    {key}: {formatted_val}\n")
                else:
                    lines.insert(
                        sec_idx + 1, f"  {subsection}:\n    {key}: {formatted_val}\n"
                    )
            else:
                lines.insert(sec_idx + 1, f"  {key}: {formatted_val}\n")
        else:
            lines.append(f"\n{section}:\n")
            if subsection:
                lines.append(f"  {subsection}:\n    {key}: {formatted_val}\n")
            else:
                lines.append(f"  {key}: {formatted_val}\n")

        _write_yaml_lines_atomic(yaml_path, lines)

    # Update in-memory config dict
    try:
        target = config.setdefault(section, {})
        if subsection:
            target = target.setdefault(subsection, {})
        target[key] = float_val
    except Exception as e:
        logger.warning(f"Failed to update in-memory config for {section}.{key}: {e}")


def update_yaml_device_index(device_index: int | None) -> None:
    """Updates the device_index setting under voice_activation in config.yaml."""
    val_str = "null" if device_index is None else str(int(device_index))
    yaml_path = get_user_config_path(get_app_root())
    if not yaml_path.exists():
        return
    with open(yaml_path, encoding="utf-8") as f:
        lines = f.readlines()

    in_section = False
    updated = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        indent_len = len(line) - len(line.lstrip())

        if stripped.startswith("voice_activation:") and indent_len == 0:
            in_section = True
        elif (
            in_section and indent_len == 0 and stripped and not stripped.startswith("#")
        ):
            in_section = False
        elif in_section:
            if stripped.startswith("device_index:"):
                indent = line[:indent_len]
                comment = ""
                if "#" in line:
                    hash_pos = line.index("#")
                    comment = "  " + line[hash_pos:].rstrip()
                lines[i] = f"{indent}device_index: {val_str}{comment}\n"
                updated = True
                break

    if updated:
        _write_yaml_lines_atomic(yaml_path, lines)
    else:
        # Fallback insertion under voice_activation
        inserted = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            indent_len = len(line) - len(line.lstrip())
            if stripped.startswith("voice_activation:") and indent_len == 0:
                lines.insert(i + 1, f"  device_index: {val_str}\n")
                inserted = True
                break
        if not inserted:
            lines.append(f"\nvoice_activation:\n  device_index: {val_str}\n")
        _write_yaml_lines_atomic(yaml_path, lines)

    try:
        config.setdefault("voice_activation", {})["device_index"] = device_index
    except Exception as e:
        logger.warning(
            f"Failed to update in-memory config for voice_activation.device_index: {e}"
        )


def update_yaml_int_setting(
    section: str,
    key: str,
    value: int,
    subsection: str | None = None,
) -> None:
    """Updates an integer key inside a section in config.yaml preserving comments."""
    int_val = int(value)
    update_yaml_float_setting(
        section=section,
        key=key,
        value=float(int_val),
        subsection=subsection,
        precision=0,
    )
    try:
        target = config.setdefault(section, {})
        if subsection:
            target = target.setdefault(subsection, {})
        target[key] = int_val
    except Exception as e:
        logger.warning(f"Failed to update in-memory config for {section}.{key}: {e}")
