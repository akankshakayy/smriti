"""Test recordings follow the same privacy rules as meetings (plan 10.80, the product
owner's rule of 30-Dec).

A change to transcription or speaker separation is tried on real recordings first
(10.79). What it is tried on are short excerpts named in OPS_TEST_EXCERPTS, kept here and
nowhere else:

- in the meeting's own folder and tied to the meeting's row, so deleting the meeting
  deletes them;
- deleted when the organization's retention period for that meeting ends, and when they
  are taken off the list (`purge`, every minute in the worker);
- sealed with AES-256-GCM under TEST_EXCERPT_KEY, the excerpt's id bound to it;
- readable only with a service token of scope `release_check` (`api.py`), every read
  audited; the runner holds them in memory only while it checks;
- at most MAX_SECONDS long. Never the whole meeting."""

import base64
import binascii
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.orgs.models import Organization
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_backend.test_excerpts.models import TestExcerpt

logger = logging.getLogger(__name__)

STAGE = "test_excerpt"
MAX_SECONDS = 300
NONCE = 12
SPEC = re.compile(r"^([0-9a-f-]{36})@(\d+)-(\d+)(!?)$")


class ExcerptKeyError(RuntimeError):
    """TEST_EXCERPT_KEY is missing or not 32 bytes of base64."""


@dataclass(frozen=True)
class Spec:
    conversation_id: uuid.UUID
    start_ms: int
    end_ms: int
    kind: str


def specs(settings: Settings) -> list[Spec]:
    """`<meeting id>@<start ms>-<end ms>`, a `!` behind it for a window that once stopped
    the library. Anything malformed or too long is left out (and logged)."""
    out = []
    for item in filter(None, (x.strip() for x in (settings.ops_test_excerpts or "").split(","))):
        m = SPEC.match(item)
        start, end = (int(m[2]), int(m[3])) if m else (0, 0)
        if m is None or not 0 < end - start <= MAX_SECONDS * 1000:
            logger.error("OPS_TEST_EXCERPTS: an item is malformed or over %s s", MAX_SECONDS)
            continue
        out.append(Spec(uuid.UUID(m[1]), start, end, "window" if m[4] else "recording"))
    return out


def _key(settings: Settings) -> bytes:
    raw = settings.test_excerpt_key.get_secret_value() if settings.test_excerpt_key else ""
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ExcerptKeyError("TEST_EXCERPT_KEY must be base64") from exc
    if len(key) != 32:
        raise ExcerptKeyError("TEST_EXCERPT_KEY must be 32 bytes (AES-256)")
    return key


def seal(data: bytes, excerpt_id: uuid.UUID, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(NONCE)
    return nonce + AESGCM(_key(settings)).encrypt(nonce, data, excerpt_id.bytes)


def unseal(blob: bytes, excerpt_id: uuid.UUID, settings: Settings) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(_key(settings)).decrypt(blob[:NONCE], blob[NONCE:], excerpt_id.bytes)


def store(db: Session, storage: Storage, settings: Settings, spec: Spec, wav: bytes) -> TestExcerpt:
    """Seal and keep one excerpt (the caller commits)."""
    excerpt_id = uuid.uuid4()
    key = f"conversations/{spec.conversation_id}/test-excerpts/{excerpt_id}.bin"
    storage.save(key, seal(wav, excerpt_id, settings))
    row = TestExcerpt(
        id=excerpt_id,
        conversation_id=spec.conversation_id,
        kind=spec.kind,
        start_ms=spec.start_ms,
        end_ms=spec.end_ms,
        storage_key=key,
    )
    db.add(row)
    record(
        db,
        actor_id=None,
        action=AuditAction.CREATE,
        resource_type="test_excerpt",
        resource_id=excerpt_id,
        details={
            "conversation_id": str(spec.conversation_id),
            "seconds": (spec.end_ms - spec.start_ms) // 1000,
        },
    )
    return row


def past_retention(db: Session, conversation_id: uuid.UUID, now: datetime | None = None) -> bool:
    created, days = db.execute(
        select(Conversation.created_at, Organization.retention_days)
        .join(Organization, Organization.id == Conversation.organization_id)
        .where(Conversation.id == conversation_id)
    ).one()
    return days is not None and created + timedelta(days=days) <= (now or datetime.now(UTC))


def purge(db: Session, storage: Storage, settings: Settings) -> int:
    """Excerpts past their meeting's retention, or no longer listed, go."""
    wanted = {(s.conversation_id, s.start_ms, s.end_ms) for s in specs(settings)}
    gone = 0
    for row in db.scalars(select(TestExcerpt)).all():
        if past_retention(db, row.conversation_id):
            why = "retention"
        elif (row.conversation_id, row.start_ms, row.end_ms) not in wanted:
            why = "not listed"
        else:
            continue
        storage.delete(row.storage_key)
        record(
            db,
            actor_id=None,
            action=AuditAction.DELETE,
            resource_type="test_excerpt",
            resource_id=row.id,
            details={"conversation_id": str(row.conversation_id), "reason": why},
        )
        db.delete(row)
        gone += 1
    if gone:
        logger.info("test excerpts deleted: %s", gone)
    return gone


def ensure(db: Session, queue: JobQueue, settings: Settings) -> int:
    """At start-up: a job for each listed excerpt that is not there yet."""
    queued = 0
    for spec in specs(settings):
        if db.get(Conversation, spec.conversation_id) is None:
            continue  # its meeting was deleted
        have = db.scalar(
            select(TestExcerpt.id).where(
                TestExcerpt.conversation_id == spec.conversation_id,
                TestExcerpt.start_ms == spec.start_ms,
                TestExcerpt.end_ms == spec.end_ms,
            )
        )
        payload = {
            "conversation_id": str(spec.conversation_id),
            "start_ms": spec.start_ms,
            "end_ms": spec.end_ms,
            "kind": spec.kind,
        }
        waiting = db.scalar(
            select(Job.id).where(
                Job.stage == STAGE,
                Job.status.in_((JobStatus.PENDING, JobStatus.RUNNING)),
                Job.payload.contains(payload),
            )
        )
        if have or waiting or past_retention(db, spec.conversation_id):
            continue
        queue.enqueue(STAGE, payload, session=db)
        queued += 1
    return queued
