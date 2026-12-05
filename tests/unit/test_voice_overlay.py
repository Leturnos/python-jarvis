from PySide6.QtWidgets import QApplication

from core.runtime.state import JarvisState
from core.ui.voice_overlay import VoiceOverlayHUD


def test_voice_overlay_state_update():
    _ = QApplication.instance() or QApplication([])
    hud = VoiceOverlayHUD()

    snapshot = {
        "status": "Ouvindo...",
        "score": 0.85,
        "volume": 45,
        "state": JarvisState.LISTENING,
    }
    hud.update_from_snapshot(snapshot)

    assert hud.isVisible() is True
    assert hud.status_label.text() == "Ouvindo..."


def test_voice_overlay_initial_and_ready():
    _ = QApplication.instance() or QApplication([])
    hud = VoiceOverlayHUD()

    assert hud.status_label.text() == "Jarvis Pronto"

    snapshot = {
        "status": "Ready",
        "score": 0.0,
        "volume": 0,
        "state": JarvisState.IDLE,
    }
    hud.update_from_snapshot(snapshot)
    assert hud.status_label.text() == "Pronto"


def test_voice_overlay_hud_renders_visible_pill_background():
    from unittest.mock import patch

    from PySide6.QtWidgets import QFrame

    app = QApplication.instance() or QApplication([])
    hud = VoiceOverlayHUD()
    assert isinstance(getattr(hud, "container_frame", None), QFrame)
    assert hud.container_frame.objectName() == "HUDContainer"
    hud.show()
    app.processEvents()
    img = hud.grab().toImage()
    hud.close()
    assert img.pixelColor(20, hud.height() // 2).alpha() > 150

    with patch.object(hud, "_reposition_bottom_center") as mock_reposition:
        hud.update_from_snapshot(
            {"status": "Pronto", "score": 0.0, "volume": 0, "state": JarvisState.IDLE}
        )
        mock_reposition.assert_not_called()
