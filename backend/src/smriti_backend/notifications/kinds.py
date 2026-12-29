"""Which notifications a person may turn off (plan 14.13).

Notices about safety and access (a break-glass read of my meeting, a deletion request,
a rejected provider key) are always delivered; everything else can be muted in
Settings. A muted notification is still stored (and audited where it is created),
only not shown or counted.
"""

from sqlalchemy import ColumnElement, true
from sqlalchemy.orm import Session

from smriti_backend.notifications.models import Notification

# kind -> what the person sees in Settings, and who may get it.
MUTABLE: dict[str, tuple[str, str]] = {
    "assignment_changed": (
        "An action point is assigned to me, or its assignee changes",
        "everyone",
    ),
    "dependency_update": ("Something my work waits on is done or overdue", "everyone"),
    "confirm_speakers": ("Speakers to confirm in my meetings", "everyone"),
    "speakers_to_confirm": ("After a meeting: who is each speaker?", "everyone"),
    "speaker_version_ready": ("New speaker names ready to check in my meetings", "everyone"),
    "invite_to_enroll": ("An invitation to record my voice", "everyone"),
    "voice_enroll_reminder": ("Reminders to record my voice", "everyone"),
    "asr_fallback": ("Transcription fell back to another recognizer", "admins"),
    "voice_enrollment": ("Someone recorded or re-recorded their voice", "admins"),
    "voice_enrollment_digest": ("Daily voice enrollment summary", "admins"),
    "enroll_invite_suggested": (
        "Someone named in several meetings has no voiceprint (suggest inviting them)",
        "admins",
    ),
    "feedback": ("Feedback sent from Settings", "admins"),
    "meeting_email_sent": ("My approved meetings were e-mailed", "everyone"),
}


def muted_kinds(db: Session, user_id: object) -> list[str]:
    from smriti_backend.home.models import UserPreferences

    row = db.get(UserPreferences, user_id)
    return [k for k in (row.muted_notifications if row else []) if k in MUTABLE]


def shown(db: Session, user_id: object) -> ColumnElement[bool]:
    """SQL condition: the notifications this person has not turned off."""
    muted = muted_kinds(db, user_id)
    return Notification.kind.not_in(muted) if muted else true()
