from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest
import yaml

from core.infra.config import (
    _write_yaml_lines_atomic,
    deep_merge,
    load_config,
    update_yaml_active_provider,
    update_yaml_bool_setting,
    update_yaml_voice_mode,
    update_yaml_weather_city,
)


def test_deep_merge():
    base = {
        "stt": {"model_size": "tiny", "language": "pt"},
        "timing": {"delay": 0.5},
    }
    override = {"stt": {"model_size": "base"}, "custom": "value"}
    result = deep_merge(base, override)
    assert result["stt"]["model_size"] == "base"
    assert result["stt"]["language"] == "pt"
    assert result["timing"]["delay"] == 0.5
    assert result["custom"] == "value"


def test_load_config_with_preset():
    yaml_content = yaml.dump(
        {
            "performance_profile": "ultra_economic",
            "stt": {"language": "en"},  # Override language
        }
    )
    with patch("builtins.open", mock_open(read_data=yaml_content)):
        cfg = load_config()
        assert cfg["performance_profile"] == "ultra_economic"
        assert cfg["stt"]["model_size"] == "tiny"
        assert cfg["stt"]["auto_unload_seconds"] == 30
        assert cfg["stt"]["language"] == "en"  # Overridden!


def test_load_config_auto_preset():
    yaml_content = yaml.dump({"performance_profile": "auto"})
    with (
        patch("builtins.open", mock_open(read_data=yaml_content)),
        patch(
            "core.infra.config.detect_recommended_preset",
            return_value="performance",
        ),
    ):
        cfg = load_config()
        assert cfg["performance_profile"] == "auto"
        assert cfg["_resolved_profile"] == "performance"
        assert cfg["stt"]["model_size"] == "base"
        assert cfg["stt"]["auto_unload_seconds"] == 0


def test_command_palette_config_defaults():
    with patch("builtins.open", mock_open(read_data="")):
        cfg = load_config()
        assert "command_palette" in cfg
        assert cfg["command_palette"]["key"] == "ctrl+shift+p"


def test_load_config_uses_get_user_config_path():
    with (
        patch(
            "core.infra.config.get_user_config_path",
            return_value=Path("/test/app/root/config.yaml"),
        ) as mock_cfg_path,
        patch("builtins.open", mock_open(read_data="{}")) as mock_file,
    ):
        load_config()
        mock_cfg_path.assert_called()
        mock_file.assert_called_with(
            Path("/test/app/root/config.yaml"), encoding="utf-8"
        )


def test_update_yaml_weather_city(tmp_path: Path):
    config_file = tmp_path / "config.yaml"
    initial_yaml = """# Config
tools:
  weather:
    enabled: true
    default_city: "Curitiba"
    timeout_seconds: 5.0
"""
    config_file.write_text(initial_yaml, encoding="utf-8")

    with patch("core.infra.config.get_user_config_path", return_value=config_file):
        update_yaml_weather_city("São Paulo")

    updated = config_file.read_text(encoding="utf-8")
    assert 'default_city: "São Paulo"' in updated
    assert "timeout_seconds: 5.0" in updated

    # Test that surrounding or internal quotes are sanitized and do not corrupt YAML
    with patch("core.infra.config.get_user_config_path", return_value=config_file):
        update_yaml_weather_city('"Rio de Janeiro"')

    updated_quoted = config_file.read_text(encoding="utf-8")
    assert 'default_city: "Rio de Janeiro"' in updated_quoted
    parsed = yaml.safe_load(updated_quoted)
    assert parsed["tools"]["weather"]["default_city"] == "Rio de Janeiro"


@pytest.fixture
def patched_cfg_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "config.yaml"
    monkeypatch.setattr(
        "core.infra.config.get_user_config_path", lambda _root=None: cfg
    )
    return cfg


def test_update_active_provider_inserts_missing_key(patched_cfg_path: Path):
    patched_cfg_path.write_text(
        "llm:\n  providers:\n    gemini:\n      model: x\n", encoding="utf-8"
    )
    update_yaml_active_provider("openai")
    assert (
        yaml.safe_load(patched_cfg_path.read_text("utf-8"))["llm"]["active_provider"]
        == "openai"
    )


def test_update_weather_city_inserts_missing_key(patched_cfg_path: Path):
    patched_cfg_path.write_text(
        "tools:\n  calculator:\n    enabled: true\n", encoding="utf-8"
    )
    update_yaml_weather_city("Curitiba")
    data = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data["tools"]["weather"]["default_city"] == "Curitiba"


def test_update_voice_mode_inserts_missing_key(patched_cfg_path: Path):
    patched_cfg_path.write_text(
        "voice_activation:\n  volume_multiplier: 1.0\n", encoding="utf-8"
    )
    update_yaml_voice_mode("push_to_talk")
    data = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data["voice_activation"]["mode"] == "push_to_talk"


def test_update_bool_setting_inserts_missing_key(patched_cfg_path: Path):
    patched_cfg_path.write_text("voice_activation:\n  mode: hybrid\n", encoding="utf-8")
    update_yaml_bool_setting(
        "voice_activation", "lock_screen", False, subsection="auto_suspend"
    )
    data = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data["voice_activation"]["auto_suspend"]["lock_screen"] is False


def test_atomic_write_keeps_original_when_replace_fails(
    patched_cfg_path: Path, monkeypatch: pytest.MonkeyPatch
):
    patched_cfg_path.write_text('llm:\n  active_provider: "gemini"\n', encoding="utf-8")
    monkeypatch.setattr(
        "core.infra.config.os.replace", MagicMock(side_effect=OSError("locked"))
    )
    with pytest.raises(OSError):
        update_yaml_active_provider("openai")
    assert 'active_provider: "gemini"' in patched_cfg_path.read_text("utf-8")


def test_update_preserves_comments(patched_cfg_path: Path):
    patched_cfg_path.write_text(
        '# header\nllm:\n  active_provider: "gemini"  # comment\n', encoding="utf-8"
    )
    update_yaml_active_provider("openai")
    text = patched_cfg_path.read_text("utf-8")
    assert "# header" in text and "# comment" in text


def test_write_yaml_lines_atomic_cleans_up_tmp_file_on_success(tmp_path: Path):
    target = tmp_path / "config.yaml"
    _write_yaml_lines_atomic(target, ["a: 1\n"])
    assert target.read_text("utf-8") == "a: 1\n"
    assert not target.with_name("config.yaml.tmp").exists()


def test_update_yaml_plugin_preset_disabled_list_inserts_and_removes(
    patched_cfg_path: Path,
):
    from core.infra.config import update_yaml_plugin_preset

    patched_cfg_path.write_text(
        'plugins:\n  enabled_presets:\n    - "devtools"\n', encoding="utf-8"
    )
    update_yaml_plugin_preset("meu_projeto", False, list_key="disabled_presets")
    data = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data["plugins"]["disabled_presets"] == ["meu_projeto"]
    assert data["plugins"]["enabled_presets"] == ["devtools"]

    update_yaml_plugin_preset("meu_projeto", True, list_key="disabled_presets")
    data_after = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data_after["plugins"]["disabled_presets"] == []

    # Re-disabling after emptying must work cleanly
    update_yaml_plugin_preset("meu_projeto", False, list_key="disabled_presets")
    data_re_disabled = yaml.safe_load(patched_cfg_path.read_text("utf-8"))
    assert data_re_disabled["plugins"]["disabled_presets"] == ["meu_projeto"]


def test_update_yaml_str_setting_escapes_windows_backslashes_and_newlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from core.infra.config import config, update_yaml_str_setting

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text('tools:\n  notes:\n    markdown_dir: ""\n', encoding="utf-8")
    monkeypatch.setattr(
        "core.infra.config.get_user_config_path", lambda _root=None: cfg_file
    )
    win_path = r"C:\Users\Joao\Documents\Obsidian"
    update_yaml_str_setting("tools", "markdown_dir", win_path, subsection="notes")
    loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert loaded["tools"]["notes"]["markdown_dir"] == win_path
    assert config["tools"]["notes"]["markdown_dir"] == win_path

    multiline = 'line1\nline2\\end "quoted"'
    update_yaml_str_setting("tools", "markdown_dir", multiline, subsection="notes")
    loaded_ml = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert loaded_ml["tools"]["notes"]["markdown_dir"] == multiline
    assert config["tools"]["notes"]["markdown_dir"] == multiline


def test_update_yaml_str_setting_preserves_hash_inside_quoted_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from core.infra.config import update_yaml_str_setting

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        'tools:\n  calendar:\n    ics_url: "https://ex.com/a#frag"  # cal\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "core.infra.config.get_user_config_path", lambda _root=None: cfg_file
    )
    update_yaml_str_setting(
        "tools", "ics_url", "https://ex.com/b#v2", subsection="calendar"
    )
    raw = cfg_file.read_text(encoding="utf-8")
    assert raw == 'tools:\n  calendar:\n    ics_url: "https://ex.com/b#v2"  # cal\n'
    assert yaml.safe_load(raw)["tools"]["calendar"]["ics_url"] == "https://ex.com/b#v2"


def test_update_yaml_bool_does_not_overwrite_nested_subsection_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "voice_activation:\n  wake_word:\n    enabled: true\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        "core.infra.config.get_user_config_path", lambda _root=None: cfg_file
    )
    update_yaml_bool_setting("voice_activation", "enabled", False)
    loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert loaded["voice_activation"]["wake_word"]["enabled"] is True
    assert loaded["voice_activation"]["enabled"] is False


def test_load_config_handles_non_dict_yaml_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("- not\n- a\n- dict\n", encoding="utf-8")
    monkeypatch.setattr(
        "core.infra.config.get_user_config_path", lambda _root=None: cfg_file
    )
    cfg = load_config()
    assert isinstance(cfg, dict)
    assert "llm" in cfg


def test_load_non_secret_dotenv_skips_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os

    from core.infra.config import _load_non_secret_dotenv

    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=sk-secret\n"
        "GITHUB_TOKEN=ghp-secret\n"
        "APP_SECRET=shh\n"
        "DB_PASSWORD=pw\n"
        "JARVIS_TEST_NON_SECRET_VAR=hello_world\n",
        encoding="utf-8",
    )
    for k in (
        "OPENAI_API_KEY",
        "GITHUB_TOKEN",
        "APP_SECRET",
        "DB_PASSWORD",
        "JARVIS_TEST_NON_SECRET_VAR",
    ):
        monkeypatch.delenv(k, raising=False)

    _load_non_secret_dotenv(env_file)

    assert "OPENAI_API_KEY" not in os.environ
    assert "GITHUB_TOKEN" not in os.environ
    assert "APP_SECRET" not in os.environ
    assert "DB_PASSWORD" not in os.environ
    assert os.environ.get("JARVIS_TEST_NON_SECRET_VAR") == "hello_world"


def test_extract_trailing_comment_quote_aware():
    from core.infra.config import _extract_trailing_comment

    assert (
        _extract_trailing_comment('    ics_url: "https://ex.com/a#frag"  # cal\n')
        == "  # cal"
    )
    assert _extract_trailing_comment('    ics_url: "https://ex.com/a#frag"\n') == ""
    assert (
        _extract_trailing_comment('    msg: "say \\"hi\\"#x"  # keep\n') == "  # keep"
    )
    assert (
        _extract_trailing_comment("    url: 'https://ex.com/#a'  # single\n")
        == "  # single"
    )


def test_write_yaml_lines_atomic_cleans_up_pid_tid_tmp(tmp_path: Path):
    target = tmp_path / "config.yaml"
    _write_yaml_lines_atomic(target, ["a: 1\n"])
    assert target.read_text("utf-8") == "a: 1\n"
    assert list(tmp_path.glob("*.tmp")) == []
