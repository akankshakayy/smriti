"""Why a meeting's processing failed, in plain words, and telling people about it (10.78).

On 29-Dec a meeting failed twice in the evening and its owner found out the next morning:
the worker was only "down" for a minute each time (no outage notice), and a stage that had
used up its attempts told nobody. Reasons are codes: no error text or title is stored in a
notification."""

from sqlalchemy.orm import Session

from smriti_backend.jobs.models import Job
from smriti_backend.pipeline.status import JOB_STAGES, stage_of

KIND = "meeting_failed"
REASONS = {
    "worker_stopped": "The program doing this step stopped in the middle, every time it was tried.",
    "time_limit": "This step took longer than it is allowed to, so it was stopped.",
    "separation_crashed": "The speaker separation could not handle a part of this recording.",
    "audio_unreadable": "The recording could not be read as sound.",
    "ai_unavailable": "The AI service that writes this did not answer.",
    "other": "An unexpected error stopped this step.",
}
# Part of the stored error -> reason; the first match counts.
_SIGNS = (
    ("DiarizationCrashedError", "separation_crashed"),
    ("StageTimeLimitError", "time_limit"),
    ("UnreadableAudioError", "audio_unreadable"),
    ("InvalidDataError", "audio_unreadable"),
    ("LLMError", "ai_unavailable"),
    ("RelayUnavailableError", "ai_unavailable"),
    ("lease expired", "worker_stopped"),
    ("job process exited", "worker_stopped"),
)


def reason_of(error: str | None) -> str:
    return next((code for sign, code in _SIGNS if sign in (error or "")), "other")


def notify_failed(db: Session, job: Job) -> None:
    """One `meeting_failed` notice to the meeting's owner and each admin of its
    organization, in the caller's transaction."""
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.notifications.admins import notify_admins
    from smriti_backend.notifications.models import Notification
    from smriti_backend.settings import get_settings

    if job.stage not in JOB_STAGES or job.conversation_id is None:
        return
    if job.stage == "transcribe_indic" and get_settings().asr_fallback_mode == "auto":
        return  # another recognizer takes over (its own notice)
    meeting = db.get(Conversation, job.conversation_id)
    if meeting is None:
        return
    payload = {
        "stage": stage_of(job.stage),
        "reason": reason_of(job.last_error),
        "attempts": job.attempts,
        "job_id": str(job.id),
    }
    notify_admins(db, KIND, payload, conversation_id=meeting.id)
    db.flush()
    if meeting.owner_id not in _told(db, job):
        db.add(
            Notification(
                user_id=meeting.owner_id, kind=KIND, conversation_id=meeting.id, payload=payload
            )
        )


def _told(db: Session, job: Job) -> list:
    from sqlalchemy import select

    from smriti_backend.notifications.models import Notification

    return list(
        db.scalars(
            select(Notification.user_id).where(
                Notification.kind == KIND, Notification.payload["job_id"].astext == str(job.id)
            )
        )
    )
