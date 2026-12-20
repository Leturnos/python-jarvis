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

    def try_resolve_local_playlist(self, text: str) -> ResolvedMediaPlan | None:
        """Attempts local pre-LLM curated playlist resolution via SpotifyProvider."""
        return self.spotify.resolve_local_text(text)

    def resolve_fallback(self) -> ResolvedMediaPlan:
        """Returns the Spotify fallback playlist plan (Liked Songs)."""
        return self.spotify.resolve_fallback()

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
