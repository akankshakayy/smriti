"""The OpenAI-compatible LLM client, against a fake HTTP endpoint."""

import json

import httpx
import pytest
from pydantic import SecretStr

from smriti_backend.llm.client import ChatResult, LLMConfigError, LLMError, OpenAICompatibleChat
from smriti_backend.settings import Settings


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "postgres_password": SecretStr("x"),
        "jwt_secret": SecretStr("s" * 40),
        "llm_base_url": "http://llm.local:11434/v1/",
        "llm_model": "qwen-test",
        "llm_temperature": 0.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def reply(content: object, finish_reason: str = "stop", usage: object = None) -> dict[str, object]:
    if usage is not None:
        return {**reply(content, finish_reason), "usage": usage}
    return {"choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": finish_reason}]}  # fmt: skip


def chat(handler: object, **overrides: object) -> OpenAICompatibleChat:
    return OpenAICompatibleChat(settings(**overrides), httpx.MockTransport(handler))  # type: ignore[arg-type]


def test_posts_a_json_mode_chat_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=reply('{"summary": []}'))

    messages = [{"role": "user", "content": "hi"}]
    assert chat(handler).complete_json(messages) == ChatResult(
        '{"summary": []}', finish_reason="stop"
    )

    (request,) = seen
    assert str(request.url) == "http://llm.local:11434/v1/chat/completions"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "qwen-test"
    assert body["messages"] == messages
    assert body["temperature"] == 0.0
    assert body["response_format"] == {"type": "json_object"}


def test_sends_the_api_key_when_configured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer k3y"
        return httpx.Response(200, json=reply("{}"))

    assert chat(handler, llm_api_key=SecretStr("k3y")).complete_json([]).text == "{}"


def test_reports_token_usage() -> None:
    usage = {"prompt_tokens": 812, "completion_tokens": 95, "total_tokens": 907}
    client = chat(lambda _request: httpx.Response(200, json=reply("{}", usage=usage)))

    result = client.complete_json([])

    assert (result.prompt_tokens, result.completion_tokens) == (812, 95)
    assert client.endpoint == "http://llm.local:11434/v1"
    assert client.params == {"temperature": 0.0, "response_format": {"type": "json_object"}}


def test_empty_api_key_means_none() -> None:
    assert settings(llm_api_key="").llm_api_key is None


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(503, text="loading"), LLMError),
        (httpx.Response(404, text='{"error": "model not found"}'), LLMConfigError),
        (httpx.Response(200, text="<html>"), LLMError),
        (httpx.Response(200, json=reply(None)), LLMError),
        (httpx.Response(200, json=reply('{"summ', "length")), LLMError),
    ],
)
def test_failures(response: httpx.Response, error: type[Exception]) -> None:
    with pytest.raises(error):
        chat(lambda _request: response).complete_json([])


def test_unreachable_endpoint_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(LLMError, match="unreachable"):
        chat(handler).complete_json([])
