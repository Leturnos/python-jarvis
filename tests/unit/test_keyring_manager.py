from unittest.mock import MagicMock, patch

from core.infra.keyring_manager import KeyringManager


def test_keyring_set_and_get():
    # Arrange
    service = "python-jarvis-test"
    username = "gemini_api"
    secret = "test-secret-123"
    storage: dict[tuple[str, str], str] = {}

    with (
        patch(
            "keyring.set_password",
            side_effect=lambda s, u, p: storage.update({(s, u): p}),
        ),
        patch("keyring.get_password", side_effect=lambda s, u: storage.get((s, u))),
        patch(
            "keyring.delete_password",
            side_effect=lambda s, u: storage.pop((s, u), None),
        ),
    ):
        # Act
        KeyringManager.set_secret(service, username, secret)
        retrieved = KeyringManager.get_secret(service, username)

        # Assert
        assert retrieved == secret

        # Cleanup
        KeyringManager.delete_secret(service, username)
        assert KeyringManager.get_secret(service, username) is None


def test_new_providers_capabilities():
    assert KeyringManager.check_capability("deepseek", "json_mode")
    assert KeyringManager.check_capability("deepseek", "system_instructions")
    assert KeyringManager.check_capability("openrouter", "json_mode")
    assert KeyringManager.check_capability("openrouter", "system_instructions")
    assert not KeyringManager.check_capability("deepseek", "tool_use")


def test_validate_provider_key_does_not_overwrite_existing_keyring_with_stale_env(
    tmp_path, monkeypatch
):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=old_stale_key\n", encoding="utf-8")
    monkeypatch.setattr("core.infra.keyring_manager.get_app_root", lambda: tmp_path)
    monkeypatch.setattr(
        KeyringManager, "get_secret", staticmethod(lambda s, u: "new_keyring_key")
    )
    set_mock = MagicMock(return_value=True)
    monkeypatch.setattr(KeyringManager, "set_secret", set_mock)
    assert KeyringManager.validate_provider_key("openai") is True
    set_mock.assert_not_called()


def test_set_secret_returns_false_on_keyring_error(monkeypatch):
    monkeypatch.setattr(
        "keyring.set_password", MagicMock(side_effect=RuntimeError("locked"))
    )
    assert (
        KeyringManager.set_secret("python-jarvis", "OPENAI_API_KEY", "sk-123") is False
    )


def test_set_secret_returns_true_on_success(monkeypatch):
    monkeypatch.setattr("keyring.set_password", MagicMock())
    assert (
        KeyringManager.set_secret("python-jarvis", "OPENAI_API_KEY", "sk-123") is True
    )
