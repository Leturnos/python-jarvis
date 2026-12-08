import time

import pytest

from core.cache.sqlite_cache import SQLiteLLMCache


@pytest.fixture
def temp_cache(tmp_path):
    db_path = tmp_path / "test_cache.db"
    cache = SQLiteLLMCache(db_path=str(db_path), ttl_seconds=2)
    yield cache
    cache.clear()


def test_cache_set_and_get(temp_cache):
    instruction = "Abra o VSCode"
    response = {
        "type": "action",
        "action": "system",
        "commands": ["code ."],
        "risk_level": "safe",
    }

    # Should be empty initially
    assert temp_cache.get(instruction) is None
    assert temp_cache.get_stats()["misses"] == 1

    # Save to cache
    temp_cache.set(instruction, response)

    # Should hit cache now
    cached = temp_cache.get(instruction)
    assert cached == response
    assert temp_cache.get_stats()["hits"] == 1


def test_cache_normalization(temp_cache):
    response = {"type": "action", "action": "plugin"}

    # Save using one variation
    temp_cache.set("Jarvis, abra o Chrome!", response)

    # Retrieve using a different but semantically identical (normalized) variation
    cached = temp_cache.get("jarvis abra o chrome")
    assert cached == response


def test_cache_ignores_chat(temp_cache):
    instruction = "Bom dia Jarvis"
    response = {"type": "chat", "message": "Bom dia, senhor!"}

    # Set should ignore this because type != action
    temp_cache.set(instruction, response)

    assert temp_cache.get(instruction) is None


def test_cache_ttl_expiration(temp_cache):
    instruction = "Teste TTL"
    response = {"type": "action", "action": "plugin"}

    temp_cache.set(instruction, response)

    # Should exist
    assert temp_cache.get(instruction) == response

    # Wait for TTL to expire (ttl is 2 seconds in this fixture)
    time.sleep(2.1)

    # Should be None now
    assert temp_cache.get(instruction) is None


def test_sqlite_cache_stores_media_and_tool_call_and_distinguishes_math_ops(tmp_path):
    cache = SQLiteLLMCache(db_path=tmp_path / "c.db")
    cache.set("tocar rock", {"type": "media", "action": "play_query", "query": "rock"})
    cache.set(
        "quanto é 2 + 2",
        {
            "type": "tool_call",
            "tool_name": "calculator",
            "parameters": {"expression": "2+2"},
        },
    )
    cache.set(
        "quanto é 2 * 2",
        {
            "type": "tool_call",
            "tool_name": "calculator",
            "parameters": {"expression": "2*2"},
        },
    )
    cached_media = cache.get("tocar rock")
    cached_add = cache.get("quanto é 2 + 2")
    cached_mul = cache.get("quanto é 2 * 2")
    assert cached_media is not None and cached_media["type"] == "media"
    assert cached_add is not None and cached_add["parameters"]["expression"] == "2+2"
    assert cached_mul is not None and cached_mul["parameters"]["expression"] == "2*2"
