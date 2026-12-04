import os
import sys
import unittest
from unittest.mock import patch

# Add the project root to sys.path to allow importing from core
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from PySide6.QtWidgets import QApplication, QDialog

from core.ui.security_ui import SecurityDialog


class TestSecurityDialog(unittest.TestCase):
    @patch("core.ui.security_ui.QDialog.exec")
    def test_initialization_and_ask_accept(self, mock_exec):
        mock_exec.return_value = QDialog.DialogCode.Accepted
        dialog = SecurityDialog("test action")
        self.assertEqual(dialog.action_desc, "test action")
        result = dialog.ask()
        self.assertTrue(result)
        self.assertTrue(dialog.user_result)
        self.assertTrue(dialog.confirmed_event.is_set())

    @patch("core.ui.security_ui.QDialog.exec")
    def test_ask_reject(self, mock_exec):
        mock_exec.return_value = QDialog.DialogCode.Rejected
        dialog = SecurityDialog("test action")
        result = dialog.ask()
        self.assertFalse(result)
        self.assertFalse(dialog.user_result)
        self.assertTrue(dialog.confirmed_event.is_set())

    def test_close_programmatically(self):
        dialog = SecurityDialog("test action")
        dialog.close()
        self.assertTrue(dialog.confirmed_event.is_set())
        self.assertFalse(dialog.user_result)


class TestSecurityDialogManager(unittest.TestCase):
    def setUp(self):
        # Ensure a QApplication instance exists
        self.app = QApplication.instance()
        if not self.app:
            self.app = QApplication([])

    def test_manager_on_show_and_approve(self):
        from threading import Event

        from core.ui.security_ui import SecurityDialogManager

        manager = SecurityDialogManager()
        result_box = {"result": False}
        done_event = Event()

        # Trigger show
        with (
            patch.object(QDialog, "show") as mock_show,
            patch.object(QDialog, "raise_"),
            patch.object(QDialog, "activateWindow"),
        ):
            manager._on_show_dialog("Test Action", result_box, done_event)
            mock_show.assert_called_once()
            self.assertIsNotNone(manager.active_dialog)

            # Test external approve triggers accept
            with patch.object(manager.active_dialog, "accept") as mock_accept:
                manager._on_approve()
                mock_accept.assert_called_once()

    def test_manager_on_show_and_reject(self):
        from threading import Event

        from core.ui.security_ui import SecurityDialogManager

        manager = SecurityDialogManager()
        result_box = {"result": False}
        done_event = Event()

        with (
            patch.object(QDialog, "show"),
            patch.object(QDialog, "raise_"),
            patch.object(QDialog, "activateWindow"),
        ):
            manager._on_show_dialog("Test Action", result_box, done_event)
            self.assertIsNotNone(manager.active_dialog)

            with patch.object(manager.active_dialog, "reject") as mock_reject:
                manager._on_reject()
                mock_reject.assert_called_once()

    def test_manager_finished_handler_sets_result_before_event(self):
        from threading import Event

        from core.ui.security_ui import SecurityDialogManager

        manager = SecurityDialogManager()
        result_box = {"result": False}
        done_event = Event()

        with (
            patch.object(QDialog, "show"),
            patch.object(QDialog, "raise_"),
            patch.object(QDialog, "activateWindow"),
        ):
            manager._on_show_dialog("Test Action", result_box, done_event)

            # Simulate finished with Accepted
            active_dialog = manager.active_dialog
            self.assertIsNotNone(active_dialog)
            active_dialog.finished.emit(int(QDialog.DialogCode.Accepted))

            self.assertTrue(result_box["result"])
            self.assertTrue(done_event.is_set())
            self.assertIsNone(manager.active_dialog)

    def test_manager_timeout(self):
        import threading

        from core.ui.security_ui import SecurityDialogManager

        manager = SecurityDialogManager()

        # Emulate calling from a secondary thread with immediate timeout
        result = [None]

        def worker():
            result[0] = manager.ask_authorization("Test Action", timeout=0.01)

        t = threading.Thread(target=worker)
        t.start()
        t.join()

        self.assertFalse(result[0])

    def test_security_dialog_secondary_thread_delegation(self):
        import threading

        from core.ui.security_ui import SecurityDialog, get_security_dialog_manager

        manager = get_security_dialog_manager()
        self.assertIsNotNone(manager)

        dialog = SecurityDialog("secondary thread action")
        result = [None]

        with patch.object(manager, "ask_authorization", return_value=True) as mock_ask:

            def worker():
                result[0] = dialog.ask()

            t = threading.Thread(target=worker)
            t.start()
            t.join()

            mock_ask.assert_called_once_with("secondary thread action", timeout=None)
            self.assertTrue(result[0])
            self.assertTrue(dialog.user_result)
            self.assertTrue(dialog.confirmed_event.is_set())


def test_security_dialog_plaintext_fadeout_lock_and_auto_reject():
    import time

    from PySide6.QtCore import Qt

    from core.ui.security_ui import SecurityDialogWidget

    _ = QApplication.instance() or QApplication([])
    dlg = SecurityDialogWidget("<b>EXEC</b>\n<!--\nSteps:\n- rm -->", timeout_seconds=1)
    assert dlg.cmd_box.textFormat() == Qt.TextFormat.PlainText
    dlg.show()
    dlg.reject()
    dlg.accept()  # Must NOT invert to Accepted during 190ms fade-out

    deadline = time.monotonic() + 1.5
    while dlg.isVisible() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)

    assert not dlg.isVisible()
    assert dlg.result() == QDialog.DialogCode.Rejected


def test_security_dialog_auto_rejects_when_countdown_reaches_zero():
    from core.ui.security_ui import SecurityDialogWidget

    _ = QApplication.instance() or QApplication([])
    dlg = SecurityDialogWidget("Run cmd", timeout_seconds=1)
    dlg.show()
    dlg._countdown_timer.start()
    dlg._tick_count = 1
    with patch.object(dlg, "reject", wraps=dlg.reject) as mock_reject:
        dlg._on_countdown_tick()
        mock_reject.assert_called_once()
    assert dlg._countdown_timer.isActive() is False
    assert dlg._closing_animated is True
    dlg.close()


def test_security_dialog_manager_timeout_alignment_delete_later_and_lock():
    import threading
    from threading import Event

    from core.ui.security_ui import SecurityDialogManager

    _ = QApplication.instance() or QApplication([])
    manager = SecurityDialogManager()
    assert hasattr(manager, "_auth_lock")

    # 1. Verify on_finished calls deleteLater()
    result_box = {"result": False}
    done_event = Event()
    with (
        patch.object(QDialog, "show"),
        patch.object(QDialog, "raise_"),
        patch.object(QDialog, "activateWindow"),
    ):
        manager._on_show_dialog("Test DeleteLater", result_box, done_event)
        dlg = manager.active_dialog
        assert dlg is not None
        with patch.object(dlg, "deleteLater") as mock_del:
            dlg.finished.emit(int(QDialog.DialogCode.Rejected))
            mock_del.assert_called_once()

    # 2. Verify ask_authorization default timeout aligns with dry_run.timeout_seconds + 2.0
    recorded_timeouts: list[float | None] = []

    class _FakeEvent:
        def wait(self, timeout=None):
            recorded_timeouts.append(timeout)
            return False

        def set(self):
            pass

    with (
        patch("core.ui.security_ui.Event", return_value=_FakeEvent()),
        patch.dict("core.ui.security_ui.config", {"dry_run": {"timeout_seconds": 12}}),
    ):
        res_box = [None]

        def worker():
            res_box[0] = manager.ask_authorization("Aligned timeout action")

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=2.0)

    assert res_box[0] is False
    assert recorded_timeouts == [14.0]

    # 3. Verify concurrent ask_authorization calls are serialized by _auth_lock
    overlap_detected = False
    active_count = 0
    count_lock = threading.Lock()
    order: list[str] = []

    class _ImmediateEvent:
        def wait(self, timeout=None):
            nonlocal overlap_detected, active_count
            with count_lock:
                active_count += 1
                if active_count > 1:
                    overlap_detected = True
            time.sleep(0.05)
            with count_lock:
                active_count -= 1
            return True

        def set(self):
            pass

    import time

    from PySide6.QtCore import Qt

    def fake_emit(desc, res_box_arg, done_ev_arg):
        order.append(desc)
        res_box_arg["result"] = True

    manager.show_requested.disconnect(manager._on_show_dialog)
    manager.show_requested.connect(fake_emit, Qt.ConnectionType.DirectConnection)
    try:
        with patch("core.ui.security_ui.Event", side_effect=lambda: _ImmediateEvent()):
            t1 = threading.Thread(
                target=lambda: manager.ask_authorization("first", timeout=1.0)
            )
            t2 = threading.Thread(
                target=lambda: manager.ask_authorization("second", timeout=1.0)
            )
            t1.start()
            t2.start()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
    finally:
        manager.show_requested.disconnect(fake_emit)
        manager.show_requested.connect(manager._on_show_dialog)

    assert overlap_detected is False
    assert len(order) == 2


if __name__ == "__main__":
    unittest.main()
