"""HTTP client for the on-premises LLM. Only the gateway may use it.

Reached through an OpenAI-compatible `/chat/completions` endpoint configured by
LLM_* env vars: Ollama in dev, vLLM in production (LLM_PROVIDER ollama / vllm).
The one cloud client, development only, is `llm.claude_cli` (CLAUDE.md rule 1).
Everything else calls `smriti_backend.llm.gateway.LLMGateway`, which records a
context snapshot of every call.
"""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from smriti_backend.settings import Settings

Message = dict[str, str]


class LLMError(Exception):
    """The LLM call failed in a way a retry may fix (endpoint down, timeout, 5xx)."""


class AIDisabledError(LLMError):
    """An admin switched all AI off (the global kill switch). Retrying later may
    work, so it is an LLMError: search falls back to keyword, jobs retry."""


class LLMConfigError(Exception):
    """The endpoint rejected the request (e.g. unknown model); retrying will not help."""


@dataclass(frozen=True)
class ChatResult:
    text: str
    # As reported by the endpoint; None if it reports no usage.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    # The exact model that answered, when the provider says (e.g. an alias resolved).
    model: str | None = None
    # What the provider says the call cost, in US dollars (Claude CLI); None on premises.
    cost_usd: float | None = None


class ChatClient(Protocol):
    """Also optional: `provider` (str, for the snapshot), `is_cloud` (bool: the
    gateway's cloud guard applies) and `supports_json_schema` (bool: complete_json
    takes `json_schema=`, the template's reply schema)."""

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
    is_cloud = False

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        # ollama or vllm: the same API, on premises.
        self.provider = settings.llm_provider if settings.llm_provider != "claude_cli" else "ollama"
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


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    prompt_tokens: int | None = None


class EmbeddingClient(Protocol):
    model_name: str
    endpoint: str
    dimensions: int

    def embed(self, texts: list[str]) -> EmbeddingResult: ...


class OpenAICompatibleEmbeddings:
    """POST /embeddings on the on-prem endpoint (Ollama's or vLLM's)."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.provider = settings.llm_provider if settings.llm_provider != "claude_cli" else "ollama"
        self.model_name = settings.embedding_model
        self.endpoint = (settings.embedding_base_url or settings.llm_base_url).rstrip("/")
        self.dimensions = settings.embedding_dimensions
        headers = {}
        if settings.llm_api_key is not None:
            headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"
        self._client = httpx.Client(
            base_url=self.endpoint + "/",
            headers=headers,
            timeout=settings.embedding_timeout_seconds,
            transport=transport,
        )

    def embed(self, texts: list[str]) -> EmbeddingResult:
        try:
            response = self._client.post(
                "embeddings", json={"model": self.model_name, "input": texts}
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"embedding endpoint {self.endpoint} unreachable: {exc}") from exc
        if response.status_code >= 500:
            raise LLMError(
                f"embedding endpoint error {response.status_code}: {response.text[:500]}"
            )
        if response.status_code >= 400:
            raise LLMConfigError(
                f"embedding endpoint rejected the request ({response.status_code}): "
                f"{response.text[:500]}"
            )
        try:
            data = response.json()
            rows = sorted(data["data"], key=lambda r: r["index"])
            vectors = [[float(x) for x in r["embedding"]] for r in rows]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMError(f"unexpected embedding response: {response.text[:500]}") from exc
        if len(vectors) != len(texts):
            raise LLMError(f"asked for {len(texts)} embeddings, got {len(vectors)}")
        for vector in vectors:
            if len(vector) != self.dimensions:
                raise LLMConfigError(
                    f"{self.model_name} returns {len(vector)} dimensions; "
                    f"EMBEDDING_DIMENSIONS is {self.dimensions}"
                )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return EmbeddingResult(vectors, _int_or_none(usage.get("prompt_tokens")))
