"""The agent harness: how an agent calls the LLM and tools, traced step by step.

    session = AgentSession.start(sessions, gateway, user_id=..., purpose="qa", goal=question)
    decision = session.complete(prompt, purpose="qa.step")        # an `llm` step
    result = session.call_tool("search_transcripts", {...}, decided_by=decision)
    ...
    session.finish()

Every step is written in its own transaction (like LLM snapshots), so the trace
survives a failure. An `llm` step links to the snapshot of its call; a `tool`
step to the snapshot of the LLM call that chose it.

`call_tool` checks, in order: the tool exists; it is switched on (read from
tool_settings at every call); the arguments match its schema. A read tool then
runs with the acting user's permissions. A write or external tool does not run:
it becomes a pending approval and the run pauses until a person decides
(`decide`): approve, reject, or edit the arguments and approve. Only then does
it run, still with the acting user's permissions and only if still switched on.
"""

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.agent.models import (
    AgentRun,
    AgentStep,
    ApprovalStatus,
    RunStatus,
    StepKind,
    StepStatus,
    StopReason,
    ToolApproval,
    ToolSetting,
)
from smriti_backend.agent.tools import REGISTRY, Tool, ToolContext, ToolRegistry
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import Role, User
from smriti_backend.killswitch.service import ai_enabled
from smriti_backend.llm import AIDisabledError, Completion, ContextItem, LLMGateway, RenderedPrompt
from smriti_backend.settings import get_settings
from smriti_backend.telemetry import Event, EventType, TelemetryWriter

MAX_ERROR_CHARS = 2000


class ApprovalError(Exception):
    """The decision cannot be made (already decided, tool switched off, ...)."""


STOP_MESSAGES = {
    StopReason.AI_DISABLED: "stopped: AI features are switched off by an administrator",
    StopReason.MAX_STEPS: "stopped: the run took too many steps",
    StopReason.MAX_SECONDS: "stopped: the run took too long",
    StopReason.MAX_TOKENS: "stopped: the run used too many tokens",
    StopReason.RATE_LIMITED: "stopped: too many requests this hour; try again later",
}


@dataclass(frozen=True)
class AgentLimits:
    """Per-run caps and the per-user rate (plan 6.5), from AGENT_* settings."""

    max_steps: int = 8
    max_seconds: float = 120.0
    max_tokens: int = 30000
    runs_per_user_per_hour: int = 30

    @classmethod
    def from_settings(cls) -> "AgentLimits":
        s = get_settings()
        return cls(
            s.agent_max_steps, s.agent_max_seconds, s.agent_max_tokens,
            s.agent_runs_per_user_per_hour,
        )  # fmt: skip


def runs_this_hour(db: Session, user_id: uuid.UUID) -> int:
    """The user's agent runs started in the last hour (database clock)."""
    return (
        db.scalar(
            select(func.count()).where(
                AgentRun.user_id == user_id,
                AgentRun.created_at > func.now() - text("interval '1 hour'"),
            )
        )
        or 0
    )


class AgentStopped(Exception):
    """A guardrail ended the run (it is already marked stopped, with the reason)."""

    def __init__(self, reason: StopReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ToolResult:
    status: StepStatus
    step_id: uuid.UUID
    result: Any = None
    error: str | None = None
    approval_id: uuid.UUID | None = None


def tool_enabled(db: Session, tool: Tool) -> bool:
    setting = db.get(ToolSetting, tool.name)
    return setting.enabled if setting is not None else tool.enabled_by_default


def _ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _append_step(sessions: sessionmaker[Session], run_id: uuid.UUID, **fields: Any) -> uuid.UUID:  # noqa: ANN401
    """Add the run's next step (positions stay gapless under concurrent calls)."""
    with sessions.begin() as db:
        run = db.get(AgentRun, run_id, with_for_update=True)
        if run is None:
            raise LookupError(f"agent run {run_id} not found")
        position = db.scalar(select(func.count()).where(AgentStep.run_id == run_id)) or 0
        step = AgentStep(id=uuid.uuid4(), run_id=run_id, position=position, **fields)
        db.add(step)
        status = fields.get("status")
        if status == StepStatus.AWAITING_APPROVAL:
            run.status = RunStatus.PAUSED
        return step.id


def execute_tool(
    sessions: sessionmaker[Session], tool: Tool, args: BaseModel, user_id: uuid.UUID | None
) -> tuple[Any, int]:
    """Run a tool as `user_id` in its own transaction. Returns (result, its JSON size)."""
    with sessions() as db:
        user = db.get(User, user_id) if user_id else None
        if user is None or not user.is_active:
            raise PermissionError("the user this agent acts for is not active")
        result = tool.handler(ToolContext(db, user), args)
        size = len(json.dumps(result, ensure_ascii=False, default=str).encode())
        db.commit()
        return result, size


class AgentSession:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID | None = None,
        registry: ToolRegistry = REGISTRY,
        limits: AgentLimits | None = None,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self.run_id = run_id
        self.user_id = user_id
        self.conversation_id = conversation_id
        self._registry = registry
        self.limits = limits or AgentLimits.from_settings()
        self._started = time.monotonic()
        self.steps = 0
        self.tokens = 0

    @classmethod
    def start(
        cls,
        sessions: sessionmaker[Session],
        gateway: LLMGateway,
        *,
        user_id: uuid.UUID,
        purpose: str,
        goal: str | None = None,
        conversation_id: uuid.UUID | None = None,
        registry: ToolRegistry = REGISTRY,
        limits: AgentLimits | None = None,
    ) -> "AgentSession":
        """A new traced run. AIDisabledError if AI is switched off; AgentStopped
        (the run recorded as stopped, rate_limited) if the user is over the rate."""
        limits = limits or AgentLimits.from_settings()
        run_id = uuid.uuid4()
        with sessions.begin() as db:
            if not ai_enabled(db):
                raise AIDisabledError("AI features are switched off by an administrator")
            over = runs_this_hour(db, user_id) >= limits.runs_per_user_per_hour
            db.add(
                AgentRun(
                    id=run_id,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    purpose=purpose,
                    goal=goal,
                    status=RunStatus.RUNNING,
                )
            )
        session = cls(sessions, gateway, run_id, user_id, conversation_id, registry, limits)
        if over:
            raise session.stop(StopReason.RATE_LIMITED)
        return session

    def complete(
        self, prompt: RenderedPrompt, *, purpose: str, context: list[ContextItem] | None = None
    ) -> Completion:
        """One LLM call through the gateway, traced as an `llm` step."""
        self._guard()
        started = time.monotonic()
        try:
            completion = self._gateway.complete_json(
                prompt, purpose=purpose, conversation_id=self.conversation_id, context=context or []
            )
        except AIDisabledError:
            raise self.stop(StopReason.AI_DISABLED) from None
        except Exception as exc:
            self.steps += 1
            _append_step(
                self._sessions,
                self.run_id,
                kind=StepKind.LLM,
                snapshot_id=getattr(exc, "snapshot_id", None),
                duration_ms=_ms(started),
                status=StepStatus.ERROR,
                error=f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS],
            )
            raise
        _append_step(
            self._sessions,
            self.run_id,
            kind=StepKind.LLM,
            snapshot_id=completion.snapshot_id,
            result_size=len(completion.text.encode()),
            duration_ms=_ms(started),
            status=StepStatus.OK,
        )
        self.steps += 1
        self.tokens += completion.tokens
        self._guard(after=True)
        return completion

    def call_tool(
        self, name: str, arguments: dict[str, Any], *, decided_by: Completion | None
    ) -> ToolResult:
        """Call a tool the LLM chose (`decided_by` is that LLM call's completion)."""
        self._guard()
        started = time.monotonic()
        snapshot_id = decided_by.snapshot_id if decided_by else None

        def step(status: StepStatus, **fields: Any) -> uuid.UUID:  # noqa: ANN401
            self.steps += 1
            return _append_step(
                self._sessions,
                self.run_id,
                kind=StepKind.TOOL,
                snapshot_id=snapshot_id,
                tool_name=name,
                arguments=arguments,
                duration_ms=_ms(started),
                status=status,
                **fields,
            )

        def refuse(why: str) -> ToolResult:
            return ToolResult(StepStatus.REFUSED, step(StepStatus.REFUSED, error=why), error=why)

        tool = self._registry.get(name)
        if tool is None:
            return refuse(f"unknown tool {name!r}")
        with self._sessions() as db:
            if not tool_enabled(db, tool):
                return refuse(f"tool {name!r} is switched off")
        try:
            args = tool.args.model_validate(arguments)
        except ValidationError as exc:
            return refuse(f"invalid arguments: {exc}"[:MAX_ERROR_CHARS])

        if tool.needs_approval:
            approval_id = uuid.uuid4()
            with self._sessions.begin() as db:
                db.add(
                    ToolApproval(
                        id=approval_id,
                        run_id=self.run_id,
                        tool_name=name,
                        risk=tool.risk.value,
                        arguments=args.model_dump(mode="json"),
                        requested_for=self.user_id,
                        status=ApprovalStatus.PENDING,
                    )
                )
            step_id = step(StepStatus.AWAITING_APPROVAL, approval_id=approval_id)
            return ToolResult(StepStatus.AWAITING_APPROVAL, step_id, approval_id=approval_id)

        try:
            result, size = execute_tool(self._sessions, tool, args, self.user_id)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
            return ToolResult(StepStatus.ERROR, step(StepStatus.ERROR, error=error), error=error)
        return ToolResult(StepStatus.OK, step(StepStatus.OK, result_size=size), result=result)

    def _guard(self, *, after: bool = False) -> None:
        """Before every step (and after an LLM call): stop the run if a guardrail
        says so: AI switched off, or a limit reached. Before a step, the step cap
        counts the step about to be taken; after one, time and tokens are checked."""
        with self._sessions() as db:
            enabled = ai_enabled(db)
        if not enabled:
            raise self.stop(StopReason.AI_DISABLED)
        if not after and self.steps >= self.limits.max_steps:
            raise self.stop(StopReason.MAX_STEPS)
        if time.monotonic() - self._started > self.limits.max_seconds:
            raise self.stop(StopReason.MAX_SECONDS)
        if self.tokens > self.limits.max_tokens:
            raise self.stop(StopReason.MAX_TOKENS)

    def stop(self, reason: StopReason, message: str | None = None) -> AgentStopped:
        """Mark the run stopped with `reason`; returns the exception to raise."""
        message = message or STOP_MESSAGES[reason]
        with self._sessions.begin() as db:
            run = db.get(AgentRun, self.run_id, with_for_update=True)
            if run is not None and run.status != RunStatus.STOPPED:
                run.status = RunStatus.STOPPED
                run.stop_reason = reason.value
                run.error = message
                run.finished_at = datetime.now(UTC)
        return AgentStopped(reason, message)

    def finish(self, error: str | None = None) -> None:
        with self._sessions.begin() as db:
            run = db.get(AgentRun, self.run_id, with_for_update=True)
            if run is None or run.status == RunStatus.STOPPED:
                return
            run.status = RunStatus.FAILED if error else RunStatus.SUCCEEDED
            run.error = error
            run.finished_at = datetime.now(UTC)


def decide(
    sessions: sessionmaker[Session],
    approval_id: uuid.UUID,
    decider: User,
    *,
    approve: bool,
    arguments: dict[str, Any] | None = None,
    registry: ToolRegistry = REGISTRY,
    telemetry: TelemetryWriter | None = None,
) -> ToolApproval:
    """Approve (optionally with edited arguments) or reject a pending tool call. An
    approved call runs now, with the permissions of the user the agent acts for."""
    started = time.monotonic()
    with sessions.begin() as db:
        approval = db.get(ToolApproval, approval_id, with_for_update=True)
        if approval is None or not (
            approval.requested_for == decider.id
            or (  # an admin of the same organization only (plan 22.1)
                decider.role == Role.ADMIN and approval.organization_id == decider.organization_id
            )
        ):
            raise LookupError("approval not found")
        if approval.status != ApprovalStatus.PENDING:
            raise ApprovalError(f"already {approval.status.value}")
        tool = registry.get(approval.tool_name)
        if tool is None:
            raise ApprovalError(f"tool {approval.tool_name!r} no longer exists")
        paused = db.scalars(select(AgentStep).where(AgentStep.approval_id == approval.id)).first()
        snapshot_id = paused.snapshot_id if paused else None
        final = approval.arguments if arguments is None else arguments
        edited = arguments is not None and arguments != approval.arguments

        if approve:
            if not tool_enabled(db, tool):
                raise ApprovalError(f"tool {tool.name!r} is switched off")
            try:
                args = tool.args.model_validate(final)
            except ValidationError as exc:
                raise ApprovalError(f"invalid arguments: {exc}") from exc
            # Runs in its own transaction; this one keeps the approval locked meanwhile.
            try:
                result, size = execute_tool(sessions, tool, args, approval.requested_for)
                error, status = None, StepStatus.OK
            except Exception as exc:
                result, size = None, None
                error, status = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS], StepStatus.ERROR
            approval.status = ApprovalStatus.APPROVED
            approval.approved_arguments = args.model_dump(mode="json")
            approval.result = (
                json.loads(json.dumps(result, default=str)) if result is not None else None
            )
            approval.error = error
        else:
            approval.status = ApprovalStatus.REJECTED
            status, size, error = StepStatus.REJECTED, None, None
        approval.decided_by = decider.id
        approval.decided_at = datetime.now(UTC)
        run = db.get(AgentRun, approval.run_id, with_for_update=True)
        if run is not None and run.status == RunStatus.PAUSED:
            run.status = RunStatus.RUNNING  # the agent can carry on with the outcome
        record(
            db,
            actor_id=decider.id,
            action=AuditAction.EDIT,
            resource_type="tool_approval",
            resource_id=approval.id,
            details={
                "tool": tool.name,
                "decision": "approved" if approve else "rejected",
                "edited": edited,
                "run_id": str(approval.run_id),
            },
        )
        db.flush()
        # Detached before the commit, so it stays readable whatever the session's
        # expire_on_commit setting.
        db.expunge(approval)
        decided = approval
    _append_step(
        sessions,
        decided.run_id,
        kind=StepKind.TOOL,
        snapshot_id=snapshot_id,
        tool_name=tool.name,
        arguments=decided.approved_arguments or final,
        result_size=size,
        duration_ms=_ms(started),
        status=status,
        error=error,
        approval_id=decided.id,
    )
    if telemetry is not None:
        telemetry.emit(
            Event(
                EventType.APPROVAL_DECIDED,
                decider.id,
                resource_type="tool_approval",
                resource_id=str(decided.id),
                properties={
                    "tool": tool.name,
                    "risk": tool.risk.value,
                    "decision": "approved" if approve else "rejected",
                    "edited": edited,
                },
            )
        )
    return decided
