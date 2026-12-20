"""Agent harness: traced runs and steps, the tool registry with risk levels and
per-tool kill switches, and human approval of write and external tools
(CLAUDE.md, "Harness engineering")."""

from smriti_backend.agent import builtin_tools  # noqa: F401  (registers the tools)
from smriti_backend.agent.harness import (
    AgentLimits,
    AgentSession,
    AgentStopped,
    ApprovalError,
    ToolResult,
    decide,
)
from smriti_backend.agent.tools import REGISTRY, RiskLevel, Tool, ToolContext, ToolRegistry, tool
from smriti_backend.assistant import acts as assistant_acts  # noqa: F401  (11.8 tools)
from smriti_backend.assistant import tools as assistant_tools  # noqa: F401

__all__ = [
    "REGISTRY",
    "AgentLimits",
    "AgentSession",
    "AgentStopped",
    "ApprovalError",
    "RiskLevel",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "ToolResult",
    "decide",
    "tool",
]
