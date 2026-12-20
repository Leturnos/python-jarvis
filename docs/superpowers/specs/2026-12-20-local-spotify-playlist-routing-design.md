# Design Specification: Local-First Spotify Playlist Routing & Media Fallback Hardening

- **Date:** 2026-12-20
- **Status:** Implemented
- **Related Specs:**
  - `docs/superpowers/specs/2026-05-27-media-semantic-refinement.md`
  - `docs/superpowers/specs/2026-10-06-spotify-search-playback-design.md`
  - `docs/superpowers/specs/2026-12-03-v1-part2b-runtime-ui-audio-and-tools-polish-design.md`

---

## 1. Intent & Why

Although `AGENTS.md` defines Jarvis's routing priority as **Local Match (Plugins) → Media Match → LLM**, the current implementation only resolves basic OS transport controls (`pause`, `play`, `next`, `prev`) before the LLM (`CommandResolver.SYSTEM_ALIASES`). Every request to play a playlist or music (`PLAY_QUERY`) bypasses local matching and goes to the cloud LLM first; `playlists.json` and `NLPProcessor` are only consulted afterward inside `SpotifyProvider.resolve()`.

Two real production failures were observed in `%APPDATA%\Jarvis\logs\jarvis.log`:

1. **LLM Paraphrasing Breaks Curated Playlists (2026-12-20):**
   - User input: `"coloca musica de jogo no spotify"` (contains `"jogo"`, an exact keyword under `gaming` in `playlists.json`).
   - LLM output: `{"type": "media", "action": "PLAY_QUERY", "query": "música de videogame", "query_type": "mood"}`.
   - `NLPProcessor` stripped stopwords (`"musica"`, `"de"`) leaving `["videogame"]`. Because `NLPProcessor.score_query()` only checks prefix matching (`token.startswith(kw)`), `"videogame".startswith("game")` evaluated to `False`, yielding score `0.0` and falling back to `fallback_playlist` (`spotify:user:spotify:collection` — Liked Songs).
2. **Unregistered Genres Jump Straight to Liked Songs (2026-12-17):**
   - User input: `"coloca musica pop no spotify"`.
   - LLM output: `{"type": "media", "action": "PLAY_QUERY", "query": "música pop", "query_type": "mood"}`.
   - Because `"pop"` is not listed in `playlists.json`, `SpotifyProvider` immediately fell back to `fallback_playlist` (Liked Songs) instead of searching Spotify for a Pop playlist.
3. **Opaque Diagnostics:**
   - `SpotifyProvider.resolve()` does not log the resolved `playlists.json` path, matched `playlist_key`, score, resolution branch, or target URI, making failures hard to diagnose from `jarvis.log`.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
1. **Local-First Curated Playlist Routing:** Match requests targeting curated `playlists.json` moods/activities locally **before** invoking the LLM — consistently across both Voice (`core/execution/worker.py`) and Command Palette (`core/execution/dispatcher.py`).
2. **Dynamic Genre Playlist Search:** When a `mood` or `mixed` request does not match any curated playlist in `playlists.json` but contains meaningful terms (e.g., `"música pop"`, `"rock clássico"`), search Spotify for a playlist of that genre (`spotify:search:playlist+<terms>`) and autoplay the Top Result (`AutoplayStrategy.TAB_ENTER`).
3. **Preserve Entity Search:** Direct artist/track/album queries (e.g., `"Coloca ACDC"`, `"toca Linkin Park"`) continue to route through the LLM as `QueryType.ENTITY`, opening `spotify:search:<query>` and autoplaying the Top Result (`AutoplayStrategy.TAB_ENTER`).
4. **Scoped Liked-Songs Fallback:** Reserve `fallback_playlist` (`spotify:user:spotify:collection`) for:
   - Generic/vague requests with no specific mood, genre, or entity (e.g., `"coloca uma música"`, `"toca algo no Spotify"`), OR
   - Bounded runtime recovery when a Spotify search plan fails to start playback.
5. **Defense in Depth on the LLM → NLP Boundary:** Preserve original user text (`raw_text`) alongside the LLM's `query`, harden `NLPProcessor` against compound words (`videogame`) without causing false positives on artist names (`Coldplay`), instruct the LLM prompt not to paraphrase user keywords, and add structured `INFO` logging in `SpotifyProvider`.

### Non-Goals
- Integrating the Spotify Web API or OAuth authentication (Jarvis continues controlling Spotify Desktop via `spotify:` URIs and `SpotifyAutomator`).
- Building a local NER/entity parser to handle arbitrary artist/song requests (e.g., `"Coloca ACDC"`) without the LLM.
- Moving or changing the `%APPDATA%\Jarvis\data\media\playlists.json` storage layout or `SettingsTab` controls.
- Overwriting existing users' `%APPDATA%\Jarvis\data\media\playlists.json` files during upgrades.

### Anti-Goals
- **False-positive local media captures:** Non-music utterances like `"quero jogar valorant"`, `"abrir jogo"`, `"vou estudar agora"`, `"coloca um timer"`, or competitor-platform requests like `"tocar música de jogo no YouTube"` must **never** trigger local Spotify playback.
- **False-positive substring matches on existing user catalogs:** Existing users' `playlists.json` files already contain `"play"` under `gaming`. Hardening `NLPProcessor` must **never** cause `"toca Coldplay"` or `"replay"` to match `gaming`.
- **Breaking higher-priority routing:** YAML plugins and `CommandResolver.SYSTEM_ALIASES` (`media_pause`, `media_play`, `media_next`, `media_prev`, `replay`, `create_macro`, `sleep`, `mute`) must keep strictly higher priority than local playlist matching.
- **Unbounded fallback loops:** Runtime fallback to `fallback_playlist` must execute at most once per `handle_media()` call and must never trigger when a user denies dry-run confirmation or when Spotify is unreachable.

---

## 3. Constraints

- **Routing Priority (`AGENTS.md` #5):** `Plugins & System Aliases (CommandResolver)` → `Local Curated Playlist Match` → `LLM Fallback`.
- **Audit & Risk (`AGENTS.md` #2):** Local playlist executions must run through `ActionDispatcher.handle_plan()` with `RiskLevel.SAFE` so every execution is validated by `PromptGuard` and logged in `history_manager` (with `source="local_media"` and `confidence=score`).
- **Symmetric Normalization (`AGENTS.md` #3):** Text comparison must normalize accents and case symmetrically on both catalog keywords and user input.
- **Portable Paths (`AGENTS.md` #8):** Continue loading `get_user_data_dir() / "media" / "playlists.json"` seeded from `get_app_root() / "data" / "media" / "playlists.json"`.
- **Voice & Text Parity:** Voice (`worker.py`) and Command Palette (`dispatcher.py`) must invoke the same local playlist resolution path and the same `handle_media()` fallback behavior.
- **Backwards Compatibility:** All new parameters (`MediaIntent.raw_text`, `handle_media(..., raw_text=None)`) must default to `None` so existing callers and tests remain compatible.

---

## 4. Architecture & Design Decisions

### 4.1 End-to-End 4-Tier Resolution Flow

```mermaid
flowchart TD
    IN["User Input (Voice STT or Command Palette)"] --> S1{"Stage 1: CommandResolver<br/>(Plugins YAML + SYSTEM_ALIASES)"}
    S1 -- "Hit" --> EXEC_S1["Execute Plugin / System / OS Media Key"]
    S1 -- "Miss" --> S2{"Stage 2: Local Curated Playlist?<br/>(Music gate + playlists.json NLP >= 0.4)"}
    S2 -- "Hit (e.g. 'musica de jogo')" --> EXEC_LOCAL["Open Curated Playlist URI<br/>(MEDIA_KEY, no LLM)"]
    S2 -- "Miss" --> S3["Stage 3: LLM Fallback"]
    S3 --> MEDIA_CHK{"LLM returns type == 'media'?"}
    MEDIA_CHK -- "No" --> OTHER["Normal tool_call / action / chat"]
    MEDIA_CHK -- "Yes" --> SP["SpotifyProvider.resolve(intent + raw_text)"]

    SP --> QT{"query_type?"}
    QT -- "ENTITY (e.g. 'ACDC')" --> SEARCH_ENT["spotify:search:<query><br/>(TAB_ENTER -> Top Result)"]
    QT -- "MOOD / MIXED" --> NLP_CHK{"NLP match on query<br/>or raw_text >= 0.4?"}
    NLP_CHK -- "Yes" --> CURATED["Curated Playlist URI<br/>(MEDIA_KEY)"]
    NLP_CHK -- "No" --> TERMS{"Meaningful terms left?<br/>(e.g. 'pop', 'rock')"}
    TERMS -- "Yes" --> SEARCH_GENRE["spotify:search:playlist+<terms><br/>(TAB_ENTER -> Top Result)"]
    TERMS -- "No (vague / empty)" --> FALLBACK["fallback_playlist<br/>(Liked Songs, MEDIA_KEY)"]

    SEARCH_ENT --> PLAY_CHK{"Search playback started?"}
    SEARCH_GENRE --> PLAY_CHK
    PLAY_CHK -- "Yes" --> DONE["Done"]
    PLAY_CHK -- "No (1x bounded retry)" --> FALLBACK
```

### 4.2 Stage 1 Guard & Stage 2 Local Pre-LLM Curated Playlist Routing

#### Stage 1 Narrowing (`core/ai/command_resolver.py`) — *Designer's Call*
Currently, `CommandResolver.SYSTEM_ALIASES["media_play"]` contains `"tocar musica"` and runs `SequenceMatcher` fuzzy matching with threshold `0.75`. As a result, short requests like `"tocar música pop"` (`0.786`), `"toca musica pop"` (`0.815`), `"tocar musica feliz"` (`0.800`), `"tocar musica triste"` (`0.774`), and `"toca musica calma"` (`0.759`) are swallowed at Stage 1 as the OS Play/Pause media key and never reach Stage 2 or the LLM.

- **Decision:** Keep all `media_*` transport aliases (`media_play`, `media_pause`, `media_next`, `media_prev`) at Stage 1 for **exact matches** (and typo-only fuzzy matches with the same content-word count), but **reject fuzzy matches for `media_*` aliases whenever the normalized user input contains more non-article words than the alias** (ignoring Portuguese definite articles `{"a", "o", "as", "os"}`).
- **Effect:** `"tocar musica"`, `"tocar a musica"`, `"pular a música"`, `"avancar a musica"`, `"continuar"`, `"play"`, `"pausar musica"`, `"proxima musica"`, and `"voltar musica"` keep working identically at Stage 1, while `"tocar música pop"`, `"toca musica feliz"`, and `"toca musica calma"` pass cleanly to Stage 2 / Stage 3.

#### Stage 2: Local Curated Playlist Routing
**Where:** A single shared entry point on `ActionDispatcher`, e.g. `try_handle_local_playlist(text: str) -> bool`, invoked immediately after `CommandResolver.resolve(text)` returns `None` in both:
- `core/execution/worker.py` (`_handle_llm`, between Stage 2 `CommandResolver` and Stage 3 `llm_agent.process_instruction`)
- `core/execution/dispatcher.py` (`dispatch`, between `resolver.resolve(text)` and `llm_agent.process_instruction`)

**Music-Intent Gate (Strict Guardrails) — *Refined after Builder Review*:**
Before accepting a local pre-LLM playlist hit, `SpotifyProvider.resolve_local_text(text: str)` (invoked via `MediaResolver`) must satisfy **all five** conditions:
1. **No Excluded Platform:** Folded/lowercase text must not contain any non-Spotify platform term: `{"youtube", "yt", "netflix", "twitch", "deezer", "soundcloud", "vimeo", "tiktok", "globoplay", "disney"}` or multi-word `"apple music"`, `"prime video"`, `"amazon music"`.
2. **No Non-Playback / Volume / Question Intent:** Normalized text must not contain `?`, must not start with `"para"`/`"pare"`, must not contain two-word `"por que"`, and must not contain any token in `{"abaixa", "abaixar", "diminui", "diminuir", "aumenta", "aumentar", "volume", "mutar", "muta", "mudo", "tira", "tirar", "desliga", "desligar", "pausa", "pausar", "parar", "qual", "quais", "como", "quem", "porque", "quando"}`. (Note: `"para"` in mid-sentence remains allowed for `"toca música para estudar"`, while leading `"para a música de jogo por favor"` and `"por que toca música de jogo"` are blocked.)
3. **Playback/Listening Verb Present:** Normalized tokens must include at least one playback verb from `{"toca", "tocar", "toque", "coloca", "colocar", "coloque", "bota", "botar", "bote", "poe", "ouvir", "escutar", "reproduz", "reproduzir", "reproduza"}` (or explicit accented `"pôr"`, never unaccented `"por"` so `"por favor"` cannot trigger playback). (Prevents bare noun phrases without playback intent from firing.)
4. **Music/Playlist Context Present:** Normalized text must ALSO contain either:
   - An explicit music/Spotify noun: `{"spotify", "musica", "musicas", "playlist", "playlists", "som", "trilha", "trilhas", "cancao", "cancoes"}`, **OR**
   - An unambiguous listening verb (`{"ouvir", "escutar", "toca", "tocar", "toque"}`) paired with a mood/activity cue (`{"para", "pra", "algo"}`, e.g., `"toca algo pra relaxar"`, `"quero ouvir algo pra focar"`).
   *(This lets `"toca musica calma"` and `"toca algo pra dormir"` match locally, while bare `"toca Calma"` — which could be a song title — falls through to the LLM.)*
5. **Full Meaningful-Token Coverage (`unmatched_tokens == 0`):** Every meaningful non-stopword token produced by `NLPProcessor` must match a keyword of the winning curated intent (`score >= 0.4`, valid URI in `intents`, excluding `"fallback_playlist"`).
   - **Why:** Prevents artist/track collisions from being intercepted pre-LLM. Utterances like `"toca Bad Bunny"` (`"bunny"` unmatched), `"toca Peso Pluma"` (`"pluma"` unmatched), `"toca Game of Thrones"` (`"of"`, `"thrones"` unmatched), `"toca Playboi Carti"` (`"carti"` unmatched), `"toca musica do jogo Zelda"` (`"zelda"` unmatched), and `"coloca musica pop feliz"` (`"pop"` unmatched) all have unmatched tokens and cleanly fall through to the LLM.
   - Meanwhile, `"coloca musica de jogo no spotify"` (`["jogo"]`), `"toca playlist pra focar"` (`["focar"]`), `"coloca musica pra jogar valorant"` (`["jogar", "valorant"]`), and `"quero ouvir musica de academia"` (`["academia"]`) have 100% coverage and resolve locally in milliseconds.

**Behavior on Hit:**
- Sets `dispatcher.last_input_source = "local_media"` and `dispatcher.last_confidence = resolved_plan.confidence`.
- Logs `INFO`: local playlist match hit (`text`, `playlist_key`, `score`, `uri`).
- Builds and runs the `ExecutionPlan` (with `SPOTIFY_CLICK_PLAY` `click_type="playlist"`) through `handle_plan(plan)` (`RiskLevel.SAFE`), guaranteeing `PromptGuard` sanitization, dry-run compliance, and `history_manager` persistence.
- Returns `bool(handle_plan(plan))` (`True` or `False`) so Stage 2 **never** falls through to the LLM on dry-run refusal or runtime failure.

**Behavior on Miss:**
- Returns `None` silently (after a pure-string pre-check `passes_local_music_gate()` with zero disk I/O on non-music inputs) and execution falls through to the LLM as usual.

*(Builder note: In `worker.py`, `try_handle_local_playlist` runs before `tts_engine.warmup_async()` and `llm_agent.process_instruction()`, preserving fast local execution.)*

### 4.3 Hardened NLP Engine (`core/media/nlp.py`)

1. **Expanded `STOPWORDS`:** Add common Portuguese music-request filler words and `"spotify"` so they never pollute meaningful terms or trigger false matches:
   - Add: `"spotify"`, `"colocar"`, `"coloco"`, `"botar"`, `"boto"`, `"bote"`, `"poe"`, `"por"`, `"tocar"`, `"toque"`, `"escutar"`, `"escuto"`, `"trilha"`, `"trilhas"`, `"cancao"`, `"cancoes"`, `"alguma"`, `"algum"`, `"coisa"`, `"ai"`, `"favor"`, `"gostaria"`, `"ouca"`, `"ouco"`, `"pro"`, `"pros"`, `"pras"`, `"tipo"`, `"estilo"`, `"genero"`.
2. **Compound-Word Normalization (pre-tokenization):**
   - Normalize known compound gaming/media terms before tokenizing — specifically expanding `videogame(s)` → `video game` (and `gameplay(s)` → `game play`).
   - This ensures `"música de videogame"` matches `"game"` even on existing users' unmodified `%APPDATA%\Jarvis\data\media\playlists.json` files.
3. **Safe Substring & Prefix Matching:**
   - Multi-word phrase match uses word boundaries (`\b{kw}\b` → `+0.5`) against both cleaned and raw folded text.
   - Short keywords (`len(kw) <= 3` like `"lol"`, `"cs"`, `"bad"`, `"ler"`, `"paz"`) and legacy `"play"` require exact token match (`candidate == kw`).
   - Longer keywords (`len(kw) >= 4`) keep forward prefix (`candidate.startswith(kw)`) and bounded reverse-prefix (`len(candidate) >= 4 and kw.startswith(candidate) and len(kw) - len(candidate) <= 2`, preventing `"video"` → `"videogame"` or `"valor"` → `"valorant"`).
   - Add substring match **only for keywords with `len(kw) >= 5`** (`len(kw) >= 5 and kw in candidate` → `+0.4`).
4. **Coverage & Term-Extraction Helpers:**
   - `score_query_details(query: str) -> tuple[str | None, float, int]` (or similar helper returning `(best_match, best_score, unmatched_token_count)`) so Stage 2 can enforce 100% meaningful-token coverage (`unmatched_token_count == 0`), while `score_query(query)` preserves its existing `tuple[str | None, float]` return signature for backwards compatibility.
   - `extract_meaningful_terms(query: str) -> list[str]`: extracts non-stopword tokens of length `>= 2` from `query` while **preserving original accents** (matching against `STOPWORDS` via `_fold_accents(token.lower())`). Used by `SpotifyProvider` to distinguish an unregistered genre (`"música pop"` → `["pop"]`, `"música eletrônica"` → `["eletrônica"]`) from a vague/empty request (`"coloca uma música aí"` → `[]`).

### 4.4 Default Playlists Catalog (`core/media/providers/spotify.py` & `data/media/playlists.json`)

- Add `"videogame"` and `"videogames"` to the `gaming` keyword list in both `DEFAULT_PLAYLISTS_CATALOG` (`core/media/providers/spotify.py`) and `data/media/playlists.json`.
- Remove `"play"` from `gaming` in the default catalog (it is a playback verb, not a gaming-specific mood word; existing user files are untouched and remain protected by the `len(kw) >= 5` rule in Section 4.3).

### 4.5 Tiered Resolution in `SpotifyProvider` & `MediaIntent`

1. **`MediaIntent` (`core/media/models.py`):**
   - Add optional field `raw_text: str | None = None`.
   - `ActionDispatcher.handle_media(action_json, raw_text: str | None = None)` passes `raw_text or self.last_input_text` into `MediaIntent(action=..., query=..., query_type=..., raw_text=...)`.
2. **`SpotifyProvider.resolve(intent: MediaIntent)` (`core/media/providers/spotify.py`):**
   When `intent.action == MediaAction.PLAY_QUERY`:
   - **Branch A — `QueryType.ENTITY`:**
     - Clean whitespace from `query`.
     - If non-empty: `uri = self._encode_search_uri(query)`, `strategy = AutoplayStrategy.TAB_ENTER`, `playlist_key = None`.
     - If empty: resolve `fallback_playlist` (`AutoplayStrategy.MEDIA_KEY`).
   - **Branch B — `QueryType.MOOD`, `QueryType.MIXED`, or `None`:**
     1. Run `self.nlp.score_query(query)`.
     2. If score `< 0.4` and `intent.raw_text` is provided (and normalized `raw_text != query`): run `self.nlp.score_query(intent.raw_text)`.
     3. If a curated `match_key` is found (`score >= 0.4`) and `intents_dict.get(match_key)` exists:
        - `uri = intents_dict[match_key]`
        - `strategy = AutoplayStrategy.MEDIA_KEY`
        - `playlist_key = match_key`
        - `confidence = score`
     4. Else (no curated playlist match):
        - Compute `terms = self.nlp.extract_meaningful_terms(query)`.
        - If `terms` is non-empty (unregistered genre/mood, e.g. `"música pop"` → `["pop"]`):
          - Build search query: `"playlist " + " ".join(terms)` (if `"playlist"` is not already the first term).
          - `uri = self._encode_search_uri(search_query)` (e.g., `spotify:search:playlist+pop`).
          - `strategy = AutoplayStrategy.TAB_ENTER`
          - `playlist_key = None`
          - `confidence = 0.5`
        - Else (vague/empty request, e.g. `"coloca uma música"` → `[]`):
          - `uri = intents_dict.get("fallback_playlist")` (`spotify:user:spotify:collection`)
          - `strategy = AutoplayStrategy.MEDIA_KEY`
          - `playlist_key = "fallback_playlist"`
          - `confidence = 0.0`
3. **Fallback Helper (`SpotifyProvider.resolve_fallback()` & `MediaResolver.resolve_fallback()`):**
   - Returns a `ResolvedMediaPlan` targeting `intents_dict.get("fallback_playlist") or DEFAULT_PLAYLISTS_CATALOG["intents"]["fallback_playlist"]` with `AutoplayStrategy.MEDIA_KEY` and `playlist_key="fallback_playlist"`.

### 4.6 Runtime Search-Failure Fallback to Liked Songs — *Refined after Builder Review*

1. **`SpotifyAutomator` Failure Classification & Track-Change Verification (`core/media/spotify_automator.py`):**
   - Track `self.last_failure_reason: str | None` on `SpotifyAutomator`, reset to `None` at the start of every `spotify_click_play()` call, and set explicitly on failure paths:
     - `"window_not_found"` when `find_spotify_window()` returns `None`.
     - `"focus_stolen"` when foreground verification detects another app is active (`fg_win.pid not in spotify_pids`) or `activate_spotify_window()` returns `False`.
     - `"playback_failed"` when search click / Step 5 fallback chain finishes without confirming playback.
   - **Already-playing track detection (*Designer's Call*):** At the start of `spotify_click_play(click_type="search", uri=uri)`, capture `initial_title = (win.title or "").strip()` and `was_playing = self.is_spotify_playing()`. Update `_wait_for_playback(previous_title=None, uri=None)` so that:
     - If Spotify was **not** playing before (`not was_playing`), any playing title (`is_spotify_playing() == True`) counts as success.
     - If Spotify **was already playing** (`was_playing`), playback counts as a successful switch only if `win.title` changed (`current_title != initial_title`) OR the requested search query tokens already appear in `current_title` (handles re-requesting the currently playing artist/track).
   - In Step 5 of `click_type="search"` (direct card click + `click_type="playlist"` fallback chain), after invoking `click_type="playlist"`, verify playback via `self._wait_for_playback(previous_title=initial_title if was_playing else None, uri=uri)`. If playback did not start/switch, set `self.last_failure_reason = "playback_failed"` and return `False`.
2. **`ActionDispatcher.handle_media()` Bounded 1x Fallback (`core/execution/dispatcher.py`):**
   - When the primary resolved plan used `AutoplayStrategy.TAB_ENTER` (entity search or genre playlist search) and `self.handle_plan(plan)` returns `False`:
     - Inspect `spotify_automator.last_failure_reason` (only when `spotify_automator` was initialized and `execute_plan` actually ran).
     - Trigger the single bounded fallback **ONLY** when `last_failure_reason == "playback_failed"`.
     - Do **NOT** fallback (and do not re-steal window focus) when `last_failure_reason in ("focus_stolen", "window_not_found", None)` or when `handle_plan` aborted due to `PromptGuard` block or `dry_run` user rejection.
     - On `"playback_failed"`, log a warning (`"Spotify search playback failed; falling back to fallback_playlist (Liked Songs)."`), build the fallback plan from `resolver_obj.resolve_fallback()` (`click_type="playlist"`), and execute `self.handle_plan(fallback_plan)` **once**.

### 4.7 LLM Prompt Hardening (`core/ai/llm_agent.py`)

Update the section 3 (`MÍDIA`) rules in `LLMAgent`'s system prompt:
- Explicitly instruct the model to **preserve the user's original keywords verbatim** in `"query"` without paraphrasing or replacing Portuguese terms with synonyms (e.g., keep `"música de jogo"`, do NOT rewrite to `"música de videogame"`).
- Clarify `query_type` examples:
  - `"entity"`: artists, bands, albums, specific tracks (e.g., `"ACDC"`, `"Linkin Park"`, `"Bohemian Rhapsody"`).
  - `"mood"`: moods, activities, music genres, or generic requests (e.g., `"música de jogo"`, `"música pop"`, `"para estudar"`, `"música"`).
  - `"mixed"`: artist/genre combined with mood (e.g., `"rock animado"`, `"lofi triste"`).

### 4.8 Observability & Logging

- `SpotifyProvider.resolve()` logs one structured `INFO` line on every `PLAY_QUERY` resolution:
  `SpotifyProvider resolved [source=<local|llm>] [branch=<curated|entity_search|genre_search|fallback>] playlist_key=<key> score=<score:.2f> strategy=<strategy> uri=<uri> catalog=<playlists_path>`
- `try_handle_local_playlist()` logs `INFO` when intercepting locally before the LLM, making it immediately obvious in `jarvis.log` whether a command bypassed the LLM.

---

## 5. What's Left to the Builder

- Exact helper method names/signatures between `ActionDispatcher`, `MediaResolver`, and `SpotifyProvider` (as long as voice and Command Palette share the single local playlist interception path).
- Exact representation of `last_failure_reason` (literal string or small Enum) on `SpotifyAutomator`, as long as `handle_media()` only triggers the 1x fallback on `"playback_failed"`.
- How `SpotifyAutomator.spotify_click_play(click_type="search")` Step 5 handles `is_spotify_playing()` with mocked windows in existing tests in `tests/integration/test_spotify.py` (update or add targeted mocks so existing CV tests stay green while real non-playing searches return `False`).
- Updating `docs/architecture/command-routing.md` to reflect the new Stage 2 (Local Curated Playlist Match) in the Mermaid diagram and routing table.

---

## 6. Verification & Test Plan

The implementation plan should include automated tests (`uv run pytest`) covering:

1. **Stage 1 `CommandResolver` & Stage 2 Local Pre-LLM Routing (`tests/unit/test_command_resolver.py`, `tests/unit/test_worker.py` & dispatcher tests):**
   - `CommandResolver.resolve("tocar música pop")`, `"toca musica pop"`, `"tocar musica feliz"`, `"toca musica calma"`, and `"tocar musica triste"` return `None` (no longer swallowed by `media_play`), while exact `"tocar musica"`, `"continuar"`, `"play"`, `"pausar musica"`, and `"proxima musica"` continue resolving at Stage 1.
   - `"coloca musica de jogo no spotify"` and `"toca playlist pra focar"` resolve locally to `gaming` / `focus` **without calling `llm_agent.process_instruction`**, for both Voice (`_handle_llm`) and Command Palette (`dispatcher.dispatch`).
   - Non-music, volume, question, competitor-platform, and artist/entity-collision phrases do **NOT** trigger Stage 2 local Spotify matching and fall through normally: `"quero jogar valorant"`, `"abrir jogo"`, `"coloca um timer de 5 minutos"`, `"abaixa o som do jogo"`, `"tira o som do jogo"`, `"qual música combina com estudo?"`, `"toca musica de jogo no youtube"`, `"toca ACDC"`, `"toca Coldplay"`, `"toca Bad Bunny"`, `"toca Peso Pluma"`, `"toca Game of Thrones"`, `"toca Playboi Carti"`, `"toca Calma"`, `"coloca musica pop no spotify"`.
   - Existing `CommandResolver` plugins and `SYSTEM_ALIASES` (`"pausar musica"`, `"proxima musica"`) still execute before local playlist matching.
   - Local playlist execution logs to `history_manager` with `risk_level="safe"` and `source="local_media"`.
2. **NLP Engine (`tests/unit/test_nlp.py`):**
   - `"música de videogame"` matches `gaming` even when `playlists.json` only has `"game"` (not `"videogame"`).
   - `"toca Coldplay"`, `"toca Playboi Carti"`, and `"replay"` do **NOT** match `gaming` even when `playlists.json` still contains `"play"`.
   - `extract_meaningful_terms("música pop")` returns `["pop"]`; `extract_meaningful_terms("música eletrônica")` returns `["eletrônica"]`; `extract_meaningful_terms("coloca uma música aí no spotify")` returns `[]`.
3. **SpotifyProvider Tiered Resolution (`tests/integration/test_spotify.py`):**
   - `ENTITY` (`"ACDC"`) → `spotify:search:acdc` (`TAB_ENTER`).
   - `MOOD` matching curated playlist (directly or via `raw_text` fallback when LLM paraphrased `query`) → curated `spotify:playlist:...` (`MEDIA_KEY`).
   - `MOOD`/`MIXED` unmatched with meaningful terms (`"música pop"`, `"rock clássico"`) → `spotify:search:playlist+pop` / `spotify:search:playlist+rock+cl%C3%A1ssico` (`TAB_ENTER`).
   - `MOOD` vague/empty (`"coloca uma música"`, `""`) → `fallback_playlist` (`spotify:user:spotify:collection`, `MEDIA_KEY`).
   - Structured `INFO` log emitted with `catalog`, `playlist_key`, `uri`, `score`.
4. **Runtime Fallback on Failed Search (`tests/integration/test_spotify.py`):**
   - When `handle_media()` executes a `TAB_ENTER` search plan and `spotify_automator` fails with `last_failure_reason == "playback_failed"` (including when Spotify was already playing a different track and the title never changed), `handle_media()` retries **once** with `fallback_playlist` (`spotify:user:spotify:collection`).
   - When `last_failure_reason` is `"focus_stolen"` or `"window_not_found"`, or when `dry_run` confirmation is rejected, fallback does **not** run.
   - When the fallback itself fails, no further retries occur (bounded at 1 retry).
