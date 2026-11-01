"""HTTP client for the on-premises LLM. Only the gateway may use it.

Reached through an OpenAI-compatible `/chat/completions` endpoint configured by
LLM_* env vars: Ollama in dev, vLLM in production. Never a cloud API (CLAUDE.md
rule 1). Everything else calls `smriti_backend.llm.gateway.LLMGateway`, which
records a context snapshot of every call.
"""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from smriti_backend.settings import Settings

Message = dict[str, str]


class LLMError(Exception):
    """The LLM call failed in a way a retry may fix (endpoint down, timeout, 5xx)."""


class LLMConfigError(Exception):
    """The endpoint rejected the request (e.g. unknown model); retrying will not help."""


@dataclass(frozen=True)
class ChatResult:
    text: str
    # As reported by the endpoint; None if it reports no usage.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


class ChatClient(Protocol):
    model_name: str
    # Where the model is served, for the snapshot (no credentials).
    endpoint: str
    # Sampling parameters sent with every request, for the snapshot.
    params: dict[str, Any]

    def complete_json(self, messages: list[Message]) -> ChatResult:
        """The assistant's reply to `messages`, asked for as a JSON object."""
        ...


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class OpenAICompatibleChat:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.model_name = settings.llm_model
        self.endpoint = settings.llm_base_url.rstrip("/")
        self.params: dict[str, Any] = {
            "temperature": settings.llm_temperature,
            "response_format": {"type": "json_object"},
        }
        headers = {}
        if settings.llm_api_key is not None:
            headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"
        self._client = httpx.Client(
            base_url=self.endpoint + "/",
            headers=headers,
            timeout=settings.llm_timeout_seconds,
            transport=transport,
        )

    def complete_json(self, messages: list[Message]) -> ChatResult:
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            **self.params,
            "stream": False,
        }
        try:
            response = self._client.post("chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM endpoint {self.endpoint} unreachable: {exc}") from exc
        if response.status_code >= 500:
            raise LLMError(f"LLM endpoint error {response.status_code}: {response.text[:500]}")
        if response.status_code >= 400:
            raise LLMConfigError(
                f"LLM endpoint rejected the request ({response.status_code}): {response.text[:500]}"
            )
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected LLM response: {response.text[:500]}") from exc
        if not isinstance(content, str):
            raise LLMError(f"LLM reply has no text: {response.text[:500]}")
        if choice.get("finish_reason") == "length":
            raise LLMError("LLM reply was cut off (context or max tokens too small)")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return ChatResult(
            text=content,
            prompt_tokens=_int_or_none(usage.get("prompt_tokens")),
            completion_tokens=_int_or_none(usage.get("completion_tokens")),
            finish_reason=choice.get("finish_reason"),
        )
