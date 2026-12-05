import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from core.infra.config import update_yaml_plugin_preset
from core.plugins.plugin_manager import (
    PluginManager,
    ensure_user_plugins_readme,
    find_unresolved_env_vars,
)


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


def test_ensure_user_plugins_readme_creates_guide_without_overwriting(tmp_path):
    user_dir = tmp_path / "user_plugins"

    readme_path = ensure_user_plugins_readme(user_dir)

    assert readme_path == user_dir / "LEIA-ME.txt"
    assert readme_path.exists()
    content = readme_path.read_text(encoding="utf-8")
    assert "commands:" in content
    assert "phrases:" in content
    assert "id:" in content
    assert "Recarregar" in content

    # Existing file must never be overwritten
    custom_note = "Minhas anotações pessoais"
    readme_path.write_text(custom_note, encoding="utf-8")
    second_path = ensure_user_plugins_readme(user_dir)
    assert second_path == readme_path
    assert readme_path.read_text(encoding="utf-8") == custom_note


def test_load_plugins_seeds_readme_in_empty_user_dir_and_ignores_txt(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Dev"\ncommands:\n'
        '  - intent: "dev_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)

    assert (user_dir / "LEIA-ME.txt").exists()
    assert list(pm.available_plugins.keys()) == ["devtools"]


def test_customize_builtin_plugin_copies_yaml_to_user_dir_and_reloads(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    builtin_yaml = (
        'id: "devtools"\n'
        'name: "Builtin Dev"\n'
        "commands:\n"
        '  - intent: "dev_cmd"\n'
        "    actions:\n"
        '      - type: "wait"\n'
        "        duration: 1\n"
    )
    (builtin_dir / "devtools.yaml").write_text(builtin_yaml, encoding="utf-8")

    mock_cfg = {"plugins": {"enabled_presets": ["devtools"]}}
    with patch("core.plugins.plugin_manager.config", mock_cfg):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        listener = MagicMock()
        pm.register_change_listener(listener)

        target = pm.customize_plugin("devtools")

        expected = (user_dir / "devtools.yaml").resolve()
        assert target == expected
        assert target.exists()
        assert target.read_text(encoding="utf-8") == builtin_yaml

        # Unedited copy has identical hash -> must NOT be flagged as customized yet
        assert pm.available_plugins["devtools"]["source"] == "builtin"
        assert pm.available_plugins["devtools"]["is_customized"] is False
        assert pm.available_plugins["devtools"]["can_restore_default"] is False
        assert pm.available_plugins["devtools"]["is_enabled"] is True
        listener.assert_called_once()

        # CRLF-only change without content edits still matches built-in hash
        target.write_bytes(builtin_yaml.replace("\n", "\r\n").encode("utf-8"))
        pm.load_plugins()
        assert pm.available_plugins["devtools"]["source"] == "builtin"
        assert pm.available_plugins["devtools"]["is_customized"] is False

        # Once user edits at least one line and reloads -> becomes customized override
        edited_yaml = builtin_yaml.replace("Builtin Dev", "Meu Dev Editado")
        target.write_text(edited_yaml, encoding="utf-8")
        pm.load_plugins()
        assert pm.available_plugins["devtools"]["source"] == "user"
        assert pm.available_plugins["devtools"]["is_customized"] is True
        assert pm.available_plugins["devtools"]["can_restore_default"] is True
        assert Path(pm.available_plugins["devtools"]["file_path"]).resolve() == expected


def test_customize_user_plugin_returns_existing_path_without_overwriting(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "a"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    user_yaml = (
        'id: "devtools"\nname: "Meu DevTools Custom"\ncommands:\n'
        '  - intent: "b"\n    actions:\n      - type: "wait"\n        duration: 1\n'
    )
    (user_dir / "devtools.yaml").write_text(user_yaml, encoding="utf-8")

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        target = pm.customize_plugin("devtools")

    assert target == (user_dir / "devtools.yaml").resolve()
    assert target.read_text(encoding="utf-8") == user_yaml


def test_customize_plugin_edge_cases_and_collision_safety(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "a"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        # Unconfigured user_plugins_dir rejects customization of builtin
        pm_isolated = PluginManager(builtin_dir)
        with pytest.raises(KeyError):
            pm_isolated.customize_plugin("nonexistent")
        with pytest.raises(ValueError):
            pm_isolated.customize_plugin("devtools")

        # Existing broken YAML with same filename is preserved (not overwritten)
        broken_yaml = "id: devtools\ncommands: [broken: : :"
        (user_dir / "devtools.yaml").write_text(broken_yaml, encoding="utf-8")
        pm_broken = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        assert pm_broken.available_plugins["devtools"]["source"] == "builtin"
        assert pm_broken.available_plugins["devtools"]["override_error"] is not None
        assert pm_broken.available_plugins["devtools"]["can_restore_default"] is True
        preserved = pm_broken.customize_plugin("devtools")
        assert preserved == (user_dir / "devtools.yaml").resolve()
        assert preserved.read_text(encoding="utf-8") == broken_yaml

        # Existing valid YAML owned by another plugin ID avoids clobbering it
        other_user_yaml = (
            'id: "outro_plugin"\nname: "Outro"\ncommands:\n'
            '  - intent: "c"\n    actions:\n      - type: "wait"\n        duration: 1\n'
        )
        (user_dir / "devtools.yaml").write_text(other_user_yaml, encoding="utf-8")
        pm_collision = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        assert pm_collision.available_plugins["devtools"]["source"] == "builtin"
        target = pm_collision.customize_plugin("devtools")
        assert target == (user_dir / "devtools_custom.yaml").resolve()
        assert target.exists()
        assert (user_dir / "devtools.yaml").read_text(
            encoding="utf-8"
        ) == other_user_yaml
        assert pm_collision.available_plugins["outro_plugin"]["source"] == "user"
        assert (
            pm_collision.available_plugins["outro_plugin"]["can_restore_default"]
            is False
        )


@pytest.mark.parametrize(
    "bad_yaml",
    [
        "id: devtools\ncommands: [broken: : :",
        'id: "devtools"\ncommands: []\n',
        'id: "devtools"\ncommands: "nao_e_lista"\n',
        'id: "devtools"\ncommands:\n  - intent: "b"\n    actions: "nao_e_lista"\n',
        'id: "devtools"\ncommands:\n  - intent: "b"\n    actions:\n      - type: "include"\n        name: "missing_shared"\n',
        'id: "devtools"\ncommands:\n  - intent: ""\n    actions:\n      - type: "wait"\n        duration: 1\n',
    ],
)
def test_broken_user_override_atomically_falls_back_to_builtin(tmp_path, bad_yaml):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "official_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "devtools.yaml").write_text(bad_yaml, encoding="utf-8")

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)

    # Official built-in plugin and its intents must stay completely intact
    assert "official_cmd" in pm.intents
    assert pm.available_plugins["devtools"]["source"] == "builtin"
    assert pm.available_plugins["devtools"]["is_customized"] is False
    assert pm.available_plugins["devtools"]["override_error"] is not None
    assert pm.available_plugins["devtools"]["can_restore_default"] is True
    assert len(pm.plugin_load_errors) == 1
    assert pm.plugin_load_errors[0]["fallback_to_builtin"] is True
    assert pm.plugin_load_errors[0]["file_name"] == "devtools.yaml"


def test_restore_default_plugin_removes_override_and_reloads_builtin(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "official_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Edited Dev"\ncommands:\n'
        '  - intent: "custom_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "meu_unico.yaml").write_text(
        'id: "meu_unico"\nname: "Meu Unico"\ncommands:\n'
        '  - intent: "meu_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        listener = MagicMock()
        pm.register_change_listener(listener)

        assert pm.available_plugins["devtools"]["source"] == "user"
        assert pm.available_plugins["devtools"]["can_restore_default"] is True
        assert pm.available_plugins["meu_unico"]["can_restore_default"] is False

        # Cannot restore a user-only plugin with no built-in default
        with pytest.raises(ValueError):
            pm.restore_default_plugin("meu_unico")
        assert (user_dir / "meu_unico.yaml").exists()

        # Restoring built-in removes only user copy and restores official intents
        restored = pm.restore_default_plugin("devtools")
        assert restored is True
        assert not (user_dir / "devtools.yaml").exists()
        assert (builtin_dir / "devtools.yaml").exists()
        assert pm.available_plugins["devtools"]["source"] == "builtin"
        assert pm.available_plugins["devtools"]["is_customized"] is False
        assert pm.available_plugins["devtools"]["can_restore_default"] is False
        assert "official_cmd" in pm.intents
        assert "custom_cmd" not in pm.intents
        listener.assert_called_once()


def test_restore_default_plugin_also_clears_broken_override_file(tmp_path):
    builtin_dir = tmp_path / "builtin"
    user_dir = tmp_path / "user"
    builtin_dir.mkdir()
    user_dir.mkdir()

    (builtin_dir / "devtools.yaml").write_text(
        'id: "devtools"\nname: "Builtin Dev"\ncommands:\n'
        '  - intent: "official_cmd"\n    actions:\n      - type: "wait"\n        duration: 1\n',
        encoding="utf-8",
    )
    (user_dir / "devtools.yaml").write_text(
        "id: devtools\ncommands: [broken: : :", encoding="utf-8"
    )

    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(builtin_dir, user_plugins_dir=user_dir)
        assert pm.available_plugins["devtools"]["override_error"] is not None
        assert pm.restore_default_plugin("devtools") is True
        assert not (user_dir / "devtools.yaml").exists()
        assert pm.available_plugins["devtools"]["override_error"] is None
        assert pm.available_plugins["devtools"]["can_restore_default"] is False
        assert pm.plugin_load_errors == []


def test_invalid_action_type_in_user_override_falls_back_to_builtin(tmp_path):
    builtin, user = tmp_path / "builtin", tmp_path / "user"
    builtin.mkdir()
    user.mkdir()
    (builtin / "p.yaml").write_text(
        'id: "p"\ncommands:\n  - intent: "ok"\n    actions:\n      - type: "wait"\n        duration: 0.1\n',
        encoding="utf-8",
    )
    (user / "p.yaml").write_text(
        'id: "p"\ncommands:\n  - intent: "bad"\n    actions:\n      - type: "typo_action"\n',
        encoding="utf-8",
    )
    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(plugins_dir=builtin, user_plugins_dir=user)
    assert "ok" in pm.intents and "bad" not in pm.intents
    assert pm.available_plugins["p"]["override_error"] is not None


def test_invalid_risk_level_in_user_override_falls_back_to_builtin(tmp_path):
    builtin, user = tmp_path / "builtin", tmp_path / "user"
    builtin.mkdir()
    user.mkdir()
    (builtin / "p.yaml").write_text(
        'id: "p"\ncommands:\n  - intent: "ok"\n    risk_level: "safe"\n    actions:\n      - type: "wait"\n        duration: 0.1\n',
        encoding="utf-8",
    )
    (user / "p.yaml").write_text(
        'id: "p"\ncommands:\n  - intent: "bad_risk"\n    risk_level: "ultra_invalid"\n    actions:\n      - type: "wait"\n        duration: 0.1\n',
        encoding="utf-8",
    )
    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(plugins_dir=builtin, user_plugins_dir=user)
    assert "ok" in pm.intents and "bad_risk" not in pm.intents
    assert pm.available_plugins["p"]["override_error"] is not None


def test_empty_and_secret_env_vars_are_not_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("WARP_PATH", "")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_value")
    monkeypatch.setenv("MY_APP_PATH", "C:\\Apps\\Tool.exe")
    (tmp_path / "env_test.yaml").write_text(
        'id: "env_test"\ncommands:\n'
        '  - intent: "empty_var"\n'
        "    actions:\n"
        '      - type: "system_open"\n'
        '        target: "${WARP_PATH}"\n'
        '  - intent: "secret_braced"\n'
        "    actions:\n"
        '      - type: "system_open"\n'
        '        target: "https://example.com?k=${OPENAI_API_KEY}"\n'
        '  - intent: "secret_percent"\n'
        "    actions:\n"
        '      - type: "system_exec"\n'
        '        command: "echo %GITHUB_TOKEN%"\n'
        '  - intent: "valid_var"\n'
        "    actions:\n"
        '      - type: "system_open"\n'
        '        target: "${MY_APP_PATH}"\n',
        encoding="utf-8",
    )
    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(tmp_path)
    assert "empty_var" not in pm.intents
    assert "secret_braced" not in pm.intents
    assert pm.intents["valid_var"]["actions"][0]["target"] == "C:\\Apps\\Tool.exe"
    assert (
        pm.intents["secret_percent"]["actions"][0]["command"] == "echo %GITHUB_TOKEN%"
    )
    assert "WARP_PATH" in pm.available_plugins["env_test"]["missing_env"]
    assert "OPENAI_API_KEY" in pm.available_plugins["env_test"]["missing_env"]


def test_plugin_manager_uses_rlock_for_concurrent_reloads_and_reads(tmp_path):
    import threading

    (tmp_path / "p.yaml").write_text(
        'id: "p"\ncommands:\n  - intent: "ping"\n    actions:\n      - type: "wait"\n        duration: 0.1\n',
        encoding="utf-8",
    )
    with patch("core.plugins.plugin_manager.config", {"plugins": {}}):
        pm = PluginManager(tmp_path)
        assert isinstance(pm._lock, type(threading.RLock()))

        errors: list[Exception] = []

        def _reloader() -> None:
            try:
                for _ in range(10):
                    pm.load_plugins()
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        def _reader() -> None:
            try:
                for _ in range(20):
                    intents = pm.get_intents()
                    assert len(intents) == 1
                    assert pm.get_actions_for_intent("ping") is not None
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=_reloader)
        t2 = threading.Thread(target=_reader)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert errors == []
