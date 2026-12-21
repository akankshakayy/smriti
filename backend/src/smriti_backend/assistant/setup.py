"""Guided setup for a new organization (plan 11.10): the steps, which are done, and
what the assistant can do for each. Counts only, the admin's own organization only;
every change itself is a confirmed tool call (admin changes through a second admin).
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import Role, User
from smriti_backend.context.models import GlossaryTerm, Person
from smriti_backend.conversations.models import Conversation
from smriti_backend.orgs.models import Organization
from smriti_backend.speaker_id.models import VoiceProfile


def _count(db: Session, stmt: Any) -> int:  # noqa: ANN401
    return int(db.scalar(stmt) or 0)


def checklist(db: Session, admin: User) -> list[dict[str, Any]]:
    org_id = admin.organization_id
    org = db.get(Organization, org_id)
    members = _count(
        db,
        select(func.count()).where(User.organization_id == org_id, User.is_active.is_(True)),
    )
    admins = _count(
        db,
        select(func.count()).where(
            User.organization_id == org_id, User.is_active.is_(True), User.role == Role.ADMIN
        ),
    )
    enrolled = _count(
        db,
        select(func.count(func.distinct(VoiceProfile.user_id))).where(
            VoiceProfile.organization_id == org_id
        ),
    )
    terms = _count(db, select(func.count()).where(GlossaryTerm.organization_id == org_id))
    people = _count(db, select(func.count()).where(Person.organization_id == org_id))
    meetings = _count(db, select(func.count()).where(Conversation.organization_id == org_id))
    return [
        {
            "step": "details",
            "title": "Organization name and summary language",
            "done": bool(org and org.brand_name),
            "link": "/admin/organization",
            "assistant_can": "update_organization",
        },
        {
            "step": "people",
            "title": "Invite colleagues",
            "done": members > 1,
            "detail": f"{members} active",
            "link": "/admin/users",
            "assistant_can": "invite_member",
        },
        {
            "step": "second_admin",
            "title": "A second admin (needed to approve admin changes)",
            "done": admins >= 2,
            "detail": f"{admins} admin(s)",
            "link": "/admin/users",
            "assistant_can": "set_member_role",
        },
        {
            "step": "glossary",
            "title": "Glossary and people directory (spellings of names and terms)",
            "done": terms > 0 and people > 0,
            "detail": f"{terms} terms, {people} people",
            "link": "/settings/admin",
            "assistant_can": None,
        },
        {
            "step": "voice",
            "title": "Colleagues enroll their voices (so speakers get names)",
            "done": members > 0 and enrolled * 2 >= members,
            "detail": f"{enrolled} of {members} enrolled",
            "link": "/admin/voice-enrollment",
            "assistant_can": "remind_voice_enrollment",
        },
        {
            "step": "first_meeting",
            "title": "Record or upload the first meeting",
            "done": meetings > 0,
            "detail": f"{meetings} meeting(s)",
            "link": "/conversations",
            "assistant_can": "start_recording",
        },
    ]
