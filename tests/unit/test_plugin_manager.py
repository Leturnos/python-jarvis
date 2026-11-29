import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from core.infra.config import update_yaml_plugin_preset
from core.plugins.plugin_manager import PluginManager, find_unresolved_env_vars


@pytest.fixture
def temp_plugins_dir():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)

        # Create sample plugin 1
        p1 = {
            "id": "sample_system",
            "name": "Sample System",
            "description": "System shortcuts",
            "category": "Sistema",
            "version": "1.0.0",
            "commands": [
                {
                    "intent": "open_calc",
                    "description": "Opens Calculator",
                    "phrases": ["open calculator", "calc"],
                    "risk_level": "safe",
                    "actions": [{"type": "system_open", "target": "calc:"}],
                }
            ],
        }
        with open(tmp_path / "sample_system.yaml", "w", encoding="utf-8") as f:
            yaml.dump(p1, f)

        # Create sample plugin 2
        p2 = {
            "id": "sample_dev",
            "name": "Sample Dev",
            "description": "Dev automations",
            "category": "Dev",
            "version": "1.0.0",
            "commands": [
                {
                    "intent": "run_tests",
                    "description": "Runs test suite",
                    "phrases": ["run tests", "pytest"],
                    "risk_level": "safe",
                    "actions": [{"type": "type_and_enter", "text": "pytest"}],
                }
            ],
        }
        with open(tmp_path / "sample_dev.yaml", "w", encoding="utf-8") as f:
            yaml.dump(p2, f)

        yield tmp_path


def test_plugin_discovery_and_metadata(temp_plugins_dir):
    with patch(
        "core.plugins.plugin_manager.config",
        {"plugins": {"enabled_presets": ["sample_system", "sample_dev"]}},
    ):
        pm = PluginManager(plugins_dir=temp_plugins_dir)
        available = pm.get_available_plugins()
        assert len(available) == 2

        ids = {p["id"] for p in available}
        assert ids == {"sample_system", "sample_dev"}

        intents = pm.get_intents()
        intent_names = {i["intent"] for i in intents}
        assert intent_names == {"open_calc", "run_tests"}


def test_plugin_toggle_disabled(temp_plugins_dir):
    mock_config = {"plugins": {"enabled_presets": ["sample_system", "sample_dev"]}}
    with (
        patch("core.plugins.plugin_manager.config", mock_config),
        patch(
            "core.plugins.plugin_manager.update_yaml_plugin_preset"
        ) as mock_update_yaml,
    ):
        pm = PluginManager(plugins_dir=temp_plugins_dir)
        assert pm.is_plugin_enabled("sample_dev") is True

        listener = MagicMock()
        pm.register_change_listener(listener)

        # Disable sample_dev
        pm.set_plugin_enabled("sample_dev", False)

        mock_update_yaml.assert_called_with("sample_dev", False)
        listener.assert_called_once()
        assert pm.is_plugin_enabled("sample_dev") is False

        # Only sample_system intents should remain
        active_intents = [i["intent"] for i in pm.get_intents()]
        assert "open_calc" in active_intents
        assert "run_tests" not in active_intents

        # Actions for disabled intent should return None
        assert pm.get_actions_for_intent("run_tests") is None
        assert pm.get_actions_for_intent("open_calc") is not None


def test_plugin_toggle_re_enable(temp_plugins_dir):
    mock_config = {"plugins": {"enabled_presets": ["sample_system"]}}
    with (
        patch("core.plugins.plugin_manager.config", mock_config),
        patch("core.plugins.plugin_manager.update_yaml_plugin_preset"),
    ):
        pm = PluginManager(plugins_dir=temp_plugins_dir)
        assert pm.is_plugin_enabled("sample_dev") is False
        assert "run_tests" not in [i["intent"] for i in pm.get_intents()]

        # Re-enable sample_dev
        pm.set_plugin_enabled("sample_dev", True)
        assert pm.is_plugin_enabled("sample_dev") is True

        active_intents = [i["intent"] for i in pm.get_intents()]
        assert "run_tests" in active_intents
        assert pm.get_actions_for_intent("run_tests") == [
            {"type": "type_and_enter", "text": "pytest"}
        ]


def test_update_yaml_plugin_preset(tmp_path):
    config_file = tmp_path / "config.yaml"
    initial_content = {
        "llm": {"active_provider": "gemini"},
        "plugins": {"enabled_presets": ["devtools", "windows_system"]},
    }
    with open(config_file, "w", encoding="utf-8") as f:
        yaml.dump(initial_content, f)

    with patch("core.infra.config.get_app_root", return_value=tmp_path):
        # Disable windows_system
        update_yaml_plugin_preset("windows_system", False)
        with open(config_file, encoding="utf-8") as f:
            updated = yaml.safe_load(f)
        assert "windows_system" not in updated["plugins"]["enabled_presets"]
        assert "devtools" in updated["plugins"]["enabled_presets"]

        # Re-enable windows_system
        update_yaml_plugin_preset("windows_system", True)
        with open(config_file, encoding="utf-8") as f:
            updated_again = yaml.safe_load(f)
        assert "windows_system" in updated_again["plugins"]["enabled_presets"]


def test_official_presets_loaded_in_project():
    from core.plugins.plugin_manager import plugin_manager

    available = plugin_manager.get_available_plugins()
    available_ids = {p["id"] for p in available}

    expected = {
        "devtools",
        "windows_system",
        "web_browsing",
        "productivity",
        "media_entertainment",
        "gaming",
    }
    assert expected.issubset(available_ids)

    # Check that commands are loaded and have phrases
    intents = plugin_manager.get_intents()
    assert len(intents) >= 20

    intent_map = {i["intent"]: i for i in intents}
    assert "bloquear_computador" in intent_map
    assert intent_map["bloquear_computador"]["risk_level"] == "dangerous"
    assert "fechar_tudo" not in intent_map
    assert "abrir_youtube" in intent_map
    assert "mutar_som" in intent_map
    assert "abrir_steam" in intent_map
    assert "abrir_vscode" in intent_map


def test_find_unresolved_env_vars_collects_nested_sorted_unique():
    actions = [
        {"type": "system_open", "target": "${WARP_PATH}"},
        {"type": "type_and_enter", "text": "cd ${PROJECT_PATH} && echo ${WARP_PATH}"},
        {"type": "wait", "duration": 1},
    ]
    assert find_unresolved_env_vars(actions) == ["PROJECT_PATH", "WARP_PATH"]


def test_intent_with_unresolved_env_var_is_skipped(tmp_path, monkeypatch):
    monkeypatch.delenv("WARP_PATH", raising=False)
    (tmp_path / "p.yaml").write_text(
        'id: "p"\ncommands:\n'
        '  - intent: "open_term"\n'
        "    actions:\n"
        '      - type: "system_open"\n'
        '        target: "${WARP_PATH}"\n'
        '  - intent: "ok"\n'
        "    actions:\n"
        '      - type: "wait"\n'
        "        duration: 1\n",
        encoding="utf-8",
    )
    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(tmp_path)
    assert "open_term" not in pm.intents and "ok" in pm.intents
    assert pm.available_plugins["p"]["missing_env"] == ["WARP_PATH"]


def test_user_plugin_overrides_builtin_with_same_id(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "a"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (builtin_dir / "other.yaml").write_text(
        'id: "other"\nname: "Other"\ncommands:\n'
        '  - intent: "keep_me"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "User Dev"\ncommands:\n'
        '  - intent: "b"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)

    assert "b" in pm.intents
    assert "a" not in pm.intents
    assert "keep_me" in pm.intents
    assert pm.available_plugins["devtools"]["source"] == "user"
    assert pm.available_plugins["other"]["source"] == "builtin"


def test_new_user_plugin_is_enabled_by_default_and_can_be_disabled(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Dev"\ncommands:\n'
        '  - intent: "dev_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "meu_projeto.yaml").write_text(
        'id: "meu_projeto"\nname: "Meu Projeto"\ncommands:\n'
        '  - intent: "abrir_meu_projeto"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )

    mock_cfg = {"plugins": {"enabled_presets": ["devtools"]}}
    with (
        patch("core.plugins.plugin_manager.config", mock_cfg),
        patch(
            "core.plugins.plugin_manager.update_yaml_plugin_preset"
        ) as mock_update_yaml,
    ):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        assert pm.available_plugins["meu_projeto"]["is_enabled"] is True
        assert "abrir_meu_projeto" in pm.intents

        pm.set_plugin_enabled("meu_projeto", False)
        assert pm.available_plugins["meu_projeto"]["is_enabled"] is False
        assert "abrir_meu_projeto" not in pm.intents
        mock_update_yaml.assert_called_with(
            "meu_projeto", False, list_key="disabled_presets"
        )

        pm.set_plugin_enabled("meu_projeto", True)
        assert pm.available_plugins["meu_projeto"]["is_enabled"] is True
        assert "abrir_meu_projeto" in pm.intents
        mock_update_yaml.assert_called_with(
            "meu_projeto", True, list_key="disabled_presets"
        )

        # Simulate YAML safe_load returning None for an empty disabled_presets key
        mock_cfg["plugins"]["disabled_presets"] = None
        pm.set_plugin_enabled("meu_projeto", False)
        assert pm.available_plugins["meu_projeto"]["is_enabled"] is False
        assert mock_cfg["plugins"]["disabled_presets"] == ["meu_projeto"]
