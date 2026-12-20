from unittest.mock import patch

import pytest

from core.ai.llm_agent import LLMAgent
from core.infra.config import config


@pytest.fixture(autouse=True)
def mock_default_llm_config():
    """Forces the LLM active provider to be 'gemini' for unit testing."""
    llm_section = config.setdefault("llm", {})
    original_provider = llm_section.get("active_provider")
    providers = llm_section.setdefault("providers", {})
    gemini_config = providers.setdefault("gemini", {})
    original_model = gemini_config.get("model")

    # Force gemini
    llm_section["active_provider"] = "gemini"
    gemini_config["model"] = "gemini-2.0-flash"

    yield

    # Restore
    if original_provider is not None:
        llm_section["active_provider"] = original_provider
    else:
        llm_section.pop("active_provider", None)

    if original_model is not None:
        gemini_config["model"] = original_model
    else:
        gemini_config.pop("model", None)


@patch("core.llm.litellm_provider.KeyringManager.get_secret")
@patch("os.getenv")
@patch("litellm.completion")
def test_llm_agent_initialization_with_keyring(
    mock_litellm, mock_getenv, mock_get_secret
):
    # Setup mock
    mock_get_secret.return_value = "mocked_keyring_key_123"
    mock_getenv.return_value = None

    # Initialize
    LLMAgent()

    # Verify
    # LiteLLMProvider calls get_secret with GEMINI_API_KEY by default in config
    mock_get_secret.assert_called_with("python-jarvis", "GEMINI_API_KEY")


@patch("core.llm.litellm_provider.KeyringManager.get_secret")
@patch("core.llm.litellm_provider.KeyringManager.set_secret")
@patch("core.llm.litellm_provider.dotenv_values")
@patch("litellm.completion")
def test_llm_agent_initialization_fallback_and_migration(
    mock_litellm, mock_dotenv, mock_set_secret, mock_get_secret
):
    # Keyring empty, but .env has the key
    mock_get_secret.return_value = None
    mock_dotenv.return_value = {"GEMINI_API_KEY": "env_key_456"}

    # Initialize
    LLMAgent()

    # Verify migration occurred in LiteLLMProvider
    mock_set_secret.assert_called_once_with(
        "python-jarvis", "GEMINI_API_KEY", "env_key_456"
    )


@patch("core.llm.litellm_provider.KeyringManager.get_secret")
@patch("os.getenv")
def test_llm_agent_reinit_provider(mock_getenv, mock_get_secret):
    mock_get_secret.return_value = "dummy-key"
    mock_getenv.return_value = None

    agent = LLMAgent()
    assert agent.provider.provider == "gemini"

    # Now change configuration in config
    from core.infra.config import config

    original_provider = config["llm"].get("active_provider", "gemini")

    try:
        config["llm"]["active_provider"] = "deepseek"
        config["llm"]["providers"]["deepseek"] = {"model": "deepseek-chat"}

        # Reinit
        agent.reinit_provider()

        # Check that provider was updated
        assert agent.provider.provider == "deepseek"
        assert agent.provider.model == "deepseek-chat"
    finally:
        # Revert to gemini to avoid contaminating other tests
        config["llm"]["active_provider"] = original_provider
        agent.reinit_provider()


@patch("core.llm.litellm_provider.KeyringManager.get_secret")
@patch("os.getenv")
def test_llm_agent_fallback_default_model(mock_getenv, mock_get_secret):
    mock_get_secret.return_value = "dummy-key"
    mock_getenv.return_value = None

    from core.infra.config import config

    original_llm = config.get("llm", {}).copy()

    try:
        config["llm"] = {}
        agent = LLMAgent()
        assert agent.provider.provider == "openrouter"
        assert agent.provider.model == "openrouter/openai/gpt-6-luna"
    finally:
        config["llm"] = original_llm


def test_llm_agent_operational_context():
    agent = LLMAgent()
    ctx = agent._get_operational_context()
    assert "datetime" in ctx
    assert "active_window" in ctx
    assert "recent_interactions" in ctx
    assert len(ctx["datetime"]) > 0


@patch.object(LLMAgent, "_execute_with_fallback")
def test_llm_agent_plan_action_steps(mock_execute):
    from unittest.mock import MagicMock

    mock_resp = MagicMock()
    mock_resp.content = """
    {
        "steps": [
            {
                "type": "command",
                "command": "dir",
                "step_risk": "safe",
                "description": "Listar arquivos"
            }
        ]
    }
    """
    mock_execute.return_value = mock_resp

    agent = LLMAgent()
    steps = agent.plan_action_steps(
        text="listar arquivos",
        intent="list_files",
        explanation="Listando arquivos do diretório",
        global_risk="safe",
    )

    assert len(steps) == 1
    assert steps[0]["command"] == "dir"
    assert steps[0]["type"] == "command"


@patch.object(LLMAgent, "_execute_with_fallback")
def test_llm_agent_two_stage_action_fallback(mock_execute):
    from unittest.mock import MagicMock

    # First call: classifier returns action without steps
    # Second call: specialist planner returns the steps
    resp_classifier = MagicMock()
    resp_classifier.content = """
    {
        "type": "action",
        "intent": "open_project",
        "explanation": "Abrindo projeto no VS Code",
        "global_risk": "safe"
    }
    """
    resp_classifier.usage = {"total_tokens": 50}

    resp_planner = MagicMock()
    resp_planner.content = """
    {
        "steps": [
            {
                "type": "open_app",
                "target": "code .",
                "step_risk": "safe",
                "description": "Abrir VS Code"
            }
        ]
    }
    """

    mock_execute.side_effect = [resp_classifier, resp_planner]

    agent = LLMAgent()
    result = agent.process_instruction("abrir meu projeto")

    assert result["type"] == "action"
    assert result["intent"] == "open_project"
    assert "steps" in result
    assert len(result["steps"]) == 1
    assert result["steps"][0]["target"] == "code ."


def test_llm_agent_operational_context_with_window():
    from core.execution.window_manager import WindowInfo, WindowManager

    mock_win = WindowInfo(
        hwnd=1001,
        pid=2002,
        executable="Code.exe",
        title="Visual Studio Code",
    )
    with patch.object(WindowManager, "get_active_window", return_value=mock_win):
        agent = LLMAgent()
        ctx = agent._get_operational_context()
        assert ctx["active_window"] == '"Visual Studio Code" (Processo: Code.exe)'


@patch.object(LLMAgent, "_execute_with_fallback")
def test_llm_agent_two_stage_action_fallback_empty_steps(mock_execute):
    from unittest.mock import MagicMock

    resp_classifier = MagicMock()
    resp_classifier.content = (
        '{"type": "action", "intent": "unknown", "explanation": "test"}'
    )
    resp_classifier.usage = {"total_tokens": 30}

    resp_planner = MagicMock()
    resp_planner.content = '{"steps": []}'
    resp_planner.usage = {"total_tokens": 20}

    mock_execute.side_effect = [resp_classifier, resp_planner]

    agent = LLMAgent()
    result = agent.process_instruction("fazer algo impossivel")

    assert result["type"] == "action"
    assert result["steps"] == []


@patch.object(LLMAgent, "_execute_with_fallback")
def test_generate_text_uses_fallback(mock_execute):
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.content = "  Resposta gerada com sucesso  "
    mock_execute.return_value = resp

    agent = LLMAgent()
    res = agent.generate_text("Explique o que é Python")

    mock_execute.assert_called_once_with(prompt="Explique o que é Python")
    assert res == "Resposta gerada com sucesso"


def test_normalize_media_vs_youtube_routing_redirects_spotify_requests():
    misrouted = {
        "type": "tool_call",
        "tool_name": "youtube",
        "parameters": {"query": "Linkin Park", "action": "play"},
        "explanation": "Reproduzindo Linkin Park no YouTube.",
        "risk_level": "safe",
    }

    corrected, was_corrected = LLMAgent._normalize_media_vs_youtube_routing(
        "coloca linkin park no spotify", misrouted
    )
    assert was_corrected is True
    assert corrected["type"] == "media"
    assert corrected["action"] == "PLAY_QUERY"
    assert corrected["query"] == "Linkin Park"

    # Explicit YouTube requests must remain untouched
    unchanged, was_corrected_yt = LLMAgent._normalize_media_vs_youtube_routing(
        "coloca linkin park no youtube", misrouted
    )
    assert was_corrected_yt is False
    assert unchanged["type"] == "tool_call"
    assert unchanged["tool_name"] == "youtube"


def test_is_cacheable_tool_call_filters_contextual_and_non_cacheable_queries():
    weather_decision = {
        "type": "tool_call",
        "tool_name": "weather",
        "parameters": {},
    }
    git_decision = {
        "type": "tool_call",
        "tool_name": "git",
        "parameters": {"action": "status"},
    }

    assert (
        LLMAgent._is_cacheable_tool_call("vai chover hoje?", weather_decision) is True
    )
    assert (
        LLMAgent._is_cacheable_tool_call(
            "qual a cotação do dólar?", {"type": "tool_call", "tool_name": "finance"}
        )
        is True
    )
    # Context-dependent follow-ups must NOT be cached
    assert LLMAgent._is_cacheable_tool_call("e amanhã?", weather_decision) is False
    assert LLMAgent._is_cacheable_tool_call("e lá no Rio?", weather_decision) is False
    assert LLMAgent._is_cacheable_tool_call("como está lá?", weather_decision) is False
    assert LLMAgent._is_cacheable_tool_call("clima", weather_decision) is False
    # Mutating or workspace-sensitive tools must NOT be cached
    assert LLMAgent._is_cacheable_tool_call("ver status do git", git_decision) is False


@patch.object(LLMAgent, "_stream_with_fallback")
def test_synthesize_tool_response_streams_sentences_for_weather(mock_stream):
    mock_stream.return_value = iter(
        [
            "Sim, deve chover ",
            "hoje em Itamonte. ",
            "Há 59% de chance ",
            "de garoa leve de 0.4 milímetros.",
        ]
    )

    emitted: list[str] = []
    agent = LLMAgent()
    result = agent.synthesize_tool_response(
        original_query="vai chover hoje?",
        tool_name="weather",
        tool_result={"success": True, "city": "Itamonte"},
        on_sentence=emitted.append,
    )

    assert emitted == [
        "Sim, deve chover hoje em Itamonte.",
        "Há 59% de chance de garoa leve de 0.4 milímetros.",
    ]
    assert result["type"] == "chat"
    assert result["_streamed"] is True
    assert "Itamonte" in result["message"]


@patch.object(LLMAgent, "_execute_with_fallback")
@patch.object(
    LLMAgent, "_stream_with_fallback", side_effect=RuntimeError("stream fail")
)
def test_synthesize_tool_response_falls_back_to_json_on_stream_error(
    mock_stream, mock_execute
):
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.content = '{"type": "chat", "message": "Sem chuva prevista hoje."}'
    resp.usage = {"total_tokens": 25}
    mock_execute.return_value = resp

    emitted: list[str] = []
    agent = LLMAgent()
    result = agent.synthesize_tool_response(
        original_query="vai chover hoje?",
        tool_name="weather",
        tool_result={"success": True, "city": "Itamonte"},
        on_sentence=emitted.append,
    )

    assert emitted == []
    assert result["type"] == "chat"
    assert result["message"] == "Sem chuva prevista hoje."
    assert result.get("_streamed") is not True
    mock_execute.assert_called_once()


@patch.object(LLMAgent, "_execute_with_fallback")
@patch.object(LLMAgent, "_stream_with_fallback")
def test_synthesize_tool_response_keeps_git_on_structured_json(
    mock_stream, mock_execute
):
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.content = '{"type": "chat", "message": "Sem alterações pendentes."}'
    resp.usage = {"total_tokens": 20}
    mock_execute.return_value = resp

    emitted: list[str] = []
    agent = LLMAgent()
    result = agent.synthesize_tool_response(
        original_query="como está o git?",
        tool_name="git",
        tool_result={"success": True, "output": ""},
        on_sentence=emitted.append,
    )

    mock_stream.assert_not_called()
    mock_execute.assert_called_once()
    assert result["message"] == "Sem alterações pendentes."


def test_reinit_provider_does_not_block_while_llm_request_in_flight(monkeypatch):
    import threading
    import time
    from unittest.mock import MagicMock

    agent = LLMAgent()
    started, release = threading.Event(), threading.Event()

    def slow_gen(prompt):
        started.set()
        release.wait(2.0)
        return MagicMock(content='{"type":"chat","message":"ok"}', usage={})

    monkeypatch.setattr(agent.provider, "generate_content", slow_gen)
    t = threading.Thread(target=lambda: agent.generate_text("hi"), daemon=True)
    t.start()
    assert started.wait(1.0)
    t0 = time.monotonic()
    with patch("core.ai.llm_agent.LiteLLMProvider"):
        agent.reinit_provider()
    assert time.monotonic() - t0 < 0.3
    release.set()
    t.join(2.0)


def test_auth_error_preserved_as_cause_without_double_wrapping(monkeypatch):
    from unittest.mock import MagicMock

    from core.llm.models import LLMAuthenticationError
    from core.shared.errors import TechnicalError

    monkeypatch.setattr(
        "core.llm.litellm_provider.KeyringManager.get_secret", lambda *a: None
    )
    monkeypatch.setattr("core.llm.litellm_provider.dotenv_values", lambda *_a, **_k: {})
    agent = LLMAgent()
    monkeypatch.setattr(
        agent.provider,
        "generate_content",
        MagicMock(side_effect=LLMAuthenticationError("bad key")),
    )
    with pytest.raises(TechnicalError) as exc_info:
        agent.process_instruction("abra o bloco de notas")
    assert isinstance(exc_info.value.__cause__, LLMAuthenticationError)


def test_plan_action_steps_skipped_for_system_intents(monkeypatch):
    from unittest.mock import MagicMock

    agent = LLMAgent()
    resp = MagicMock(
        content='{"type":"action","intent":"sleep","explanation":"Vou dormir","global_risk":"safe","steps":[]}',
        usage={"total_tokens": 10},
    )
    monkeypatch.setattr(agent, "_execute_with_fallback", lambda prompt: resp)
    plan_mock = MagicMock(return_value=[{"type": "command", "command": "echo x"}])
    monkeypatch.setattr(agent, "plan_action_steps", plan_mock)
    monkeypatch.setattr("core.ai.llm_agent.llm_cache.get", lambda _q: None)
    monkeypatch.setattr("core.ai.llm_agent.llm_cache.set", lambda _q, _r: None)

    result = agent.process_instruction("vá descansar")
    assert result["intent"] == "sleep"
    plan_mock.assert_not_called()


def test_media_prompt_instructs_preserving_user_keywords_verbatim(monkeypatch):
    from unittest.mock import MagicMock

    captured_prompts: list[str] = []

    def fake_execute(prompt):
        captured_prompts.append(prompt)
        return MagicMock(
            content='{"type":"media","action":"PLAY_QUERY","query":"música pop","query_type":"mood","description":"Tocando pop"}',
            usage={"total_tokens": 15},
        )

    agent = LLMAgent()
    monkeypatch.setattr(agent, "_execute_with_fallback", fake_execute)
    monkeypatch.setattr("core.ai.llm_agent.llm_cache.get", lambda _q: None)
    monkeypatch.setattr("core.ai.llm_agent.llm_cache.set", lambda _q, _r: None)

    agent.process_instruction("coloca música pop no spotify")
    assert len(captured_prompts) == 1
    prompt_text = captured_prompts[0]
    assert "preserve" in prompt_text.lower() or "mantenha" in prompt_text.lower()
    assert "música de jogo" in prompt_text
    assert "música pop" in prompt_text
