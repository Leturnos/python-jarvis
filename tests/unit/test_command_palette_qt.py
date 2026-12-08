import threading
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from core.ui.command_palette_qt import QtCommandPalette, QtCommandPaletteDialog


def test_command_palette_qt_filtering():
    _ = QApplication.instance() or QApplication([])
    dispatcher = MagicMock()
    palette = QtCommandPalette(dispatcher)

    palette.all_commands = [
        {
            "label": "🔌 media_control — Control Media",
            "action_type": "plugin",
            "intent": "media_control",
            "risk_level": "safe",
        },
        {
            "label": "🕒 abrir spotify",
            "action_type": "history",
            "command_text": "abrir spotify",
            "intent": "system_cmd",
            "risk_level": "safe",
        },
    ]
    palette._filter_commands("spotify")

    assert len(palette.filtered_commands) == 1
    assert palette.filtered_commands[0]["command_text"] == "abrir spotify"


def test_command_palette_qt_categories_ordering():
    _ = QApplication.instance() or QApplication([])
    dispatcher = MagicMock()
    palette = QtCommandPalette(dispatcher)

    palette.all_commands = [
        {
            "label": "🕒 abrir spotify",
            "action_type": "history",
            "command_text": "abrir spotify",
            "category": "Histórico",
        },
        {
            "label": "🎵 Media Control [Mídia] — Control Media",
            "action_type": "plugin",
            "intent": "media_control",
            "category": "Mídia",
            "risk_level": "safe",
        },
    ]
    palette.filtered_commands = palette.all_commands.copy()
    palette.current_query = ""

    dialog = QtCommandPaletteDialog(palette)
    dialog._refresh_list()

    # History section should be at top when search is empty
    assert dialog.list_widget.item(0).text() == "── 🕒 HISTÓRICO RECENTE ──"
    assert "abrir spotify" in dialog.list_widget.item(1).text()
    # Categorized plugin section follows
    assert dialog.list_widget.item(2).text() == "── 🎵 MÍDIA & ÁUDIO ──"
    assert "Media Control" in dialog.list_widget.item(3).text()


def test_command_palette_tag_filtering():
    _ = QApplication.instance() or QApplication([])
    dispatcher = MagicMock()
    palette = QtCommandPalette(dispatcher)

    palette.all_commands = [
        {
            "label": "💻 Iniciar Backend [Desenvolvimento]",
            "category": "Desenvolvimento",
            "action_type": "plugin",
            "intent": "iniciar_backend",
            "description": "Ligar servidor",
        },
        {
            "label": "🖥️ Calculadora [Sistema]",
            "category": "Sistema",
            "action_type": "plugin",
            "intent": "abrir_calculadora",
            "description": "Calculadora",
        },
    ]

    palette._filter_commands("@dev")
    assert len(palette.filtered_commands) == 1
    assert palette.filtered_commands[0]["intent"] == "iniciar_backend"

    palette._filter_commands("@sys calc")
    assert len(palette.filtered_commands) == 1
    assert palette.filtered_commands[0]["intent"] == "abrir_calculadora"

    palette._filter_commands("@dev calc")
    assert len(palette.filtered_commands) == 0


def test_command_palette_run_action_resets_state_to_idle() -> None:
    from core.runtime.state import JarvisState, state_manager

    dispatcher = MagicMock()

    # Simulate dispatcher leaving state in EXECUTING (the bug!)
    def mock_dispatch(text: str) -> bool:
        state_manager.set_state(JarvisState.EXECUTING)
        return True

    dispatcher.dispatch.side_effect = mock_dispatch

    palette = QtCommandPalette(dispatcher)
    state_manager.set_state(JarvisState.IDLE)

    cmd = {
        "label": "🕒 abrir spotify",
        "action_type": "history",
        "command_text": "abrir spotify",
    }

    # Capture thread to join it
    original_thread = threading.Thread
    threads = []

    def capturing_thread(*args, **kwargs):
        t = original_thread(*args, **kwargs)
        threads.append(t)
        return t

    with patch("threading.Thread", side_effect=capturing_thread):
        palette._run_command_action(cmd)

    for t in threads:
        t.join(timeout=2.0)

    # Must be reset to IDLE, not stuck in EXECUTING
    assert state_manager.get_state() == JarvisState.IDLE


def test_command_palette_deactivate_behavior():
    _ = QApplication.instance() or QApplication([])
    palette = QtCommandPalette(MagicMock())
    dialog = QtCommandPaletteDialog(palette)

    # Simulate initial WindowDeactivate before ever being activated
    dialog._is_active = False
    deactivate_event = QEvent(QEvent.Type.WindowDeactivate)
    handled = dialog.eventFilter(dialog, deactivate_event)
    assert handled is False  # Does NOT swallow or hide

    # Simulate WindowActivate
    activate_event = QEvent(QEvent.Type.WindowActivate)
    dialog.eventFilter(dialog, activate_event)
    assert dialog._is_active is True

    # Now a true WindowDeactivate should hide the dialog
    with patch.object(dialog, "hide") as mock_hide:
        dialog.eventFilter(dialog, deactivate_event)
        mock_hide.assert_called_once()
        assert dialog._is_active is False


def test_command_palette_does_not_clobber_sleeping_state() -> None:
    from core.runtime.state import JarvisState, state_manager

    original = state_manager.get_state()
    try:
        state_manager.set_state(JarvisState.IDLE)
        disp = MagicMock()
        disp.dispatch.side_effect = lambda _t: state_manager.set_state(
            JarvisState.SLEEPING
        )
        palette = QtCommandPalette(disp)

        original_thread = threading.Thread
        threads: list[threading.Thread] = []

        def capturing(*args, **kwargs):
            t = original_thread(*args, **kwargs)
            threads.append(t)
            return t

        with patch("threading.Thread", side_effect=capturing):
            palette._run_command_action(
                {"action_type": "history", "command_text": "dormir"}
            )
        for t in threads:
            t.join(timeout=2.0)

        assert state_manager.get_state() == JarvisState.SLEEPING
    finally:
        state_manager.set_state(original)


def test_command_palette_plugin_populates_input_context_and_couninitializes() -> None:
    from core.runtime.state import JarvisState, state_manager

    original = state_manager.get_state()
    try:
        state_manager.set_state(JarvisState.IDLE)
        disp = MagicMock()
        palette = QtCommandPalette(disp)
        original_thread = threading.Thread
        threads: list[threading.Thread] = []

        def capturing(*args, **kwargs):
            t = original_thread(*args, **kwargs)
            threads.append(t)
            return t

        with (
            patch("threading.Thread", side_effect=capturing),
            patch("pythoncom.CoInitialize"),
            patch("pythoncom.CoUninitialize") as mock_couninit,
        ):
            palette._run_command_action(
                {
                    "action_type": "plugin",
                    "intent": "abrir_calc",
                    "risk_level": "safe",
                    "label": "Abrir Calculadora",
                }
            )
            for t in threads:
                t.join(timeout=2.0)

        assert disp.last_input_source == "command_palette"
        assert disp.last_input_text == "Abrir Calculadora"
        payload = disp.handle_dynamic.call_args[0][0]
        assert payload["description"] == "Abrir Calculadora"
        mock_couninit.assert_called_once()
    finally:
        state_manager.set_state(original)
