from collections.abc import Iterator
from typing import Any

import litellm
from dotenv import dotenv_values

from core.infra.config import config
from core.infra.keyring_manager import KeyringManager
from core.infra.logger_config import logger
from core.infra.network import check_internet_connection_async
from core.llm.base import BaseLLMProvider
from core.llm.models import (
    LLMAuthenticationError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
)
from core.shared.paths import get_app_root


class LiteLLMProvider(BaseLLMProvider):
    """LLM provider implementation using LiteLLM."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model
        self.api_key: str | None = None
        if provider == "openrouter" and not model.startswith("openrouter/"):
            self.full_model_name = f"openrouter/{model}"
        else:
            self.full_model_name = f"{provider}/{model}" if "/" not in model else model
        self._setup_auth()

    def _setup_auth(self) -> None:
        """Sets up authentication for LiteLLM without polluting global process env."""
        key_name = f"{self.provider.upper()}_API_KEY"
        api_key = KeyringManager.get_secret("python-jarvis", key_name)

        if not api_key:
            env_path = get_app_root() / ".env"
            env_vals = dotenv_values(env_path)
            api_key = env_vals.get(key_name)
            if api_key:
                logger.info(f"{key_name} found in local .env. Saving to Keyring.")
                KeyringManager.set_secret("python-jarvis", key_name, api_key)

        if not api_key:
            logger.warning(f"API key for {self.provider} ({key_name}) is missing.")

        self.api_key = api_key if api_key else None

    def generate_content(
        self, prompt: str, system_instruction: str | None = None
    ) -> LLMResponse:
        """Generates content using LiteLLM."""
        if not self.api_key:
            raise LLMAuthenticationError(
                f"Chave de API para '{self.provider}' não está configurada no python-jarvis."
            )

        if not check_internet_connection_async(timeout=0.5):
            logger.warning("Internet offline detected before LLM request.")
            raise LLMProviderError(
                "Desculpe, estou sem acesso à internet no momento. Verifique sua conexão com a internet."
            )

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        try:
            timeout_val = float(config.get("llm", {}).get("timeout_seconds", 5.0))
            retries_val = int(config.get("llm", {}).get("num_retries", 0))
            kwargs: dict[str, Any] = {
                "timeout": timeout_val,
                "num_retries": retries_val,
                "api_key": self.api_key,
            }

            response = litellm.completion(
                model=self.full_model_name,
                messages=messages,
                **kwargs,
            )

            choices = getattr(response, "choices", None) or []
            if not choices:
                raise LLMProviderError(
                    f"Empty choices returned from LLM provider {self.provider}."
                )
            first_message = getattr(choices[0], "message", None)
            raw_content = (
                getattr(first_message, "content", None)
                if first_message is not None
                else None
            )
            content = str(raw_content or "")
            usage_obj = getattr(response, "usage", None)
            usage = {
                "prompt_tokens": int(
                    (getattr(usage_obj, "prompt_tokens", 0) if usage_obj else 0) or 0
                ),
                "completion_tokens": int(
                    (getattr(usage_obj, "completion_tokens", 0) if usage_obj else 0)
                    or 0
                ),
                "total_tokens": int(
                    (getattr(usage_obj, "total_tokens", 0) if usage_obj else 0) or 0
                ),
            }

            return LLMResponse(
                content=content,
                raw_response=response,
                model=self.model,
                provider=self.provider,
                usage=usage,
            )

        except litellm.exceptions.AuthenticationError as e:
            raise LLMAuthenticationError(
                f"Authentication failed for {self.provider}: {e}"
            ) from e
        except litellm.exceptions.RateLimitError as e:
            raise LLMRateLimitError(
                f"Rate limit exceeded for {self.provider}: {e}"
            ) from e
        except (litellm.exceptions.Timeout, litellm.exceptions.APIConnectionError) as e:
            logger.error(f"LiteLLM timeout or connection error: {e}")
            raise LLMProviderError(
                "Desculpe, não consegui conectar ao provedor de IA no momento. Verifique sua conexão com a internet."
            ) from e
        except LLMProviderError:
            raise
        except Exception as e:
            logger.error(f"LiteLLM error: {e}")
            raise LLMProviderError(
                f"Error from LLM provider {self.provider}: {e}"
            ) from e

    @staticmethod
    def _extract_chunk_delta(chunk: Any) -> str:
        """Extracts incremental text delta from a LiteLLM streaming chunk."""
        choices = (
            chunk.get("choices")
            if isinstance(chunk, dict)
            else getattr(chunk, "choices", None)
        )
        if not choices:
            return ""
        first = choices[0]
        delta = (
            first.get("delta")
            if isinstance(first, dict)
            else getattr(first, "delta", None)
        )
        if not delta:
            return ""
        content = (
            delta.get("content")
            if isinstance(delta, dict)
            else getattr(delta, "content", None)
        )
        return str(content) if content else ""

    def stream_content(
        self, prompt: str, system_instruction: str | None = None
    ) -> Iterator[str]:
        """Streams content deltas using LiteLLM with stream=True."""
        if not self.api_key:
            raise LLMAuthenticationError(
                f"Chave de API para '{self.provider}' não está configurada no python-jarvis."
            )

        if not check_internet_connection_async(timeout=0.5):
            logger.warning("Internet offline detected before LLM streaming request.")
            raise LLMProviderError(
                "Desculpe, estou sem acesso à internet no momento. Verifique sua conexão com a internet."
            )

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        try:
            timeout_val = float(config.get("llm", {}).get("timeout_seconds", 5.0))
            retries_val = int(config.get("llm", {}).get("num_retries", 0))
            kwargs: dict[str, Any] = {
                "timeout": timeout_val,
                "num_retries": retries_val,
                "api_key": self.api_key,
                "stream": True,
            }

            stream = litellm.completion(
                model=self.full_model_name,
                messages=messages,
                **kwargs,
            )

            for chunk in stream:
                text_delta = self._extract_chunk_delta(chunk)
                if text_delta:
                    yield text_delta

        except litellm.exceptions.AuthenticationError as e:
            raise LLMAuthenticationError(
                f"Authentication failed for {self.provider}: {e}"
            ) from e
        except litellm.exceptions.RateLimitError as e:
            raise LLMRateLimitError(
                f"Rate limit exceeded for {self.provider}: {e}"
            ) from e
        except (litellm.exceptions.Timeout, litellm.exceptions.APIConnectionError) as e:
            logger.error(f"LiteLLM streaming timeout or connection error: {e}")
            raise LLMProviderError(
                "Desculpe, não consegui conectar ao provedor de IA no momento. Verifique sua conexão com a internet."
            ) from e
        except LLMProviderError:
            raise
        except Exception as e:
            logger.error(f"LiteLLM streaming error: {e}")
            raise LLMProviderError(
                f"Error from LLM provider {self.provider}: {e}"
            ) from e

    def get_capabilities(self) -> dict:
        """Returns provider capabilities."""
        return {
            "supports_system_instructions": True,
            "supports_streaming": True,
            "provider": self.provider,
            "model": self.model,
        }

    def test_connection(self) -> bool:
        """Verifies if the API key and provider connection are valid using a 1-token request."""
        if not self.api_key:
            logger.warning(
                f"Active connection test skipped: no API key configured for {self.provider}."
            )
            return False

        messages = [{"role": "user", "content": "ping"}]
        try:
            timeout_val = float(config.get("llm", {}).get("timeout_seconds", 5.0))
            retries_val = int(config.get("llm", {}).get("num_retries", 0))
            kwargs: dict[str, Any] = {
                "timeout": timeout_val,
                "num_retries": retries_val,
                "api_key": self.api_key,
            }

            litellm.completion(
                model=self.full_model_name,
                messages=messages,
                max_tokens=1,
                **kwargs,
            )
            return True
        except LLMProviderError:
            raise
        except Exception as e:
            logger.error(f"Active connection test failed for {self.provider}: {e}")
            return False
