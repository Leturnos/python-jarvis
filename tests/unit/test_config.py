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
