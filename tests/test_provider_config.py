"""OpenAI-compatible provider configuration: base URLs, keys, dimensions, retries.

Everything here is mocked; no test reaches the network.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

from support_agent.core.config import Settings
from support_agent.providers.base import ChatMessage, ProviderUnavailable
from support_agent.providers.openai import OpenAIEmbeddingProvider, OpenAILLMProvider

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENAI_URL = "https://api.openai.com/v1/"


def _completion(text: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text, tool_calls=[]),
                finish_reason="stop",
            )
        ],
        model="gemini-4-hydrogen",
        usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2),
    )


def _embedding_response(dim: int) -> SimpleNamespace:
    return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[0.1] * dim)])


def _llm_client(create: AsyncMock) -> Any:
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def _embedding_client(create: AsyncMock) -> Any:
    return SimpleNamespace(embeddings=SimpleNamespace(create=create))


def _status_error(status: int) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://example.test/v1/x")
    response = httpx.Response(status, request=request)
    if status == 429:
        return openai.RateLimitError("rate limited", response=response, body=None)
    if status == 400:
        return openai.BadRequestError("bad request", response=response, body=None)
    return openai.InternalServerError("server error", response=response, body=None)


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_openai_llm_uses_explicit_base_url_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    settings = _settings(
        llm_provider="openai",
        embedding_provider="fake",
        openai_api_key="legacy-openai-key",
        llm_api_key="gemini-key",
        llm_base_url=GEMINI_URL,
    )
    client = OpenAILLMProvider(settings)._client
    assert client.api_key == "gemini-key"
    assert str(client.base_url) == GEMINI_URL


def test_openai_llm_falls_back_to_legacy_openai_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    settings = _settings(
        llm_provider="openai",
        embedding_provider="fake",
        openai_api_key="legacy-openai-key",
    )
    client = OpenAILLMProvider(settings)._client
    assert client.api_key == "legacy-openai-key"
    assert str(client.base_url) == OPENAI_URL


def test_embeddings_use_their_own_base_url_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMBEDDING_BASE_URL", raising=False)
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    settings = _settings(
        llm_provider="fake",
        embedding_provider="openai",
        openai_api_key="legacy-openai-key",
        embedding_api_key="gemini-key",
        embedding_base_url=GEMINI_URL,
    )
    client = OpenAIEmbeddingProvider(settings)._client
    assert client.api_key == "gemini-key"
    assert str(client.base_url) == GEMINI_URL


@pytest.mark.asyncio
async def test_dimensions_are_omitted_when_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EMBEDDING_DIMENSIONS", raising=False)
    monkeypatch.delenv("EMBEDDING_DIM", raising=False)
    settings = _settings(embedding_provider="openai", openai_api_key="test-openai-key")
    provider = OpenAIEmbeddingProvider(settings)
    create = AsyncMock(return_value=_embedding_response(1536))
    provider._client = _embedding_client(create)

    await provider.embed(["hello"])

    _, kwargs = create.await_args
    assert "dimensions" not in kwargs


@pytest.mark.asyncio
async def test_dimensions_are_sent_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMBEDDING_DIM", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSIONS", raising=False)
    settings = _settings(
        embedding_provider="openai",
        openai_api_key="test-openai-key",
        embedding_dimensions=1536,
    )
    provider = OpenAIEmbeddingProvider(settings)
    create = AsyncMock(return_value=_embedding_response(1536))
    provider._client = _embedding_client(create)

    await provider.embed(["hello"])

    _, kwargs = create.await_args
    assert kwargs["dimensions"] == 1536


@pytest.mark.asyncio
async def test_vector_length_mismatch_is_rejected_before_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("EMBEDDING_DIM", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSIONS", raising=False)
    settings = _settings(
        embedding_provider="openai",
        openai_api_key="test-openai-key",
        embedding_dimensions=1536,
    )
    provider = OpenAIEmbeddingProvider(settings)
    provider._client = _embedding_client(AsyncMock(return_value=_embedding_response(3)))

    with pytest.raises(RuntimeError, match="EMBEDDING_DIMENSIONS"):
        await provider.embed(["hello"])


@pytest.mark.asyncio
async def test_rate_limit_is_retried_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delays: list[float] = []

    async def no_sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("support_agent.providers.openai._sleep", no_sleep)
    settings = _settings(llm_provider="openai", embedding_provider="fake", llm_api_key="k")
    provider = OpenAILLMProvider(settings)
    create = AsyncMock(side_effect=[_status_error(429), _completion()])
    provider._client = _llm_client(create)

    result = await provider.complete([ChatMessage(role="user", content="hi")])

    assert create.await_count == 2
    assert delays == [0.5]
    assert result.text == "ok"


@pytest.mark.asyncio
async def test_server_errors_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr("support_agent.providers.openai._sleep", no_sleep)
    settings = _settings(llm_provider="openai", embedding_provider="fake", llm_api_key="k")
    provider = OpenAILLMProvider(settings)
    create = AsyncMock(side_effect=[_status_error(503), _completion()])
    provider._client = _llm_client(create)

    await provider.complete([ChatMessage(role="user", content="hi")])

    assert create.await_count == 2


@pytest.mark.asyncio
async def test_client_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_sleep(seconds: float) -> None:
        raise AssertionError("must not sleep on a non-retryable status")

    monkeypatch.setattr("support_agent.providers.openai._sleep", no_sleep)
    settings = _settings(llm_provider="openai", embedding_provider="fake", llm_api_key="k")
    provider = OpenAILLMProvider(settings)
    create = AsyncMock(side_effect=_status_error(400))
    provider._client = _llm_client(create)

    with pytest.raises(ProviderUnavailable):
        await provider.complete([ChatMessage(role="user", content="hi")])
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_exhausted_retries_raise_a_safe_error(monkeypatch: pytest.MonkeyPatch) -> None:
    delays: list[float] = []

    async def no_sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("support_agent.providers.openai._sleep", no_sleep)
    settings = _settings(
        llm_provider="openai", embedding_provider="fake", llm_api_key="test-secret-key"
    )
    provider = OpenAILLMProvider(settings)
    create = AsyncMock(side_effect=_status_error(429))
    provider._client = _llm_client(create)

    with pytest.raises(ProviderUnavailable) as excinfo:
        await provider.complete([ChatMessage(role="user", content="hi")])

    assert create.await_count == 3
    assert delays == [0.5, 1.0]
    assert "test-secret-key" not in str(excinfo.value)
