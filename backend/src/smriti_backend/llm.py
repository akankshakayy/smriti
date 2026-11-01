"""The on-premises LLM, behind a small interface.

Reached through an OpenAI-compatible `/chat/completions` endpoint configured by
LLM_* env vars: Ollama in dev, vLLM in production. Never a cloud API (CLAUDE.md
rule 1). Callers get the reply text back unparsed, so they can store it exactly.
"""

from functools import lru_cache
from typing import Any, Protocol

import httpx

from smriti_backend.settings import Settings, get_settings

Message = dict[str, str]


class LLMError(Exception):
    """The LLM call failed in a way a retry may fix (endpoint down, timeout, 5xx)."""


class LLMConfigError(Exception):
    """The endpoint rejected the request (e.g. unknown model); retrying will not help."""


class ChatModel(Protocol):
    model_name: str

    def complete_json(self, messages: list[Message]) -> str:
        """The assistant's reply to `messages`, asked for as a JSON object."""
        ...


class OpenAICompatibleChat:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.model_name = settings.llm_model
        self._temperature = settings.llm_temperature
        headers = {}
        if settings.llm_api_key is not None:
            headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"
        self._client = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/") + "/",
            headers=headers,
            timeout=settings.llm_timeout_seconds,
            transport=transport,
        )

    def complete_json(self, messages: list[Message]) -> str:
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": self._temperature,
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        try:
            response = self._client.post("chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM endpoint {self._client.base_url} unreachable: {exc}") from exc
        if response.status_code >= 500:
            raise LLMError(f"LLM endpoint error {response.status_code}: {response.text[:500]}")
        if response.status_code >= 400:
            raise LLMConfigError(
                f"LLM endpoint rejected the request ({response.status_code}): {response.text[:500]}"
            )
        try:
            choice = response.json()["choices"][0]
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected LLM response: {response.text[:500]}") from exc
        if not isinstance(content, str):
            raise LLMError(f"LLM reply has no text: {response.text[:500]}")
        if choice.get("finish_reason") == "length":
            raise LLMError("LLM reply was cut off (context or max tokens too small)")
        return content


@lru_cache
def get_chat_model() -> ChatModel:
    return OpenAICompatibleChat(get_settings())
