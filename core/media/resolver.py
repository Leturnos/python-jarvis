from core.execution.execution_plan import ExecutionStep, StepType
from core.media.models import (
    AutoplayStrategy,
    MediaAction,
    MediaIntent,
    ResolvedMediaPlan,
)
from core.media.providers.os_controller import OSMediaController
from core.media.providers.spotify import SpotifyProvider


class MediaResolver:
    def __init__(self) -> None:
        self.spotify = SpotifyProvider()

    def resolve_intent(self, intent: MediaIntent) -> ResolvedMediaPlan | None:
        if intent.action == MediaAction.PLAY_QUERY:
            return self.spotify.resolve(intent)

        # Return executable media-key step so handle_plan/dry-run/history track it
        key = OSMediaController.MAP.get(intent.action)
        steps = (
            [
                ExecutionStep(
                    type=StepType.HOTKEY,
                    payload={"keys": [key]},
                    description=f"Enviar tecla de mídia {key}",
                )
            ]
            if key
            else []
        )
        return ResolvedMediaPlan(steps=steps, strategy=AutoplayStrategy.NONE)
