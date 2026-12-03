"""Per-step LLM routes (plan 10.25): LLM_ROUTES sends some purposes to another
provider or model, e.g. a faster model for the verification steps, without changing
callers. Each route is a full chat client behind the same gateway, so snapshots, the
kill switch and the cloud guard (rule 1) apply to it exactly as to the default.

    LLM_ROUTES="summary.evaluate=claude_cli:haiku,actions.verify=ollama:qwen2.5:3b"
"""

from dataclasses import dataclass

from smriti_backend.llm.client import ChatClient, LLMConfigError, OpenAICompatibleChat
from smriti_backend.settings import Settings

PROVIDERS = ("ollama", "vllm", "claude_cli")


@dataclass(frozen=True)
class Route:
    prefix: str
    provider: str
    model: str | None


def parse_routes(raw: str) -> list[Route]:
    """LLM_ROUTES, longest prefix first; a malformed entry is a config error."""
    routes = []
    for entry in (e.strip() for e in raw.split(",")):
        if not entry:
            continue
        prefix, sep, target = entry.partition("=")
        provider, _, model = target.strip().partition(":")
        if not sep or not prefix.strip() or provider not in PROVIDERS:
            raise LLMConfigError(
                f"LLM_ROUTES entry {entry!r}: expected <purpose>=<provider>[:<model>] "
                f"with provider one of {', '.join(PROVIDERS)}"
            )
        routes.append(Route(prefix.strip(), provider, model.strip() or None))
    return sorted(routes, key=lambda r: -len(r.prefix))


def client_for(settings: Settings, provider: str, model: str | None = None) -> ChatClient:
    """A chat client for `provider` (and `model`, else that provider's configured one)."""
    if provider == "claude_cli":
        from smriti_backend.llm.claude_cli import ClaudeCliChat

        update = {"llm_claude_model": model} if model else {}
        return ClaudeCliChat(settings.model_copy(update=update))
    update = {"llm_provider": provider, **({"llm_model": model} if model else {})}
    return OpenAICompatibleChat(settings.model_copy(update=update))
