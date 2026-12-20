from dataclasses import dataclass
from difflib import SequenceMatcher

from core.infra.config import config
from core.infra.logger_config import logger
from core.plugins.plugin_manager import plugin_manager
from core.shared.utils import normalize_text


@dataclass
class ResolutionResult:
    intent_name: str
    confidence: float
    is_system: bool
    source: str
    matched_phrase: str


class CommandResolver:
    SYSTEM_ALIASES = {
        "replay": [
            "repetir",
            "repete",
            "repetir ultimo comando",
            "faz de novo",
            "de novo",
        ],
        "create_macro": [
            "salvar como macro",
            "criar macro",
            "salve isso",
            "gravar sequencia",
        ],
        "media_pause": [
            "pausar",
            "pausa",
            "pausar musica",
            "parar musica",
            "pausar a musica",
        ],
        "media_play": [
            "continuar",
            "play",
            "despausar",
            "continuar musica",
            "tocar musica",
        ],
        "media_next": [
            "proxima musica",
            "proxima faixa",
            "avancar musica",
            "pular musica",
            "proxima",
        ],
        "media_prev": [
            "musica anterior",
            "voltar musica",
            "faixa anterior",
            "anterior",
        ],
        "sleep": [
            "dormir",
            "ir dormir",
            "vai dormir",
            "va dormir",
            "descansar",
            "va descansar",
            "parar de ouvir",
            "desativar",
        ],
        "mute": [
            "silenciar",
            "ficar mudo",
            "mudo",
            "mute",
        ],
    }

    def __init__(self) -> None:
        pass

    def get_available_commands_map(self) -> dict[str, str]:
        intents = plugin_manager.get_intents()
        available_commands_map = {}
        for i in intents:
            intent_name = i["intent"]
            available_commands_map[normalize_text(intent_name)] = intent_name
            for phrase in i.get("phrases", []):
                available_commands_map[normalize_text(phrase)] = intent_name

        for intent, aliases in self.SYSTEM_ALIASES.items():
            for alias in aliases:
                available_commands_map[normalize_text(alias)] = intent

        return available_commands_map

    def get_available_intent_names(self) -> list[str]:
        return list(set(self.get_available_commands_map().values()))

    def resolve(
        self, text: str, threshold: float | None = None
    ) -> ResolutionResult | None:
        if threshold is None:
            threshold = (
                config.get("ai", {}).get("nlp", {}).get("fuzzy_match_threshold", 0.75)
            )

        available_commands_map = self.get_available_commands_map()
        available_commands = list(available_commands_map.keys())
        normalized = normalize_text(text)

        # Stage 1: Exact Match
        if normalized in available_commands:
            matched_intent = available_commands_map[normalized]
            is_system = matched_intent in self.SYSTEM_ALIASES
            logger.info(f"Exact match found: {normalized} -> {matched_intent}")
            return ResolutionResult(
                intent_name=matched_intent,
                confidence=1.0,
                is_system=is_system,
                source="voice_exact",
                matched_phrase=normalized,
            )

        # Stage 2: Fuzzy Match
        best_match = None
        highest_ratio = 0.0
        media_articles = {"a", "o", "as", "os"}
        input_content_words = [
            w for w in normalized.split("_") if w and w not in media_articles
        ]
        for cmd in available_commands:
            candidate_intent = available_commands_map[cmd]
            if candidate_intent.startswith("media_"):
                cmd_content_words = [
                    w for w in cmd.split("_") if w and w not in media_articles
                ]
                if len(input_content_words) > len(cmd_content_words):
                    continue
            ratio = SequenceMatcher(None, normalized, cmd).ratio()
            if ratio > highest_ratio:
                highest_ratio = ratio
                best_match = cmd

        if best_match and highest_ratio > threshold:
            matched_intent = available_commands_map[best_match]
            is_system = matched_intent in self.SYSTEM_ALIASES
            logger.info(
                f"Fuzzy match found: {best_match} for {normalized} "
                f"(Score: {highest_ratio:.2f}) -> {matched_intent}"
            )
            return ResolutionResult(
                intent_name=matched_intent,
                confidence=highest_ratio,
                is_system=is_system,
                source="voice_fuzzy",
                matched_phrase=best_match,
            )

        return None
