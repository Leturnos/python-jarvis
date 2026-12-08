from core.media.nlp import NLPProcessor


def test_nlp_scoring():
    processor = NLPProcessor("data/media/playlists.json")
    # Mock data directly for deterministic testing
    processor.keywords = {"happy_hits": ["alegre", "feliz", "animad"]}

    match, score = processor.score_query("quero ouvir uma musica muito feliz e animada")
    assert match == "happy_hits"
    assert score >= 0.8  # feliz (+0.4) and animada (+0.4)

    match_none, score_none = processor.score_query("nostalgico")
    assert match_none is None
    assert score_none == 0.0


def test_nlp_no_false_positive_on_short_portuguese_stopwords_and_matches_accents(
    tmp_path,
):
    import json

    p = tmp_path / "playlists.json"
    p.write_text(
        json.dumps(
            {
                "keywords": {
                    "happy_hits": ["alegre"],
                    "workout": ["exercicio"],
                    "chill": ["dormir"],
                }
            }
        ),
        encoding="utf-8",
    )
    nlp = NLPProcessor(str(p))
    assert nlp.score_query("música para a noite")[0] is None
    assert nlp.score_query("música do filme")[0] is None
    assert nlp.score_query("playlist de exercício")[0] == "workout"
