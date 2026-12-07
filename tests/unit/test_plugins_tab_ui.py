from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QApplication, QLabel

from core.ui.tabs.plugins_tab import PluginCard, PluginsTab


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_plugin_card_creation(qapp):
    mock_plugin_info = {
        "id": "test_plugin",
        "name": "Test Plugin",
        "description": "Test plugin description",
        "category": "Test",
        "version": "1.0.0",
        "is_enabled": True,
        "commands_count": 2,
        "commands": [
            {
                "intent": "test_cmd",
                "description": "Test command",
                "phrases": ["test phrase 1", "test phrase 2"],
                "risk_level": "safe",
            }
        ],
    }

    card = PluginCard(mock_plugin_info)
    assert card.title_label.text() == "Test Plugin"
    assert card.switch.isChecked() is True
    assert card.details_container.isHidden() is True

    # Toggle details
    card._toggle_details()
    assert card.details_container.isHidden() is False
    assert card.toggle_details_btn.text() == "Ocultar Comandos"

    card._toggle_details()
    assert card.details_container.isHidden() is True
    assert card.toggle_details_btn.text() == "Ver Comandos"


def test_plugins_tab_instantiation(qapp):
    tab = PluginsTab()
    assert tab.scroll_area is not None
    assert tab.cards_layout.count() >= 6  # 6 default official plugins


def test_main_window_has_plugins_tab(qapp):
    from unittest.mock import MagicMock

    from core.ui.main_window import MainWindow

    mock_adapter = MagicMock()
    mock_adapter.wakeword_name = "hey_jarvis"
    mock_adapter.visual_state_updated = MagicMock()

    window = MainWindow(mock_adapter)
    assert hasattr(window, "plugins_tab")
    assert window.pivot.items.get("plugins") is not None


def test_plugin_card_displays_missing_env_warning(qapp):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools",
        "description": "Dev tools",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "is_enabled": True,
        "commands_count": 2,
        "commands": [],
        "missing_env": ["WARP_PATH", "PROJECT_PATH"],
    }
    card = PluginCard(plugin_info)
    assert hasattr(card, "missing_env_label")
    assert card.missing_env_label is not None
    assert (
        card.missing_env_label.text()
        == "⚠️ Requer configurar no .env: WARP_PATH, PROJECT_PATH"
    )


def test_plugins_tab_open_folder_tooltip_and_readme_seeding(qapp, tmp_path):
    user_dir = tmp_path / "user_plugins"
    tab = PluginsTab()

    assert tab.open_folder_btn.toolTip() == "Abrir pasta de plugins do usuário"

    with (
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.user_plugins_dir", str(user_dir)
        ),
        patch("core.ui.tabs.plugins_tab.QDesktopServices.openUrl") as mock_open_url,
    ):
        tab._open_plugins_folder()

    assert (user_dir / "LEIA-ME.txt").exists()
    mock_open_url.assert_called_once_with(QUrl.fromLocalFile(str(user_dir.resolve())))


def test_plugin_card_customize_builtin_opens_copy_without_premature_badge(
    qapp, tmp_path
):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools",
        "description": "Dev tools",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "source": "builtin",
        "is_customized": False,
        "can_restore_default": False,
        "is_enabled": True,
        "commands_count": 1,
        "commands": [],
    }
    on_customized = MagicMock()
    card = PluginCard(plugin_info, on_customized=on_customized)

    assert card.customize_btn.text() == "Personalizar"
    assert card.source_badge is None
    assert card.restore_btn is None
    assert card.override_error_label is None

    copied_file = tmp_path / "devtools.yaml"
    with (
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.customize_plugin",
            return_value=copied_file,
        ) as mock_customize,
        patch("core.ui.tabs.plugins_tab.QDesktopServices.openUrl") as mock_open_url,
        patch("core.ui.tabs.plugins_tab.show_info") as mock_info,
    ):
        card._on_customize_clicked()

    mock_customize.assert_called_once_with("devtools")
    mock_open_url.assert_called_once_with(QUrl.fromLocalFile(str(copied_file)))
    mock_info.assert_called_once()
    # Unedited copy does not falsely flip card to customized before editing + reload
    on_customized.assert_not_called()


def test_plugin_card_edit_user_plugin_opens_directly_with_badge(qapp, tmp_path):
    plugin_info = {
        "id": "meu_plugin",
        "name": "Meu Plugin",
        "description": "Custom plugin",
        "category": "Geral",
        "version": "1.0.0",
        "source": "user",
        "is_customized": True,
        "can_restore_default": False,
        "is_enabled": True,
        "commands_count": 1,
        "commands": [],
    }
    on_customized = MagicMock()
    card = PluginCard(plugin_info, on_customized=on_customized)

    assert card.customize_btn.text() == "Editar"
    assert card.source_badge is not None
    assert "Personalizado" in card.source_badge.text()
    # User-only plugin has no built-in default to restore
    assert card.restore_btn is None

    user_file = tmp_path / "meu_plugin.yaml"
    with (
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.customize_plugin",
            return_value=user_file,
        ) as mock_customize,
        patch("core.ui.tabs.plugins_tab.QDesktopServices.openUrl") as mock_open_url,
        patch("core.ui.tabs.plugins_tab.show_info") as mock_info,
    ):
        card._on_customize_clicked()

    mock_customize.assert_called_once_with("meu_plugin")
    mock_open_url.assert_called_once_with(QUrl.fromLocalFile(str(user_file)))
    mock_info.assert_called_once()
    on_customized.assert_not_called()


def test_plugin_card_restore_default_button_confirms_and_restores(qapp):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools",
        "description": "Dev tools",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "source": "user",
        "is_customized": True,
        "can_restore_default": True,
        "is_enabled": True,
        "commands_count": 1,
        "commands": [],
    }
    on_customized = MagicMock()
    card = PluginCard(plugin_info, on_customized=on_customized)

    assert card.restore_btn is not None
    assert card.restore_btn.text() == "Restaurar padrão"

    # Cancel confirmation -> must NOT call restore_default_plugin
    mock_dialog_cancel = MagicMock()
    mock_dialog_cancel.exec.return_value = False
    with (
        patch("core.ui.tabs.plugins_tab.MessageBox", return_value=mock_dialog_cancel),
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.restore_default_plugin"
        ) as mock_restore,
    ):
        card._on_restore_clicked()
    mock_restore.assert_not_called()
    on_customized.assert_not_called()

    # Accept confirmation -> restores and refreshes cards
    mock_dialog_ok = MagicMock()
    mock_dialog_ok.exec.return_value = True
    with (
        patch("core.ui.tabs.plugins_tab.MessageBox", return_value=mock_dialog_ok),
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.restore_default_plugin",
            return_value=True,
        ) as mock_restore,
        patch("core.ui.tabs.plugins_tab.show_success") as mock_success,
    ):
        card._on_restore_clicked()

    mock_restore.assert_called_once_with("devtools")
    mock_success.assert_called_once()
    on_customized.assert_called_once()


def test_plugin_card_shows_override_error_banner_and_reload_warns(qapp):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools",
        "description": "Dev tools",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "source": "builtin",
        "is_customized": False,
        "can_restore_default": True,
        "override_error": "mapping values are not allowed here",
        "override_error_file": "C:/Users/Test/AppData/Roaming/Jarvis/plugins/devtools.yaml",
        "is_enabled": True,
        "commands_count": 1,
        "commands": [],
    }
    card = PluginCard(plugin_info)

    assert card.override_error_label is not None
    assert "devtools.yaml" in card.override_error_label.text()
    assert "padrão oficial" in card.override_error_label.text()
    assert card.customize_btn.text() == "Corrigir"
    assert card.restore_btn is not None

    tab = PluginsTab()
    fake_errors = [
        {
            "file_path": "C:/tmp/devtools.yaml",
            "file_name": "devtools.yaml",
            "plugin_id": "devtools",
            "source": "user",
            "error": "YAML syntax error",
            "fallback_to_builtin": True,
        }
    ]
    with (
        patch("core.ui.tabs.plugins_tab.plugin_manager.load_plugins"),
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.plugin_load_errors", fake_errors
        ),
        patch("core.ui.tabs.plugins_tab.show_warning") as mock_warning,
    ):
        tab._reload_plugins()

    mock_warning.assert_called_once()
    assert "devtools.yaml" in mock_warning.call_args.args[1]


def test_plugin_card_customize_error_shows_error_toast(qapp):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools",
        "description": "Dev tools",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "source": "builtin",
        "is_enabled": True,
        "commands_count": 1,
        "commands": [],
    }
    card = PluginCard(plugin_info)

    with (
        patch(
            "core.ui.tabs.plugins_tab.plugin_manager.customize_plugin",
            side_effect=OSError("disk full"),
        ),
        patch("core.ui.tabs.plugins_tab.show_error") as mock_error,
    ):
        card._on_customize_clicked()

    mock_error.assert_called_once()


def test_plugin_card_expanded_commands_wrap_without_horizontal_overflow(qapp):
    plugin_info = {
        "id": "devtools",
        "name": "DevTools & Programação",
        "description": "Automações para fluxo de trabalho de desenvolvedores, terminais e editores",
        "category": "Desenvolvimento",
        "version": "1.0.0",
        "source": "builtin",
        "is_enabled": True,
        "commands_count": 1,
        "commands": [
            {
                "intent": "iniciar_backend",
                "description": "Abre o terminal na pasta do projeto e roda o servidor Node/Python automaticamente em modo de desenvolvimento",
                "phrases": [
                    "ligar o servidor agora",
                    "rodar o backend completo",
                    "iniciar o backend do projeto",
                    "subir o backend localmente",
                ],
                "risk_level": "safe",
            }
        ],
    }
    card = PluginCard(plugin_info)
    collapsed_min_w = card.minimumSizeHint().width()

    card._toggle_details()
    qapp.processEvents()

    detail_labels = card.details_container.findChildren(QLabel)
    assert len(detail_labels) >= 2
    for lbl in detail_labels:
        assert lbl.wordWrap() is True

    # Expanding long command descriptions/phrases must not widen the card minimum width
    assert card.minimumSizeHint().width() <= collapsed_min_w + 20

    tab = PluginsTab()
    assert (
        tab.scroll_area.horizontalScrollBarPolicy()
        == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )
