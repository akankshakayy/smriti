"""The development-only cloud exception to rule 1 (CLAUDE.md).

A cloud provider (LLM_PROVIDER=claude_cli, ASR_PROVIDER=sarvam) may process a
recording only when ENVIRONMENT=development and the recording's conversation id
is in its organization's cloud allow-list (plan 22.2; the operator organization's
default is CLOUD_ALLOWED_RECORDINGS; a list counts only its own meetings).
Everything else is refused before anything is sent (fail closed). Pilot and
production stay fully on premises.

    allowed = allowed_meetings(db, settings)
    check_allowed(settings, {conversation_id}, what="Sarvam speech-to-text", allowed=allowed)
    meetings_in(db, ids)          # the meetings a set of ids (segments, chunks, ...) belong to
    llm_cloud_scope(settings, db) # None (on-prem LLM) or the meetings the cloud LLM may see
"""

import re
import uuid
from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record_now
from smriti_backend.audit.models import AuditAction, AuditOutcome
from smriti_backend.settings import Settings

CLOUD_LLM_PROVIDERS = frozenset({"claude_cli"})
CLOUD_ASR_PROVIDERS = frozenset({"sarvam"})

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class CloudNotAllowedError(Exception):
    """A cloud provider was asked to process something it may not (rule 1)."""


def is_development(settings: Settings) -> bool:
    return settings.environment == "development"


def route_providers(raw: str) -> list[str]:
    """The providers LLM_ROUTES names ("<purpose>=<provider>[:<model>]", comma-separated;
    `llm.routes.parse_routes` refuses malformed entries when the gateway is built)."""
    out = []
    for entry in raw.split(","):
        _, sep, target = entry.partition("=")
        if sep:
            out.append(target.strip().partition(":")[0])
    return out


def llm_cloud_providers(settings: Settings) -> list[str]:
    """Cloud LLM providers in use: LLM_PROVIDER and any LLM_ROUTES target (10.25)."""
    used = [settings.llm_provider, *route_providers(settings.llm_routes)]
    return [p for p in dict.fromkeys(used) if p in CLOUD_LLM_PROVIDERS]


def llm_is_cloud(settings: Settings) -> bool:
    """True if any LLM call may go to a cloud provider (then Q&A is scoped to the
    allow-listed meetings, fail closed)."""
    return bool(llm_cloud_providers(settings))


def allowed_meetings(db: Session, settings: Settings) -> frozenset[uuid.UUID]:
    """Every meeting a cloud provider may process: none outside development; else each
    organization's allow-list, counting only that organization's own meetings."""
    if not is_development(settings):
        return frozenset()
    from smriti_backend.orgs.config import all_cloud_allowed

    return all_cloud_allowed(db, settings)


def llm_allowed_meetings(db: Session, settings: Settings) -> frozenset[uuid.UUID]:
    """Every meeting the cloud LLM may process (never speech-to-text): the allow-lists,
    plus every meeting of an organization with "cloud LLM for all meetings" on (10.35,
    the product owner's temporary decision); none outside development."""
    if not is_development(settings):
        return frozenset()
    from smriti_backend.orgs.config import llm_all_meetings_orgs

    allowed = set(allowed_meetings(db, settings))
    orgs = llm_all_meetings_orgs(db, settings)
    if orgs:
        allowed.update(
            db.execute(
                text("SELECT id FROM conversations WHERE organization_id = ANY(:orgs)"),
                {"orgs": orgs},
            ).scalars()
        )
    return frozenset(allowed)


def cloud_summaries_for(db: Session, settings: Settings, organization_id: uuid.UUID) -> bool:
    """Whether this organization's meetings go to the cloud LLM without being listed
    (10.35): what the recording notice must say."""
    if not (is_development(settings) and llm_is_cloud(settings)):
        return False
    from smriti_backend.orgs.config import llm_all_meetings_orgs

    return organization_id in llm_all_meetings_orgs(db, settings)


def llm_cloud_scope(settings: Settings, db: Session) -> frozenset[uuid.UUID] | None:
    """None when the LLM runs on premises (no restriction). Otherwise the meetings
    the cloud LLM may see: the allow-lists (and 10.35's whole organizations) in
    development, none anywhere else."""
    if not llm_is_cloud(settings) or settings.llm_onprem_provider:
        # On premises, or an on-prem LLM takes what the cloud may not see (10.24).
        return None
    return llm_allowed_meetings(db, settings)


def active_cloud_providers(settings: Settings) -> list[str]:
    """The cloud providers this install would use (development only), for the badge."""
    if not is_development(settings):
        return []
    active = llm_cloud_providers(settings)
    active += [p for p in settings.asr_selectable if p in CLOUD_ASR_PROVIDERS]
    return active


def check_allowed(
    settings: Settings,
    conversation_ids: Iterable[uuid.UUID],
    *,
    what: str,
    allowed: frozenset[uuid.UUID],
) -> None:
    """Raise CloudNotAllowedError unless every meeting is allowed for cloud use
    (`allowed`: `allowed_meetings(db, settings)`)."""
    if not is_development(settings):
        raise CloudNotAllowedError(
            f"{what} is a cloud provider: allowed only with ENVIRONMENT=development "
            f"(this install is {settings.environment!r}); nothing was sent"
        )
    refused = sorted(str(c) for c in set(conversation_ids) - allowed)
    if refused:
        raise CloudNotAllowedError(
            f"{what} is a cloud provider and {len(refused)} meeting(s) are not in their "
            f"organization's cloud allow-list (CLOUD_ALLOWED_RECORDINGS) "
            f"({', '.join(refused)}); nothing was sent"
        )


def uuids_in(values: Iterable[str]) -> set[uuid.UUID]:
    """Every UUID written in the given strings (ids may be comma-joined)."""
    return {uuid.UUID(m.lower()) for v in values for m in _UUID.findall(v or "")}


# Tables whose rows belong to one meeting, and the column naming it.
_MEETING_TABLES = (
    ("conversations", "id"),
    ("audio_tracks", "conversation_id"),
    ("transcripts", "conversation_id"),
    ("transcript_segments", "conversation_id"),
    ("search_chunks", "conversation_id"),
    ("summaries", "conversation_id"),
    ("summary_items", "conversation_id"),
    ("context_summaries", "conversation_id"),
    ("action_points", "origin_conversation_id"),
    ("llm_snapshots", "conversation_id"),
)


def meetings_in(db: Session, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The meetings that rows with these ids belong to (ids of other things, such as
    glossary terms or people, belong to none and are ignored)."""
    wanted = [str(i) for i in set(ids)]
    if not wanted:
        return set()
    sql = " UNION ".join(
        f"SELECT {col} FROM {table} WHERE id = ANY(CAST(:ids AS uuid[])) AND {col} IS NOT NULL"
        for table, col in _MEETING_TABLES
    )
    return {row[0] for row in db.execute(text(sql), {"ids": wanted})}


def audit_refusal(
    sessions: sessionmaker[Session],
    *,
    provider: str,
    purpose: str,
    conversation_ids: Iterable[uuid.UUID],
    reason: str,
) -> None:
    """A refused cloud call, in its own transaction (ids only, never content)."""
    record_now(
        sessions,
        actor_id=None,
        action=AuditAction.EXPORT,
        resource_type="cloud_provider",
        resource_id=None,
        outcome=AuditOutcome.DENIED,
        details={
            "provider": provider,
            "purpose": purpose,
            "meeting_ids": sorted(str(c) for c in conversation_ids),
            "reason": reason[:300],
        },
    )
