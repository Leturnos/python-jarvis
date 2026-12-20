import json
import re
import unicodedata


def _fold_accents(text: str) -> str:
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKD", text)
        if unicodedata.category(ch) != "Mn"
    )


class NLPProcessor:
    STOPWORDS = {
        "a",
        "o",
        "as",
        "os",
        "no",
        "na",
        "nos",
        "nas",
        "do",
        "da",
        "dos",
        "das",
        "em",
        "um",
        "uma",
        "uns",
        "umas",
        "quero",
        "ouvir",
        "ouca",
        "ouco",
        "escutar",
        "escuto",
        "tocar",
        "toca",
        "toque",
        "coloca",
        "colocar",
        "coloco",
        "coloque",
        "bota",
        "botar",
        "boto",
        "bote",
        "poe",
        "reproduz",
        "reproduzir",
        "reproduza",
        "musica",
        "musicas",
        "playlist",
        "playlists",
        "spotify",
        "som",
        "trilha",
        "trilhas",
        "cancao",
        "cancoes",
        "algo",
        "algum",
        "alguma",
        "coisa",
        "ai",
        "favor",
        "gostaria",
        "bem",
        "muito",
        "pra",
        "para",
        "pro",
        "pros",
        "pras",
        "por",
        "com",
        "sem",
        "de",
        "e",
        "que",
        "me",
        "minha",
        "meu",
        "tipo",
        "estilo",
        "genero",
    }

    COMPOUND_TOKEN_ALIASES: dict[str, tuple[str, ...]] = {
        "videogame": ("videogame", "game"),
        "videogames": ("videogames", "game"),
        "gameplay": ("gameplay", "game"),
        "gameplays": ("gameplays", "game"),
    }

    EXACT_ONLY_KEYWORDS = frozenset({"play"})

    def __init__(self, dict_path: str) -> None:
        self.keywords: dict[str, list[str]] = {}
        self._load_dict(dict_path)

    def _load_dict(self, path: str) -> None:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
                raw_kw = data.get("keywords", {})
                self.keywords = {
                    intent: [_fold_accents(str(kw).lower().strip()) for kw in kws if kw]
                    for intent, kws in raw_kw.items()
                }
        except Exception:
            pass

    def _clean_tokens(self, query: str) -> list[str]:
        folded = _fold_accents(query.lower())
        words = re.findall(r"\b\w+\b", folded)
        return [w for w in words if w not in self.STOPWORDS and len(w) >= 2]

    def extract_meaningful_terms(self, query: str) -> list[str]:
        """Extracts non-stopword terms from query while preserving original accents."""
        words = re.findall(r"\b\w+\b", query.lower())
        return [
            w for w in words if _fold_accents(w) not in self.STOPWORDS and len(w) >= 2
        ]

    @classmethod
    def _token_matches_keyword(cls, token: str, kw: str) -> bool:
        candidates = cls.COMPOUND_TOKEN_ALIASES.get(token, (token,))
        if kw in cls.EXACT_ONLY_KEYWORDS or len(kw) <= 3:
            return any(candidate == kw for candidate in candidates)
        return any(
            candidate.startswith(kw)
            or (
                len(candidate) >= 4
                and kw.startswith(candidate)
                and (len(kw) - len(candidate)) <= 2
            )
            or (len(kw) >= 5 and kw in candidate)
            for candidate in candidates
        )

    def score_query_details(self, query: str) -> tuple[str | None, float, int]:
        """Scores query against loaded keywords and returns (best_match, best_score, unmatched_tokens)."""
        tokens = self._clean_tokens(query)
        if not tokens:
            return None, 0.0, 0

        folded_query = " ".join(tokens)
        raw_folded_query = " ".join(
            re.findall(r"\b\w+\b", _fold_accents(query.lower()))
        )
        best_match: str | None = None
        best_score = 0.0
        best_unmatched = len(tokens)

        for intent_name, kws in self.keywords.items():
            current_score = 0.0
            matched_indices: set[int] = set()
            for kw in kws:
                if " " in kw:
                    kw_pattern = rf"\b{re.escape(kw)}\b"
                    if re.search(kw_pattern, folded_query) or re.search(
                        kw_pattern, raw_folded_query
                    ):
                        current_score += 0.5
                        kw_parts = set(kw.split())
                        for idx, token in enumerate(tokens):
                            if token in kw_parts:
                                matched_indices.add(idx)

            for idx, token in enumerate(tokens):
                for kw in kws:
                    if " " in kw:
                        continue
                    if self._token_matches_keyword(token, kw):
                        current_score += 0.4
                        matched_indices.add(idx)
                        break  # count max once per token per intent

            unmatched = len(tokens) - len(matched_indices)
            if current_score > best_score or (
                current_score == best_score
                and current_score > 0.0
                and unmatched < best_unmatched
            ):
                best_score = current_score
                best_match = intent_name
                best_unmatched = unmatched

        if best_score >= 0.4:
            return best_match, best_score, best_unmatched

        return None, best_score, len(tokens)

    def score_query(self, query: str) -> tuple[str | None, float]:
        match, score, _ = self.score_query_details(query)
        return match, score
