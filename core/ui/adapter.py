import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Signal

from core.infra.config import config
from core.infra.logger_config import logger
from core.runtime.state import JarvisState, state_manager


class JarvisUIAdapter(QObject):
    """Adapter for JarvisUI that centralizes state and emits Qt Signals."""

    # Unified visual state snapshot: dict containing status, score, volume, state, and mode
    visual_state_updated = Signal(dict)
    calibration_data_updated = Signal(float, float)

    def __init__(self, wakeword_name: str | list[str]) -> None:
        super().__init__()
        if isinstance(wakeword_name, list):
            self.wakeword_name = ", ".join(wakeword_name)
        else:
            self.wakeword_name = wakeword_name

        self._visual_state = {
            "status": "Initializing...",
            "score": 0.0,
            "volume": 0,
            "state": state_manager.get_state(),
            "mode": config.get("voice_activation", {}).get("mode", "hybrid"),
        }

        self.controller: Any = None
        self._batch_depth = 0
        self._batch_dirty = False

        # Listen to backend state changes instead of polling
        state_manager.add_callback(self._on_backend_state_change)

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Coalesces multiple update() calls within a single audio frame into one signal emission."""
        self._batch_depth += 1
        try:
            yield
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0 and self._batch_dirty:
                self._batch_dirty = False
                self.visual_state_updated.emit(self._visual_state.copy())

    def _on_backend_state_change(
        self,
        old_state: JarvisState,
        new_state: JarvisState,
        context: dict[str, Any] | None,
    ) -> None:
        self._visual_state["state"] = new_state
        self.visual_state_updated.emit(self._visual_state.copy())

    def set_mode(self, mode: str) -> None:
        """Dynamically update active voice mode and notify UI listeners."""
        self._visual_state["mode"] = mode
        self.visual_state_updated.emit(self._visual_state.copy())

    def update(
        self,
        status: str | None = None,
        score: float | None = None,
        volume: Any = None,
        mode: str | None = None,
    ) -> None:
        updated = False
        if status is not None and self._visual_state["status"] != status:
            self._visual_state["status"] = status
            updated = True

        if score is not None:
            score_val = float(score)
            if self._visual_state["score"] != score_val:
                self._visual_state["score"] = score_val
                updated = True

        if volume is not None:
            vol_int = min(int(np.abs(volume).mean() / 500 * 100), 100)
            if self._visual_state["volume"] != vol_int:
                self._visual_state["volume"] = vol_int
                updated = True

        if mode is not None and self._visual_state["mode"] != mode:
            self._visual_state["mode"] = mode
            updated = True

        if updated:
            if self._batch_depth > 0:
                self._batch_dirty = True
            else:
                self.visual_state_updated.emit(self._visual_state.copy())

    def update_calibration(self, score: float, rms: float) -> None:
        """Emits real-time audio calibration metrics (openwakeword score and RMS volume)."""
        self.calibration_data_updated.emit(float(score), float(rms))

    def set_controller(self, controller: Any) -> None:
        """Stores a reference to the active controller for dynamic parameter updates."""
        self.controller = controller

    def apply_calibration(
        self,
        threshold: float,
        volume_multiplier: float,
        speech_rms: float | None = None,
    ) -> None:
        """Applies calibrated audio parameters directly to the active controller."""
        if hasattr(self, "controller") and self.controller is not None:
            if hasattr(self.controller, "apply_audio_calibration"):
                self.controller.apply_audio_calibration(
                    threshold, volume_multiplier, speech_rms
                )

    def get_live(self) -> Any:
        class DummyLive:
            def __enter__(self) -> None:
                pass

            def __exit__(self, *args: Any) -> None:
                pass

            def stop(self) -> None:
                pass

        return DummyLive()


class JarvisTrayAdapter:
    """Adapter for JarvisTray backend requirements."""

    def __init__(self, notifier: Any = None) -> None:
        self.notifier = notifier
        self.mute_until = 0.0
        state_manager.add_callback(self._on_state_change)

    def _on_state_change(
        self, _old: JarvisState, new_state: JarvisState, _ctx: Any = None
    ) -> None:
        if new_state != JarvisState.MUTED and self.mute_until != 0.0:
            self.mute_until = 0.0

    def set_mute(self, minutes: int) -> None:
        if minutes == 0:
            self.mute_until = 0.0
            state_manager.set_state(JarvisState.IDLE)
            logger.info("Jarvis unmuted.")
            if self.notifier:
                self.notifier.notify(
                    "Jarvis",
                    "Bem-vindo de volta! Estou ouvindo.",
                    level="success",
                )
        else:
            self.mute_until = time.time() + (minutes * 60)
            state_manager.set_state(JarvisState.MUTED)
            resume_at = (datetime.now() + timedelta(minutes=minutes)).strftime("%H:%M")
            msg = f"Jarvis silenciado. Voltarei a ouvir às {resume_at}."
            logger.info(msg)
            if self.notifier:
                self.notifier.notify("Jarvis", msg, level="info")

    def is_muted(self) -> bool:
        current_state = state_manager.get_state()
        if current_state != JarvisState.MUTED:
            self.mute_until = 0.0
            return current_state in (
                JarvisState.SLEEPING,
                JarvisState.SUSPENDED,
            )
        if self.mute_until == 0.0:
            return True
        if time.time() > self.mute_until:
            self.mute_until = 0.0
            state_manager.set_state(JarvisState.IDLE)
            logger.info("Auto-resuming: Jarvis is listening again.")
            if self.notifier:
                self.notifier.notify(
                    "Jarvis",
                    "Estou de volta! Ouvindo novamente.",
                    level="success",
                )
            return False
        return True
