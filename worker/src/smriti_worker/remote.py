"""The app side of the Indic worker (provider `indic_worker`, 10.17).

`delegate`: called by the `transcribe` stage. When `indic_worker` comes first in the
chain, the meeting belongs to the operator organization (the Indic-Transcribe licence
allows Eko's own use only) and a worker of that organization is alive, it queues the
remote `transcribe_indic` job and the local job ends there. With ASR_FALLBACK_MODE=wait
(the default, 10.61) it is queued even while the worker is down: the meeting waits
for it and its page says so and offers another model now (no silent fallback).
Otherwise indic_worker is recorded as skipped with its reason and the rest of the
chain runs here.
`indic_worker` later in a chain is never used locally (it is not a local recognizer).
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs import JobQueue
from smriti_backend.orgs.config import operator
from smriti_backend.remote_asr.service import PROVIDER, queue_remote, worker_alive
from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)


@dataclass
class Plan:
    delegated: bool
    # The providers to run here (indic_worker removed), and what was skipped why.
    local: list[str]
    attempts: list[dict[str, str]] = field(default_factory=list)


def delegate(
    sessions: sessionmaker[Session],
    queue: JobQueue,
    settings: Settings,
    conversation_id: uuid.UUID,
    names: list[str],
    replaces: uuid.UUID | None,
    parts: list[int] | None = None,
    base: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> Plan:
    local = [n for n in names if n != PROVIDER]
    if not names or names[0] != PROVIDER:
        return Plan(False, local)
    with sessions.begin() as db:
        meeting = db.get(Conversation, conversation_id)
        if meeting is None:
            return Plan(False, local)
        if meeting.organization_id != operator(db).id:
            reason = "not_licensed"  # self-hosting for Eko's own use only
        elif (
            not worker_alive(db, meeting.organization_id, settings)
            and settings.asr_fallback_mode == "auto"
        ):
            reason = "worker_down"
        else:
            job_id = queue_remote(
                db,
                queue,
                conversation_id,
                replaces,
                local,
                settings,
                parts=parts,
                base=base,
                run_id=run_id,
            )
            record(
                db,
                actor_id=None,
                action=AuditAction.CREATE,
                resource_type="job",
                resource_id=job_id,
                details={
                    "conversation_id": str(conversation_id),
                    "stage": "transcribe_indic",
                    "fallbacks": local,
                    "parts": parts or [0],
                },
            )
            logger.info(
                "conversation %s: transcription handed to the Indic worker", conversation_id
            )
            return Plan(True, local)
    logger.warning("conversation %s: indic_worker skipped (%s)", conversation_id, reason)
    return Plan(False, local, [{"provider": PROVIDER, "outcome": "unavailable", "reason": reason}])
