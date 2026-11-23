"""Accountability views (plan 10.7): facts with sources, per action point and per
person. Only action points the caller may see; every read audited."""

import uuid
from datetime import date

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.accountability import assigned_to, facts
from smriti_backend.actions.models import ActionPoint
from smriti_backend.actions.service import load
from smriti_backend.actions.status import local_today
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.guardrails.output import scrub_text

router = APIRouter(prefix="/accountability", tags=["action points"])


class SourceOut(BaseModel):
    conversation_id: uuid.UUID
    conversation_title: str
    segment_ids: list[str]


class FactOut(BaseModel):
    text: str
    sources: list[SourceOut]


class ActionAccountabilityOut(BaseModel):
    action_point_id: uuid.UUID
    title: str
    status: str
    as_of: date
    facts: list[FactOut]


def _view(db: DbSession, point: ActionPoint) -> ActionAccountabilityOut:
    today = local_today()
    return ActionAccountabilityOut(
        action_point_id=point.id,
        title=scrub_text(point.title)[0],
        status=load(db, point).status.value,
        as_of=today,
        facts=[
            FactOut(
                text=scrub_text(f.text)[0],  # no PII leaves the app (6.4)
                sources=[SourceOut(**s.__dict__) for s in f.sources],
            )
            for f in facts(db, point, today)
        ],
    )


@router.get("/action-points/{point_id}", response_model=ActionAccountabilityOut)
def for_action_point(
    point_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> ActionAccountabilityOut:
    point = db.scalars(
        restrict_action_points(select(ActionPoint).where(ActionPoint.id == point_id), user)
    ).first()
    if point is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="action point not found")
    out = _view(db, point)
    record(db, actor_id=user.id, action=AuditAction.READ, resource_type="accountability",
           resource_id=point_id, request=request)  # fmt: skip
    db.commit()
    return out


@router.get("/people/{person_user_id}", response_model=list[ActionAccountabilityOut])
def for_person(
    person_user_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> list[ActionAccountabilityOut]:
    """The person's action points (as a confirmed assignee) that you may see."""
    ids = assigned_to(db, person_user_id)
    points = db.scalars(
        restrict_action_points(select(ActionPoint).where(ActionPoint.id.in_(ids)), user).order_by(
            ActionPoint.created_at.desc()
        )
    ).all()
    out = [_view(db, p) for p in points]
    record(db, actor_id=user.id, action=AuditAction.READ, resource_type="accountability",
           details={"person": str(person_user_id), "count": len(out)}, request=request)  # fmt: skip
    db.commit()
    return out
