"""OpenAI chat + embeddings. Both protocol implementations live here.

The same clients also serve any OpenAI-compatible endpoint (for example Google
Gemini's ``/v1beta/openai/`` API) by setting the optional ``LLM_BASE_URL`` /
``LLM_API_KEY`` and ``EMBEDDING_BASE_URL`` / ``EMBEDDING_API_KEY`` settings.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Any

from openai import APIConnectionError, APIStatusError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam
from pydantic import SecretStr

from support_agent.core.config import Settings
from support_agent.providers.base import (
    ChatMessage,
    EmbeddingProvider,
    LLMProvider,
    LLMResult,
    ProviderUnavailable,
    ToolCall,
    ToolSpec,
)

logger = logging.getLogger(__name__)

_EMBED_BATCH = 96
# Small, bounded retry budget: transient 429/5xx from free-tier gateways is the
# common failure, but a long queue would hold the HTTP request hostage.
_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = 0.5
_RETRYABLE_STATUS = frozenset({408, 409, 429})

# Patched in tests to avoid real delays.
_sleep = asyncio.sleep


def _secret(*candidates: SecretStr | None) -> str:
    """First non-empty secret, so LLM_API_KEY can override OPENAI_API_KEY."""
    for candidate in candidates:
        if candidate is not None:
            value = candidate.get_secret_value().strip()
            if value:
                return value
    return ""


def _client(settings: Settings, *, api_key: str, base_url: str | None) -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=api_key,
        # None keeps the SDK's default OpenAI endpoint (legacy behaviour).
        base_url=base_url or None,
        timeout=settings.provider_timeout_seconds,
        # Retries are owned here so each attempt can be traced/counted.
        max_retries=0,
    )


async def _with_retry[T](operation: Callable[[], Awaitable[T]], *, what: str) -> T:
    """Run an upstream call, retrying only transient failures.

    API keys and response bodies never appear in the raised message. The
    original exception is chained for server-side logs, where the SDK may
    include a sanitised response body but never our credentials.
    """
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            return await operation()
        except APIConnectionError as exc:
            if attempt == _MAX_ATTEMPTS:
                raise ProviderUnavailable(
                    f"{what} failed: provider unreachable after {_MAX_ATTEMPTS} attempts"
                ) from exc
        except APIStatusError as exc:
            status = exc.status_code
            if status not in _RETRYABLE_STATUS and status < 500:
                raise ProviderUnavailable(
                    f"{what} failed: provider rejected the request (HTTP {status})"
                ) from exc
            if attempt == _MAX_ATTEMPTS:
                raise ProviderUnavailable(
                    f"{what} failed: provider unavailable (HTTP {status}) "
                    f"after {_MAX_ATTEMPTS} attempts"
                ) from exc
        await _sleep(_BACKOFF_SECONDS * (2 ** (attempt - 1)))
    raise AssertionError("unreachable")  # pragma: no cover


class OpenAILLMProvider(LLMProvider):
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.llm_model
        self._client = _client(
            settings,
            api_key=_secret(settings.llm_api_key, settings.openai_api_key),
            base_url=settings.llm_base_url,
        )

    async def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        tools: Sequence[ToolSpec] = (),
        force_tool: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 800,
    ) -> LLMResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._map(m) for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
            payload["tool_choice"] = "auto"
        if force_tool is not None:
            payload["tool_choice"] = {"type": "function", "function": {"name": force_tool}}

        completion = await _with_retry(
            lambda: self._client.chat.completions.create(**payload),
            what="chat completion",
        )
        choice = completion.choices[0]
        message = choice.message
        calls: list[ToolCall] = []
        for call in message.tool_calls or []:
            if call.type != "function":
                continue
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                logger.warning(
                    "discarding malformed tool arguments", extra={"tool": call.function.name}
                )
                arguments = {}
            calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))

        usage = completion.usage
        return LLMResult(
            text=message.content or "",
            model=completion.model,
            tool_calls=calls,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
            finish_reason=choice.finish_reason or "stop",
        )

    @staticmethod
    def _map(message: ChatMessage) -> ChatCompletionMessageParam:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id or "",
                "content": message.content,
            }
        if message.role == "assistant":
            if message.tool_calls:
                return {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments),
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            return {"role": "assistant", "content": message.content}
        if message.role == "system":
            return {"role": "system", "content": message.content}
        return {"role": "user", "content": message.content}


class OpenAIEmbeddingProvider(EmbeddingProvider):
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.embedding_model
        self.dim = settings.embedding_dimensions
        # Send `dimensions` only when configured: the parameter is optional and
        # not every OpenAI-compatible endpoint implements it.
        self._send_dimensions = settings.embedding_dimensions_configured
        self._client = _client(
            settings,
            api_key=_secret(settings.embedding_api_key, settings.openai_api_key),
            base_url=settings.embedding_base_url,
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _EMBED_BATCH):
            batch = list(texts[start : start + _EMBED_BATCH])
            kwargs: dict[str, Any] = {
                "model": self.model,
                "input": batch,
                "timeout": self.settings.provider_timeout_seconds,
            }
            if self._send_dimensions:
                kwargs["dimensions"] = self.dim
            response = await _with_retry(
                partial(self._client.embeddings.create, **kwargs),
                what="embedding",
            )
            for item in sorted(response.data, key=lambda d: d.index):
                vector = list(item.embedding)
                if len(vector) != self.dim:
                    raise RuntimeError(
                        f"embedding dim mismatch: model returned {len(vector)}, "
                        f"EMBEDDING_DIMENSIONS={self.dim}"
                    )
                vectors.append(vector)
        return vectors
