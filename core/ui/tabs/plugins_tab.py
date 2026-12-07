from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    MessageBox,
    PushButton,
    SimpleCardWidget,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    TransparentToolButton,
)

from core.infra.logger_config import logger
from core.plugins.plugin_manager import ensure_user_plugins_readme, plugin_manager
from core.shared.paths import get_user_plugins_dir
from core.ui.feedback import show_error, show_info, show_success, show_warning


class PluginCard(SimpleCardWidget):
    """Card representing an individual plugin preset with enable switch and expandable command list."""

    def __init__(
        self,
        plugin_info: dict[str, Any],
        parent: QWidget | None = None,
        on_customized: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.plugin_info = plugin_info
        self.plugin_id = plugin_info["id"]
        self._on_customized = on_customized

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # Header: Name, Category Tag and Switch
        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)

        self.title_label = StrongBodyLabel(
            plugin_info.get("name", self.plugin_id), self
        )
        header_layout.addWidget(self.title_label)

        category = plugin_info.get("category", "Geral")
        self.category_badge = CaptionLabel(f"[{category}]", self)
        self.category_badge.setStyleSheet("color: #0078d4; font-weight: bold;")
        header_layout.addWidget(self.category_badge)

        header_layout.addStretch(1)

        self.switch = SwitchButton(self)
        self.switch.setOnText("Ativo")
        self.switch.setOffText("Inativo")
        self.switch.setChecked(plugin_info.get("is_enabled", True))
        self.switch.checkedChanged.connect(self._on_switch_changed)
        header_layout.addWidget(self.switch)

        layout.addLayout(header_layout)

        # Description
        desc_text = plugin_info.get("description", "Sem descrição disponível.")
        self.desc_label = BodyLabel(desc_text, self)
        self.desc_label.setWordWrap(True)
        layout.addWidget(self.desc_label)

        is_customized = bool(
            plugin_info.get("is_customized", plugin_info.get("source") == "user")
        )
        override_error = plugin_info.get("override_error")
        has_override_error = bool(override_error)
        can_restore_default = bool(plugin_info.get("can_restore_default", False))

        self.source_badge: CaptionLabel | None = None
        if is_customized:
            self.source_badge = CaptionLabel("● Personalizado pelo usuário", self)
            self.source_badge.setWordWrap(True)
            self.source_badge.setStyleSheet("color: #2ecc71; font-weight: 600;")
            layout.addWidget(self.source_badge)

        self.missing_env_label: CaptionLabel | None = None
        missing_env = plugin_info.get("missing_env") or []
        if missing_env:
            self.missing_env_label = CaptionLabel(
                f"⚠️ Requer configurar no .env: {', '.join(missing_env)}", self
            )
            self.missing_env_label.setWordWrap(True)
            self.missing_env_label.setStyleSheet("color: #f39c12; font-weight: 600;")
            layout.addWidget(self.missing_env_label)

        self.override_error_label: CaptionLabel | None = None
        if has_override_error:
            err_file = Path(
                str(plugin_info.get("override_error_file") or f"{self.plugin_id}.yaml")
            ).name
            self.override_error_label = CaptionLabel(
                f"⚠️ Erro no arquivo personalizado ({err_file}) — usando padrão oficial.",
                self,
            )
            self.override_error_label.setWordWrap(True)
            self.override_error_label.setStyleSheet("color: #e74c3c; font-weight: 600;")
            self.override_error_label.setToolTip(f"Detalhe do erro: {override_error}")
            layout.addWidget(self.override_error_label)

        # Footer Row: Count of commands & Restore / Customize / View Commands buttons
        footer_layout = QHBoxLayout()
        footer_layout.setSpacing(8)
        count = plugin_info.get("commands_count", 0)
        plural = "s" if count != 1 else ""
        self.count_label = CaptionLabel(
            f"⚡ {count} comando{plural} disponível{plural}", self
        )
        footer_layout.addWidget(self.count_label)

        footer_layout.addStretch(1)

        self.restore_btn: PushButton | None = None
        if can_restore_default:
            self.restore_btn = PushButton("Restaurar padrão", self)
            self.restore_btn.setFixedHeight(28)
            self.restore_btn.setToolTip(
                "Remover cópia personalizada e voltar ao plugin oficial"
            )
            self.restore_btn.clicked.connect(self._on_restore_clicked)
            footer_layout.addWidget(self.restore_btn)

        if has_override_error:
            customize_text = "Corrigir"
            customize_tooltip = (
                "Abrir arquivo YAML personalizado com erro para correção"
            )
        elif is_customized:
            customize_text = "Editar"
            customize_tooltip = "Abrir arquivo YAML personalizado para edição"
        else:
            customize_text = "Personalizar"
            customize_tooltip = (
                "Copiar plugin oficial para a pasta do usuário e abrir para edição "
                "(sobrevive a atualizações)"
            )

        self.customize_btn = PushButton(customize_text, self)
        self.customize_btn.setFixedHeight(28)
        self.customize_btn.setToolTip(customize_tooltip)
        self.customize_btn.clicked.connect(self._on_customize_clicked)
        footer_layout.addWidget(self.customize_btn)

        self.toggle_details_btn = PushButton("Ver Comandos", self)
        self.toggle_details_btn.setFixedHeight(28)
        self.toggle_details_btn.clicked.connect(self._toggle_details)
        footer_layout.addWidget(self.toggle_details_btn)

        layout.addLayout(footer_layout)

        # Collapsible commands list container
        self.details_container = QFrame(self)
        self.details_container.setObjectName("pluginDetailsContainer")
        self.details_container.setVisible(False)
        self.details_container.setStyleSheet(
            "#pluginDetailsContainer { background-color: rgba(128, 128, 128, 0.08); border-radius: 6px; }"
        )
        details_layout = QVBoxLayout(self.details_container)
        details_layout.setContentsMargins(10, 8, 10, 8)
        details_layout.setSpacing(8)

        commands = plugin_info.get("commands", [])
        if commands:
            for cmd in commands:
                intent_name = cmd.get("intent", "")
                desc = cmd.get("description", "")
                phrases = cmd.get("phrases", [])

                cmd_box = QVBoxLayout()
                cmd_box.setSpacing(2)
                cmd_box.setContentsMargins(0, 4, 0, 4)

                # 1. Main Command Item
                friendly_cmd = intent_name.replace("_", " ").title()
                header_text = f"⚡ {friendly_cmd}"
                if desc:
                    header_text += f" — {desc}"
                cmd_title = StrongBodyLabel(header_text, self.details_container)
                cmd_title.setWordWrap(True)
                cmd_title.setSizePolicy(
                    QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
                )
                cmd_title.setStyleSheet("color: #0078d4;")
                cmd_box.addWidget(cmd_title)

                # 2. Voice Examples Subitem (indented)
                if phrases:
                    subitem_box = QHBoxLayout()
                    subitem_box.setContentsMargins(18, 0, 0, 0)
                    subitem_box.setSpacing(6)

                    phrases_str = " • ".join(f'"{p}"' for p in phrases[:4])
                    if len(phrases) > 4:
                        phrases_str += f" (+{len(phrases) - 4} mais)"

                    subitem_label = CaptionLabel(
                        f"└ 🎙️ Exemplos de voz: {phrases_str}",
                        self.details_container,
                    )
                    subitem_label.setWordWrap(True)
                    subitem_label.setSizePolicy(
                        QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
                    )
                    subitem_label.setStyleSheet(
                        "color: rgba(220, 220, 220, 0.7); font-style: italic;"
                    )
                    subitem_box.addWidget(subitem_label, 1)

                    cmd_box.addLayout(subitem_box)

                details_layout.addLayout(cmd_box)
        else:
            no_cmds = CaptionLabel("Nenhum comando registrado.", self.details_container)
            no_cmds.setWordWrap(True)
            details_layout.addWidget(no_cmds)

        self._details_expanded = False
        layout.addWidget(self.details_container)

    def _on_switch_changed(self, checked: bool) -> None:
        try:
            plugin_manager.set_plugin_enabled(self.plugin_id, checked)
            status_str = "ativado" if checked else "desativado"
            p_name = self.plugin_info.get("name", self.plugin_id)
            show_success(
                "Preset atualizado",
                f"O plugin '{p_name}' foi {status_str}.",
                parent=self.window(),
                duration=2600,
            )
        except Exception as e:
            logger.error(f"Failed to toggle plugin {self.plugin_id}: {e}")
            show_error(
                "Erro ao alterar plugin",
                f"Falha ao alterar status do plugin: {e}",
                parent=self.window(),
            )

    def _toggle_details(self) -> None:
        self._details_expanded = not self._details_expanded
        self.details_container.setVisible(self._details_expanded)
        self.toggle_details_btn.setText(
            "Ocultar Comandos" if self._details_expanded else "Ver Comandos"
        )

    def _on_customize_clicked(self) -> None:
        is_customized = bool(
            self.plugin_info.get(
                "is_customized", self.plugin_info.get("source") == "user"
            )
        )
        has_override_error = bool(self.plugin_info.get("override_error"))
        p_name = self.plugin_info.get("name", self.plugin_id)
        win = self.window()
        try:
            target_path = plugin_manager.customize_plugin(self.plugin_id)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_path)))
            if is_customized or has_override_error:
                show_info(
                    "Editando plugin",
                    f"Abrindo '{target_path.name}'. Após salvar alterações, clique em Recarregar.",
                    parent=win,
                    duration=3500,
                )
            else:
                show_info(
                    "Cópia aberta para edição",
                    f"Cópia de '{p_name}' aberta ({target_path.name}). "
                    "Edite, salve e clique em Recarregar para aplicar sua personalização.",
                    parent=win,
                    duration=4500,
                )
        except Exception as e:
            logger.error(f"Failed to customize plugin {self.plugin_id}: {e}")
            show_error(
                "Erro ao personalizar plugin",
                f"Não foi possível abrir o plugin para edição: {e}",
                parent=win,
            )

    def _on_restore_clicked(self) -> None:
        p_name = self.plugin_info.get("name", self.plugin_id)
        win = self.window()
        dialog = MessageBox(
            "Restaurar plugin padrão?",
            f"Isso removerá a cópia personalizada de '{p_name}' e voltará a usar o "
            "plugin oficial do Jarvis. Deseja continuar?",
            win,
        )
        dialog.yesButton.setText("Restaurar")
        dialog.cancelButton.setText("Cancelar")
        if not dialog.exec():
            return

        try:
            plugin_manager.restore_default_plugin(self.plugin_id)
            show_success(
                "Plugin restaurado",
                f"O plugin '{p_name}' voltou para o padrão oficial.",
                parent=win,
                duration=3500,
            )
            if self._on_customized is not None:
                self._on_customized()
        except Exception as e:
            logger.error(f"Failed to restore default plugin {self.plugin_id}: {e}")
            show_error(
                "Erro ao restaurar plugin",
                f"Não foi possível restaurar o plugin padrão: {e}",
                parent=win,
            )


class PluginsTab(QWidget):
    """Tab widget for browsing, enabling, disabling, and managing automation presets."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(12)

        # Header Row
        header_widget = QWidget(self)
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(0, 0, 0, 0)

        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        self.title_label = SubtitleLabel("Plugins & Presets de Automação", self)
        title_box.addWidget(self.title_label)

        self.subtitle_label = CaptionLabel(
            "Ative ou desative áreas de comandos para personalizar seu assistente sob demanda.",
            self,
        )
        self.subtitle_label.setWordWrap(True)
        title_box.addWidget(self.subtitle_label)
        header_layout.addLayout(title_box)

        header_layout.addStretch(1)

        # Action Buttons: Reload and Open Folder with Fluent Icons
        self.reload_btn = TransparentToolButton(FluentIcon.SYNC, self)
        self.reload_btn.setToolTip("Recarregar plugins do disco")
        self.reload_btn.clicked.connect(self._reload_plugins)
        header_layout.addWidget(self.reload_btn)

        self.open_folder_btn = TransparentToolButton(FluentIcon.FOLDER, self)
        self.open_folder_btn.setToolTip("Abrir pasta de plugins do usuário")
        self.open_folder_btn.clicked.connect(self._open_plugins_folder)
        header_layout.addWidget(self.open_folder_btn)

        main_layout.addWidget(header_widget)

        # Scroll Area for Cards
        self.scroll_area = SmoothScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 8, 0)
        self.cards_layout.setSpacing(10)
        self.cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.scroll_area.setWidget(self.cards_container)
        main_layout.addWidget(self.scroll_area)

        # Populate cards initially
        self._populate_plugin_cards()

        # Listen for external plugin changes
        plugin_manager.register_change_listener(self._on_external_change)

    def _open_plugins_folder(self) -> None:
        """Opens the user plugins directory in Windows Explorer."""
        folder_path = Path(
            plugin_manager.user_plugins_dir or get_user_plugins_dir()
        ).resolve()
        folder_path.mkdir(parents=True, exist_ok=True)
        try:
            ensure_user_plugins_readme(folder_path)
        except OSError as e:
            logger.warning(f"Could not ensure user plugins readme: {e}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder_path)))

    def _reload_plugins(self) -> None:
        """Reloads plugin files from disk and refreshes the cards."""
        plugin_manager.load_plugins()
        self._populate_plugin_cards()
        load_errors = plugin_manager.plugin_load_errors
        if load_errors:
            names = [str(err.get("file_name", "plugin")) for err in load_errors]
            files_str = ", ".join(names[:2])
            if len(names) > 2:
                files_str += f" (+{len(names) - 2})"
            has_fallback = any(err.get("fallback_to_builtin") for err in load_errors)
            if has_fallback:
                msg = (
                    f"Erro ao carregar {files_str}. "
                    "O padrão oficial foi mantido como fallback."
                )
            else:
                msg = (
                    f"Não foi possível carregar: {files_str}. Verifique a sintaxe YAML."
                )
            show_warning(
                "Plugins recarregados com avisos",
                msg,
                parent=self.window(),
                duration=5000,
            )
            return

        show_info(
            "Plugins recarregados",
            f"{len(plugin_manager.get_available_plugins())} plugins disponíveis.",
            parent=self.window(),
            duration=2500,
        )

    def _on_external_change(self) -> None:
        """Handler for when plugin configuration changes externally."""
        pass

    def _populate_plugin_cards(self) -> None:
        """Clears and re-creates all plugin cards based on currently available plugins."""
        while self.cards_layout.count() > 0:
            item = self.cards_layout.takeAt(0)
            if item:
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()

        plugins = plugin_manager.get_available_plugins()
        if not plugins:
            empty_label = BodyLabel(
                "Nenhum plugin encontrado na pasta 'plugins/'.", self
            )
            self.cards_layout.addWidget(empty_label)
            return

        for p_info in plugins:
            card = PluginCard(
                p_info,
                self.cards_container,
                on_customized=self._populate_plugin_cards,
            )
            self.cards_layout.addWidget(card)
