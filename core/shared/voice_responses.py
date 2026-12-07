from typing import Literal

from core.shared.utils import normalize_text

# Portuguese confirmation synonyms for voice approval workflow
CONFIRMATION_APPROVALS = ["sim", "confirma", "pode", "autorizo", "vai", "executa"]
CONFIRMATION_REJECTIONS = [
    "nao",
    "não",
    "cancela",
    "aborta",
    "esquece",
    "negativo",
    "para",
    "desautorizo",
]


def _matches_confirmation_phrase(
    norm_input: str, input_tokens: set[str], phrases: list[str]
) -> bool:
    for phrase in phrases:
        norm_phrase = normalize_text(phrase)
        if not norm_phrase:
            continue
        if "_" in norm_phrase:
            if f"_{norm_phrase}_" in f"_{norm_input}_":
                return True
        elif norm_phrase in input_tokens:
            return True
    return False


def evaluate_voice_confirmation(text: str) -> Literal["approve", "reject", "unknown"]:
    """Evaluates transcribed voice confirmation with tokenized reject-first semantics."""
    if not text or not isinstance(text, str):
        return "unknown"

    norm_input = normalize_text(text)
    if not norm_input:
        return "unknown"

    input_tokens = {tok for tok in norm_input.split("_") if tok}
    if not input_tokens:
        return "unknown"

    # Rejections take strict precedence so negated approvals ("não pode") reject safely.
    if _matches_confirmation_phrase(norm_input, input_tokens, CONFIRMATION_REJECTIONS):
        return "reject"
    if _matches_confirmation_phrase(norm_input, input_tokens, CONFIRMATION_APPROVALS):
        return "approve"
    return "unknown"
