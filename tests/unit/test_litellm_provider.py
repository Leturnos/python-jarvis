from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core.llm.litellm_provider import LiteLLMProvider
from core.llm.models import LLMProviderError


def test_generate_content_handles_empty_choices_and_null_usage(monkeypatch):
    monkeypatch.setattr(
        "core.llm.litellm_provider.KeyringManager.get_secret",
        lambda *_a: "test-key",
    )
    monkeypatch.setattr(
        "core.llm.litellm_provider.check_internet_connection_async",
        lambda timeout=0.5: True,
    )
    provider = LiteLLMProvider(provider="openai", model="gpt-4o-mini")

    with patch(
        "core.llm.litellm_provider.litellm.completion",
        return_value=SimpleNamespace(choices=[], usage=None),
    ):
        with pytest.raises(LLMProviderError):
            provider.generate_content("olá")

    null_usage_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=None))],
        usage=SimpleNamespace(
            prompt_tokens=None, completion_tokens=None, total_tokens=None
        ),
    )
    with patch(
        "core.llm.litellm_provider.litellm.completion",
        return_value=null_usage_resp,
    ):
        res = provider.generate_content("olá")
    assert res.content == ""
    assert res.usage == {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
    }
