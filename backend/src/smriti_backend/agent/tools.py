"""The tool registry (CLAUDE.md, "Harness engineering").

A tool has a name, a description, an arguments model (its JSON schema is what
the LLM is shown, and what arguments are validated against), a risk level and
a default enabled flag. Read tools run freely; write and external tools pause
for a person's approval (see `harness`). The enabled flag can be switched at
any time (`tool_settings`, `PATCH /admin/tools/{name}`) and is checked on every
call.

A handler gets a `ToolContext`: a database session and the user the agent acts
for, never more. It must enforce that user's permissions itself, in the query
(`access.query.restrict_to_accessible`, rule 4): no tool is a way around them.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User


class RiskLevel(StrEnum):
    READ = "read"
    WRITE = "write"
    EXTERNAL = "external"


@dataclass(frozen=True)
class ToolContext:
    db: Session
    user: User


Handler = Callable[[ToolContext, Any], Any]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    risk: RiskLevel
    handler: Handler
    enabled_by_default: bool = True

    @property
    def schema(self) -> dict[str, Any]:
        return self.args.model_json_schema()

    @property
    def needs_approval(self) -> bool:
        return self.risk != RiskLevel.READ


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda t: t.name)


REGISTRY = ToolRegistry()


def tool(
    name: str, description: str, args: type[BaseModel], risk: RiskLevel, *, enabled: bool = True
) -> Callable[[Handler], Handler]:
    """Decorator: register a handler in the default registry."""

    def register(handler: Handler) -> Handler:
        REGISTRY.register(Tool(name, description, args, risk, handler, enabled))
        return handler

    return register
