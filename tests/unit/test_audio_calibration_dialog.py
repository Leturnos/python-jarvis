from unittest.mock import MagicMock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.runtime.state import JarvisState, state_manager
from core.ui.widgets.audio_calibration_dialog import AudioCalibrationDialog


def test_audio_calibration_dialog_wa_delete_on_close_child_timer_and_state_restore():
    _ = QApplication.instance() or QApplication([])
    original_state = state_manager.get_state()
    try:
        state_manager.set_state(JarvisState.SLEEPING)
        dlg = AudioCalibrationDialog(ui_adapter=MagicMock())
        assert dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose) is True
        dlg.show()
        assert state_manager.get_state() == JarvisState.CALIBRATING

        dlg._record_sample(0.9, 50.0)
        assert hasattr(dlg, "_step_advance_timer")
        assert dlg._step_advance_timer.isActive() is True

        dlg.reject()
        assert dlg._step_advance_timer.isActive() is False
        assert state_manager.get_state() == JarvisState.SLEEPING
    finally:
        state_manager.set_state(original_state)
