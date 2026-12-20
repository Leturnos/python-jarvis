import json
import re
import shutil
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from core.execution.execution_plan import ExecutionStep, StepType
from core.infra.logger_config import logger
from core.media.models import (
    AutoplayStrategy,
    MediaAction,
    MediaIntent,
    QueryType,
    ResolvedMediaPlan,
)
from core.media.nlp import NLPProcessor, _fold_accents
from core.shared.constants import Timing
from core.shared.paths import get_app_root, get_user_data_dir

_EXCLUDED_PLATFORM_TOKENS = frozenset(
    {
        "youtube",
        "yt",
        "netflix",
        "twitch",
        "deezer",
        "soundcloud",
        "vimeo",
        "tiktok",
        "globoplay",
        "disney",
    }
)
_EXCLUDED_PLATFORM_PHRASES = ("apple music", "prime video", "amazon music")
_EXCLUDED_INTENT_TOKENS = frozenset(
    {
        "abaixa",
        "abaixar",
        "diminui",
        "diminuir",
        "aumenta",
        "aumentar",
        "volume",
        "mutar",
        "muta",
        "mudo",
        "tira",
        "tirar",
        "desliga",
        "desligar",
        "pausa",
        "pausar",
        "parar",
        "qual",
        "quais",
        "como",
        "quem",
        "porque",
        "quando",
    }
)
_PLAYBACK_VERBS = frozenset(
    {
        "toca",
        "tocar",
        "toque",
        "coloca",
        "colocar",
        "coloque",
        "bota",
        "botar",
        "bote",
        "poe",
        "ouvir",
        "escutar",
        "reproduz",
        "reproduzir",
        "reproduza",
    }
)
_LEADING_STOP_TOKENS = frozenset({"para", "pare"})
_MUSIC_CONTEXT_NOUNS = frozenset(
    {
        "spotify",
        "musica",
        "musicas",
        "playlist",
        "playlists",
        "som",
        "trilha",
        "trilhas",
        "cancao",
        "cancoes",
    }
)
_LISTENING_VERBS = frozenset({"ouvir", "escutar", "toca", "tocar", "toque"})
_MOOD_ACTIVITY_CUES = frozenset({"para", "pra", "algo"})

DEFAULT_PLAYLISTS_CATALOG: dict[str, Any] = {
    "intents": {
        "happy_hits": "spotify:playlist:37i9dQZF1DXdPec7aLTmlC",
        "focus": "spotify:playlist:37i9dQZF1DWZeKCadgRdKQ",
        "workout": "spotify:playlist:37i9dQZF1DXe6bgV3TmZOL",
        "chill": "spotify:playlist:37i9dQZF1EVHGWrwldPRtj",
        "sad_songs": "spotify:playlist:2pnoYeER1oat11B3Vkpnm7",
        "party": "spotify:playlist:37i9dQZF1DXaXB8fQg7xif",
        "gaming": "spotify:playlist:37i9dQZF1DWTyiBJ6yEqeu",
        "fallback_playlist": "spotify:user:spotify:collection",
    },
    "keywords": {
        "happy_hits": [
            "alegre",
            "feliz",
            "animad",
            "pra cima",
            "bom humor",
            "radiante",
        ],
        "focus": [
            "focar",
            "concentrar",
            "estudar",
            "trabalhar",
            "foco",
            "produtividade",
            "ler",
        ],
        "workout": [
            "treinar",
            "malhar",
            "academia",
            "correr",
            "exercicio",
            "treino",
            "peso",
        ],
        "chill": [
            "relaxar",
            "calma",
            "dormir",
            "tranquil",
            "paz",
            "suave",
            "descansar",
        ],
        "sad_songs": ["triste", "bad", "melancolic", "chorar", "depre", "fossa"],
        "party": ["festa", "curtir", "comemorar", "dancar", "balada", "agito"],
        "gaming": [
            "jogar",
            "jogo",
            "jogos",
            "gamer",
            "game",
            "videogame",
            "videogames",
            "partida",
            "lol",
            "cs",
            "valorant",
        ],
    },
}


class SpotifyProvider:
    def __init__(self, playlists_path: str | Path | None = None) -> None:
        if playlists_path is None:
            target_path = get_user_data_dir() / "media" / "playlists.json"
            seed_path = get_app_root() / "data" / "media" / "playlists.json"
            self._ensure_playlists_file(target_path, seed_path=seed_path)
            self.playlists_path = str(target_path)
        else:
            p = Path(playlists_path)
            resolved = p if p.is_absolute() else get_app_root() / p
            if playlists_path == "data/media/playlists.json":
                self._ensure_playlists_file(resolved)
            self.playlists_path = str(resolved)
        self.nlp = NLPProcessor(self.playlists_path)

    @staticmethod
    def _ensure_playlists_file(
        target_path: Path, seed_path: Path | None = None
    ) -> None:
        """Creates playlists.json in user data dir, seeding from app root or defaults if missing."""
        if target_path.exists():
            return
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if (
                seed_path is not None
                and seed_path.exists()
                and seed_path.resolve() != target_path.resolve()
            ):
                shutil.copy2(seed_path, target_path)
                return
            with open(target_path, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_PLAYLISTS_CATALOG, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _load_intents(self) -> dict[str, Any]:
        try:
            with open(self.playlists_path, encoding="utf-8") as f:
                return cast(dict[str, Any], json.load(f).get("intents", {}))
        except Exception:
            return dict(DEFAULT_PLAYLISTS_CATALOG["intents"])

    @staticmethod
    def _encode_search_uri(query: str) -> str:
        """Encodes non-ASCII characters in Spotify search query while preserving '+' for spaces."""
        parts = [quote(part, safe="") for part in query.strip().split()]
        return f"spotify:search:{'+'.join(parts)}"

    def _build_plan(
        self,
        *,
        uri: str,
        description_query: str,
        strategy: AutoplayStrategy,
        confidence: float,
        playlist_key: str | None,
        source: str,
        branch: str,
    ) -> ResolvedMediaPlan:
        logger.info(
            "SpotifyProvider resolved [source=%s] [branch=%s] playlist_key=%s "
            "score=%.2f strategy=%s uri=%s catalog=%s",
            source,
            branch,
            playlist_key,
            confidence,
            strategy.value,
            uri,
            self.playlists_path,
        )
        steps = [
            ExecutionStep(
                type=StepType.OPEN_APP,
                payload={"target": uri},
                description=f"Open Spotify: {description_query}",
            ),
            ExecutionStep(
                type=StepType.WAIT,
                payload={"duration": Timing.MEDIA_STARTUP_DELAY},
                description="Wait for Spotify load",
            ),
        ]
        if strategy in (AutoplayStrategy.TAB_ENTER, AutoplayStrategy.MEDIA_KEY):
            steps.append(
                ExecutionStep(
                    type=StepType.FOCUS_WINDOW,
                    payload={"target": "spotify"},
                    description="Focus Spotify",
                )
            )

        return ResolvedMediaPlan(
            steps=steps,
            strategy=strategy,
            confidence=confidence,
            playlist_key=playlist_key,
        )

    def resolve_fallback(self) -> ResolvedMediaPlan:
        """Returns a playback plan targeting the configured fallback playlist (Liked Songs)."""
        intents_dict = self._load_intents()
        fallback_uri = str(
            intents_dict.get("fallback_playlist")
            or DEFAULT_PLAYLISTS_CATALOG["intents"]["fallback_playlist"]
        )
        return self._build_plan(
            uri=fallback_uri,
            description_query="fallback_playlist",
            strategy=AutoplayStrategy.MEDIA_KEY,
            confidence=0.0,
            playlist_key="fallback_playlist",
            source="fallback",
            branch="fallback",
        )

    @staticmethod
    def passes_local_music_gate(text: str) -> bool:
        """Pure-string pre-check for Stage 2 local playlist routing (zero disk I/O)."""
        if not text or "?" in text:
            return False

        lowered = text.lower()
        folded = _fold_accents(lowered)
        if any(phrase in folded for phrase in _EXCLUDED_PLATFORM_PHRASES):
            return False
        if re.search(r"\bpor\s+que\b", folded):
            return False

        raw_words = re.findall(r"\b\w+\b", folded)
        if not raw_words or raw_words[0] in _LEADING_STOP_TOKENS:
            return False
        word_set = set(raw_words)

        if word_set & _EXCLUDED_PLATFORM_TOKENS:
            return False
        if word_set & _EXCLUDED_INTENT_TOKENS:
            return False
        has_playback_verb = bool(word_set & _PLAYBACK_VERBS) or bool(
            re.search(r"\bpôr\b", lowered)
        )
        if not has_playback_verb:
            return False

        return bool(word_set & _MUSIC_CONTEXT_NOUNS) or (
            bool(word_set & _LISTENING_VERBS) and bool(word_set & _MOOD_ACTIVITY_CUES)
        )

    def resolve_local_text(self, text: str) -> ResolvedMediaPlan | None:
        """Resolves curated playlists locally before LLM invocation using strict music-intent guardrails."""
        if not self.passes_local_music_gate(text):
            return None

        match_key, score, unmatched = self.nlp.score_query_details(text)
        if (
            not match_key
            or match_key == "fallback_playlist"
            or score < 0.4
            or unmatched > 0
        ):
            return None

        intents_dict = self._load_intents()
        uri = intents_dict.get(match_key)
        if not uri:
            return None

        return self._build_plan(
            uri=str(uri),
            description_query=text.strip(),
            strategy=AutoplayStrategy.MEDIA_KEY,
            confidence=score,
            playlist_key=match_key,
            source="local",
            branch="curated",
        )

    def resolve(self, intent: MediaIntent) -> ResolvedMediaPlan | None:
        if intent.action == MediaAction.PLAY_QUERY:
            intents_dict = self._load_intents()
            query = intent.query.strip().lower() if intent.query else ""
            raw_text = intent.raw_text.strip() if intent.raw_text else ""
            q_type = intent.query_type

            uri: str | None = None
            strategy = AutoplayStrategy.MEDIA_KEY
            confidence = 1.0
            playlist_key: str | None = None
            branch = "curated"

            if q_type == QueryType.ENTITY:
                if query:
                    uri = self._encode_search_uri(query)
                    strategy = AutoplayStrategy.TAB_ENTER
                    branch = "entity_search"
                else:
                    uri = (
                        intents_dict.get("fallback_playlist")
                        or (DEFAULT_PLAYLISTS_CATALOG["intents"]["fallback_playlist"])
                    )
                    strategy = AutoplayStrategy.MEDIA_KEY
                    confidence = 0.0
                    playlist_key = "fallback_playlist"
                    branch = "fallback"
            else:
                # MOOD or MIXED
                match_key, score = self.nlp.score_query(query)
                if (
                    (not match_key or score < 0.4)
                    and raw_text
                    and _fold_accents(raw_text.lower()) != _fold_accents(query)
                ):
                    match_key, score = self.nlp.score_query(raw_text)

                if (
                    match_key
                    and match_key != "fallback_playlist"
                    and score >= 0.4
                    and intents_dict.get(match_key)
                ):
                    uri = intents_dict.get(match_key)
                    confidence = score
                    playlist_key = match_key
                    strategy = AutoplayStrategy.MEDIA_KEY
                    branch = "curated"
                else:
                    terms = self.nlp.extract_meaningful_terms(query)
                    if terms:
                        search_query = f"playlist {' '.join(terms)}"
                        uri = self._encode_search_uri(search_query)
                        strategy = AutoplayStrategy.TAB_ENTER
                        confidence = 0.5
                        playlist_key = None
                        branch = "genre_search"
                    else:
                        uri = (
                            intents_dict.get("fallback_playlist")
                            or (
                                DEFAULT_PLAYLISTS_CATALOG["intents"][
                                    "fallback_playlist"
                                ]
                            )
                        )
                        confidence = 0.0
                        playlist_key = "fallback_playlist"
                        strategy = AutoplayStrategy.MEDIA_KEY
                        branch = "fallback"

            # Absolute fallback if json is broken
            if not uri:
                if query:
                    uri = self._encode_search_uri(query)
                    strategy = AutoplayStrategy.TAB_ENTER
                    branch = "entity_search"
                else:
                    uri = DEFAULT_PLAYLISTS_CATALOG["intents"]["fallback_playlist"]
                    strategy = AutoplayStrategy.MEDIA_KEY
                    playlist_key = "fallback_playlist"
                    confidence = 0.0
                    branch = "fallback"

            return self._build_plan(
                uri=str(uri),
                description_query=query or "fallback_playlist",
                strategy=strategy,
                confidence=confidence,
                playlist_key=playlist_key,
                source="llm",
                branch=branch,
            )
        return None
