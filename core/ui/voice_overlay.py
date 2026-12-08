from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from core.infra.config import config
from core.runtime.state import JarvisState
from core.ui.screen_position import reposition_on_screen


class VoiceOverlayHUD(QWidget):
    """Floating pill HUD for real-time voice interaction feedback."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.resize(340, 50)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        self.container_frame = QFrame(self)
        self.container_frame.setObjectName("HUDContainer")
        outer_layout.addWidget(self.container_frame)

        layout = QHBoxLayout(self.container_frame)
        layout.setContentsMargins(15, 8, 15, 8)
        layout.setSpacing(10)

        self.container_frame.setStyleSheet(
            """
            QFrame#HUDContainer {
                background-color: rgba(25, 25, 25, 220);
                border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 20px;
            }
            QLabel {
                color: #FFFFFF;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
                font-weight: 600;
            }
            QProgressBar {
                background-color: rgba(255, 255, 255, 20);
                border-radius: 4px;
                max-height: 6px;
            }
            QProgressBar::chunk {
                background-color: #0078D4;
                border-radius: 4px;
            }
            """
        )

        self.icon_label = QLabel("🎙️", self.container_frame)
        layout.addWidget(self.icon_label)

        self.status_label = QLabel("Jarvis Pronto", self.container_frame)
        layout.addWidget(self.status_label, stretch=1)

        self.vol_bar = QProgressBar(self.container_frame)
        self.vol_bar.setRange(0, 100)
        self.vol_bar.setValue(0)
        self.vol_bar.setTextVisible(False)
        self.vol_bar.setFixedWidth(60)
        layout.addWidget(self.vol_bar)

        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide)

    def _reposition_bottom_center(self) -> None:
        pos_key = config.get("ui", {}).get("voice_hud_position", "bottom_center")
        reposition_on_screen(self, pos_key, margin_x=28, margin_y=40)

    def update_from_snapshot(self, snapshot: dict[str, Any]) -> None:
        state: JarvisState = snapshot.get("state", JarvisState.IDLE)
        status: str = snapshot.get("status", "Ready")
        volume: int = snapshot.get("volume", 0)

        if status == "Ready":
            status = "Pronto"

        if state == JarvisState.IDLE and not self.isVisible():
            self.status_label.setText(status)
            self.vol_bar.setValue(volume)
            return

        self.status_label.setText(status)
        self.vol_bar.setValue(volume)

        state_icons = {
            JarvisState.LISTENING: "🎙️",
            JarvisState.THINKING: "🧠",
            JarvisState.EXECUTING: "⚡",
            JarvisState.MUTED: "🔇",
            JarvisState.SLEEPING: "🌙",
            JarvisState.ERROR: "⚠️",
        }
        self.icon_label.setText(state_icons.get(state, "🤖"))

        if state in (
            JarvisState.LISTENING,
            JarvisState.THINKING,
            JarvisState.EXECUTING,
        ):
            self.hide_timer.stop()
            if not self.isVisible():
                self._reposition_bottom_center()
                self.show()
        elif state == JarvisState.IDLE:
            if self.isVisible() and not self.hide_timer.isActive():
                self.hide_timer.start(1200)
        else:
            self.hide_timer.stop()
            if self.isVisible():
                self.hide()
