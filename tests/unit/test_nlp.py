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


def test_nlp_matches_videogame_and_gameplay_against_legacy_catalog(tmp_path):
    import json

    p = tmp_path / "playlists.json"
    p.write_text(
        json.dumps({"keywords": {"gaming": ["jogar", "jogo", "game", "play"]}}),
        encoding="utf-8",
    )
    nlp = NLPProcessor(str(p))

    match, score = nlp.score_query("música de videogame")
    assert match == "gaming"
    assert score >= 0.4

    match_pl, score_pl = nlp.score_query("trilha de videogames")
    assert match_pl == "gaming"
    assert score_pl >= 0.4

    match_gp, score_gp = nlp.score_query("música de gameplay")
    assert match_gp == "gaming"
    assert score_gp >= 0.4


def test_nlp_safe_substring_protects_legacy_play_keyword(tmp_path):
    import json

    p = tmp_path / "playlists.json"
    p.write_text(
        json.dumps(
            {
                "keywords": {
                    "gaming": ["jogar", "jogo", "gamer", "game", "play"],
                    "workout": ["treino"],
                }
            }
        ),
        encoding="utf-8",
    )
    nlp = NLPProcessor(str(p))

    # Legacy 4-char 'play' must not match Coldplay, Playboi Carti, or replay
    assert nlp.score_query("toca Coldplay")[0] is None
    assert nlp.score_query("toca Playboi Carti")[0] is None
    assert nlp.score_query("replay")[0] is None

    # Safe 5+ char substrings still match
    assert nlp.score_query("música progamer")[0] == "gaming"
    assert nlp.score_query("música pretreino")[0] == "workout"


def test_nlp_score_query_details_reports_unmatched_tokens(tmp_path):
    import json

    p = tmp_path / "playlists.json"
    p.write_text(
        json.dumps(
            {
                "keywords": {
                    "gaming": ["jogo", "jogar", "game", "valorant"],
                    "sad_songs": ["bad"],
                    "workout": ["peso"],
                }
            }
        ),
        encoding="utf-8",
    )
    nlp = NLPProcessor(str(p))

    match, score, unmatched = nlp.score_query_details(
        "coloca musica de jogo no spotify"
    )
    assert match == "gaming"
    assert score >= 0.4
    assert unmatched == 0

    match_vg, score_vg, unmatched_vg = nlp.score_query_details(
        "coloca musica de videogame no spotify"
    )
    assert match_vg == "gaming"
    assert score_vg >= 0.4
    assert unmatched_vg == 0

    match_val, _, unmatched_val = nlp.score_query_details(
        "coloca musica pra jogar valorant"
    )
    assert match_val == "gaming"
    assert unmatched_val == 0

    match_bb, _, unmatched_bb = nlp.score_query_details("toca Bad Bunny")
    assert match_bb == "sad_songs"
    assert unmatched_bb == 1

    match_pp, _, unmatched_pp = nlp.score_query_details("toca Peso Pluma")
    assert match_pp == "workout"
    assert unmatched_pp == 1

    match_z, _, unmatched_z = nlp.score_query_details("toca musica do jogo Zelda")
    assert match_z == "gaming"
    assert unmatched_z == 1


def test_nlp_extract_meaningful_terms_preserves_accents_and_strips_stopwords():
    nlp = NLPProcessor("data/media/playlists.json")
    assert nlp.extract_meaningful_terms("música pop") == ["pop"]
    assert nlp.extract_meaningful_terms("música eletrônica") == ["eletrônica"]
    assert nlp.extract_meaningful_terms("coloca um rock clássico no spotify") == [
        "rock",
        "clássico",
    ]
    assert nlp.extract_meaningful_terms("coloca uma música aí no spotify") == []
    assert nlp.extract_meaningful_terms("toca alguma coisa por favor") == []


def test_default_playlists_catalog_includes_videogame_and_excludes_play():
    import json
    from pathlib import Path

    from core.media.providers.spotify import DEFAULT_PLAYLISTS_CATALOG

    bundled = json.loads(Path("data/media/playlists.json").read_text(encoding="utf-8"))
    for catalog in (DEFAULT_PLAYLISTS_CATALOG, bundled):
        gaming_kws = catalog["keywords"]["gaming"]
        assert "videogame" in gaming_kws
        assert "videogames" in gaming_kws
        assert "play" not in gaming_kws


def test_nlp_blocks_loose_reverse_prefix_short_prefix_and_phrase_boundary_collisions():
    nlp = NLPProcessor("data/media/playlists.json")
    assert nlp.score_query("coloca o som do video")[0] is None
    assert nlp.score_query("toca musica para editar video")[0] is None
    assert nlp.score_query("toca musica de valor")[0] is None
    assert nlp.score_query("toca musica do lollapalooza")[0] is None
    assert nlp.score_query("compra cima")[0] is None


def test_spotify_gate_tokens_are_covered_by_nlp_stopwords():
    from core.media.providers.spotify import (
        _MOOD_ACTIVITY_CUES,
        _MUSIC_CONTEXT_NOUNS,
        _PLAYBACK_VERBS,
    )

    gate_tokens = _PLAYBACK_VERBS | _MUSIC_CONTEXT_NOUNS | _MOOD_ACTIVITY_CUES
    missing = gate_tokens - NLPProcessor.STOPWORDS
    assert not missing, f"Gate tokens missing from NLPProcessor.STOPWORDS: {missing}"
