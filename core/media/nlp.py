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
        "tocar",
        "toca",
        "coloca",
        "coloque",
        "bota",
        "musica",
        "musicas",
        "playlist",
        "playlists",
        "som",
        "algo",
        "bem",
        "muito",
        "pra",
        "para",
        "por",
        "com",
        "sem",
        "de",
        "e",
        "que",
        "me",
        "minha",
        "meu",
    }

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

    def score_query(self, query: str) -> tuple[str | None, float]:
        tokens = self._clean_tokens(query)
        if not tokens:
            return None, 0.0

        folded_query = " ".join(tokens)
        best_match = None
        best_score = 0.0

        for intent_name, kws in self.keywords.items():
            current_score = 0.0
            for kw in kws:
                if " " in kw and kw in folded_query:
                    current_score += 0.5
            for token in tokens:
                for kw in kws:
                    if " " in kw:
                        continue
                    if token.startswith(kw) or (
                        len(token) >= 4 and kw.startswith(token)
                    ):
                        current_score += 0.4
                        break  # count max once per token per intent

            if current_score > best_score:
                best_score = current_score
                best_match = intent_name

        if best_score >= 0.4:
            return best_match, best_score

        return None, best_score
