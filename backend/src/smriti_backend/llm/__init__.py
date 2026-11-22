"""LLM access. Callers use the gateway (`get_gateway`) with a prompt rendered from
the registry (`get_prompt(name, version).render(...)`); nothing else talks to the
model. See CLAUDE.md, "Product principles"."""

from smriti_backend.llm.client import AIDisabledError, LLMConfigError, LLMError, Message
from smriti_backend.llm.gateway import Completion, ContextItem, LLMGateway, get_gateway
from smriti_backend.llm.prompts import PromptError, RenderedPrompt, get_prompt

__all__ = [
    "AIDisabledError",
    "Completion",
    "ContextItem",
    "LLMConfigError",
    "LLMError",
    "LLMGateway",
    "Message",
    "PromptError",
    "RenderedPrompt",
    "get_gateway",
    "get_prompt",
]
