"""Imports every ORM model so Base.metadata is complete (used by Alembic)."""

from smriti_backend.access.models import BreakGlassGrant, ConversationAccess
from smriti_backend.actions.models import (
    ActionExtraction,
    ActionFollowUp,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
    ActionPointMention,
    StatusProposal,
)
from smriti_backend.agent.models import AgentRun, AgentStep, ToolApproval, ToolSetting
from smriti_backend.answer_key.models import AnswerKeyScore, AnswerKeyVersion
from smriti_backend.asr_usage import ProviderUsageDay
from smriti_backend.assistant.models import AssistantMessage
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import RefreshToken, User
from smriti_backend.context.models import (
    ContextSummary,
    GlossaryTerm,
    Person,
    PinnedItem,
    PinnedNote,
    Workspace,
    WorkspaceMember,
)
from smriti_backend.conversations.confidence import SegmentWords
from smriti_backend.conversations.corrections import SegmentCorrection
from smriti_backend.conversations.levels import SegmentLevel
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    Transcript,
    TranscriptSegment,
)
from smriti_backend.governance.models import ApprovalRequest
from smriti_backend.guardrails.models import InstructionFlag
from smriti_backend.home.models import UserPreferences
from smriti_backend.jobs.models import Job
from smriti_backend.killswitch.models import AppSetting
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.relay_models import LLMRelayRequest
from smriti_backend.meeting_email.models import EmailRecipient, EmailSend, MeetingEmail
from smriti_backend.metrics.models import EvalRun, TranscriptionRun
from smriti_backend.notifications.models import Notification
from smriti_backend.orgs.models import Organization
from smriti_backend.pii.models import PiiScreening, PiiSpan
from smriti_backend.qa.models import Question, QuestionSource
from smriti_backend.recordings.models import AudioTrack, RecordingGap, TrackChunk
from smriti_backend.remote_asr.health import TranscriptionWorkerOutage
from smriti_backend.remote_asr.models import ServiceToken
from smriti_backend.runs.models import PipelineRun
from smriti_backend.scripts_view.models import SegmentScript, TranscriptViewChoice
from smriti_backend.search.models import SearchChunk
from smriti_backend.speaker_id.models import (
    EnrollInvite,
    MeetingAttendee,
    SegmentSpeakerOverride,
    SpeakerEdit,
    SpeakerNegativeExample,
    SpeakerSuggestion,
    VoiceCalibration,
    VoiceEnrollment,
    VoiceEnrollmentEvent,
    VoiceProfile,
    VoiceProfileUpdate,
    VoiceProfileVersion,
)
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.summaries.edits import SummaryItemEdit
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem
from smriti_backend.telemetry.models import TelemetryEvent
from smriti_backend.test_excerpts.models import TestExcerpt

__all__ = [
    "SpeakerVersion",
    "AnswerKeyScore",
    "AnswerKeyVersion",
    "SegmentLevel",
    "SegmentScript",
    "TranscriptViewChoice",
    "ServiceToken",
    "TranscriptionWorkerOutage",
    "PipelineRun",
    "AssistantMessage",
    "EmailRecipient",
    "EmailSend",
    "MeetingEmail",
    "VoiceEnrollmentEvent",
    "EnrollInvite",
    "MeetingAttendee",
    "SegmentSpeakerOverride",
    "SpeakerEdit",
    "SpeakerSuggestion",
    "VoiceEnrollment",
    "VoiceProfile",
    "VoiceProfileUpdate",
    "VoiceProfileVersion",
    "SpeakerNegativeExample",
    "VoiceCalibration",
    "UserPreferences",
    "EvalRun",
    "TranscriptionRun",
    "ActionFollowUp",
    "StatusProposal",
    "ActionExtraction",
    "ActionPoint",
    "ActionPointAssignee",
    "ActionPointDeadline",
    "ActionPointDependency",
    "ActionPointMention",
    "AgentRun",
    "AgentStep",
    "AppSetting",
    "Organization",
    "ApprovalRequest",
    "ProviderUsageDay",
    "AudioTrack",
    "BreakGlassGrant",
    "AuditLog",
    "ContextSummary",
    "Conversation",
    "GlossaryTerm",
    "InstructionFlag",
    "ConversationAccess",
    "Job",
    "LLMSnapshot",
    "LLMRelayRequest",
    "Notification",
    "Person",
    "PiiScreening",
    "PiiSpan",
    "PinnedItem",
    "PinnedNote",
    "Question",
    "QuestionSource",
    "RecordingGap",
    "RefreshToken",
    "SearchChunk",
    "SegmentCorrection",
    "SegmentWords",
    "SummaryItemEdit",
    "SpeakerName",
    "Summary",
    "SummaryCitation",
    "SummaryItem",
    "TelemetryEvent",
    "TestExcerpt",
    "ToolApproval",
    "ToolSetting",
    "TrackChunk",
    "Transcript",
    "TranscriptSegment",
    "User",
    "Workspace",
    "WorkspaceMember",
]
