"""Settings (plan 14.13): my profile and photo, my sign-in sessions, who my meetings are
shared with, a download of my data, and feedback. Everything is about the signed-in
person only (never an id from the request), and every read and change is audited.

    PUT    /me/profile                 display name
    GET    /me/photo                   my photo (404 without one)
    PUT    /me/photo                   PNG / JPEG / WebP, at most 256 KB (the web app crops
                                       and resizes any photo, HEIC included, to 512x512 first)
    DELETE /me/photo
    GET    /me/sessions                my signed-in devices
    POST   /me/sessions/{id}/sign-out  end one session at once
    POST   /me/sessions/sign-out-all   end every session (this one too)
    GET    /me/shares                  my meetings and who they are shared with
    GET    /me/export                  my meetings' transcripts and summaries, my action
                                       points, as one JSON file (redacted view; audited
                                       as an export)
    POST   /feedback                   a short message to my organization's admins
"""

import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update

from smriti_backend.access.models import ConversationAccess
from smriti_backend.access.query import restrict_to_accessible
from smriti_backend.actions.access import restrict_action_points
from smriti_backend.actions.models import ActionPoint, ActionPointAssignee
from smriti_backend.actions.router import action_point_outs
from smriti_backend.api.deps import AppSettings, AppStorage, DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.auth.models import RefreshToken, User
from smriti_backend.auth.tokens import InvalidTokenError, decode_access_token
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import scrub_text
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.pii.service import redacted_texts
from smriti_backend.speaker_id.labels import speakers_of
from smriti_backend.summaries.edits import edited_texts
from smriti_backend.summaries.models import (
    Summary,
    SummaryCitation,
    SummaryItem,
    shown_to_employees,
)

router = APIRouter(tags=["settings"])

PHOTO_MAX_BYTES = 256 * 1024
PHOTO_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
}
# The export holds at most this many meetings (newest first); the response says so.
EXPORT_MAX_MEETINGS = 500


# --- Profile -------------------------------------------------------------------


class ProfileIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)

    @field_validator("display_name")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("a name is needed")
        return value


class ProfileOut(BaseModel):
    display_name: str
    has_photo: bool
    # Changes with every new photo, so no screen keeps showing a cached old one (14.16).
    photo_version: str | None = None


def photo_version(avatar_key: str | None) -> str | None:
    """The photo's version: the unique part of its storage name."""
    return avatar_key.rsplit("photo-", 1)[-1] if avatar_key else None


# What a person sees when a photo is refused (14.16): plain words, shown in the app.
PHOTO_TOO_LARGE = (
    "Photo too large: at most 256 KB. Reload Smriti and choose the photo again;"
    " it will be resized for you."
)
PHOTO_UNSUPPORTED = "Unsupported format: choose a JPEG, PNG, WebP or HEIC photo."
PHOTO_HEIC = (
    "Unsupported format: HEIC photos are converted before upload. Choose the photo again "
    "in Smriti, or pick a JPEG instead."
)


@router.put("/me/profile", response_model=ProfileOut)
def save_profile(body: ProfileIn, user: CurrentUser, db: DbSession, request: Request) -> ProfileOut:
    before = user.display_name
    user.display_name = body.display_name
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="profile",
        resource_id=user.id,
        details={"display_name": {"from": before, "to": body.display_name}},
        request=request,
    )
    db.commit()
    return ProfileOut(
        display_name=user.display_name,
        has_photo=bool(user.avatar_key),
        photo_version=photo_version(user.avatar_key),
    )


def _is_heif(data: bytes) -> bool:
    return data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"hevc")


def _sniff(data: bytes) -> str | None:
    for content_type, signatures in PHOTO_SIGNATURES.items():
        if any(data.startswith(sig) for sig in signatures):
            if content_type == "image/webp" and data[8:12] != b"WEBP":
                continue
            return content_type
    return None


@router.get("/me/photo")
def my_photo(user: CurrentUser, storage: AppStorage) -> Response:
    if not user.avatar_key or not user.avatar_content_type:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no photo")
    with storage.open(user.avatar_key) as f:
        data = f.read()
    # The app asks for /me/photo?v=<photo_version>: a new photo is a new address, so
    # a cached copy of the old one is never shown (14.16).
    return Response(
        content=data,
        media_type=user.avatar_content_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


# PUT is what the app sends. POST does exactly the same (14.17): an app loaded before
# r0036 and still open (or restored from the browser's cache) sends POST, and must work.
@router.api_route("/me/photo", methods=["PUT", "POST"], response_model=ProfileOut)
def put_photo(
    file: Annotated[UploadFile, File()],
    user: CurrentUser,
    db: DbSession,
    storage: AppStorage,
    request: Request,
) -> ProfileOut:
    data = file.file.read(PHOTO_MAX_BYTES + 1)
    if len(data) > PHOTO_MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail=PHOTO_TOO_LARGE)
    content_type = _sniff(data)  # by content, never by the name or the browser's type
    if content_type is None:
        detail = PHOTO_HEIC if _is_heif(data) else PHOTO_UNSUPPORTED
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=detail)
    key = f"users/{user.id}/photo-{uuid.uuid4().hex}"
    storage.save(key, data)
    old = user.avatar_key
    user.avatar_key, user.avatar_content_type = key, content_type
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EDIT,
        resource_type="profile",
        resource_id=user.id,
        details={"photo": {"bytes": len(data), "type": content_type}},
        request=request,
    )
    db.commit()
    if old:
        storage.delete(old)
    return ProfileOut(
        display_name=user.display_name, has_photo=True, photo_version=photo_version(key)
    )


@router.delete("/me/photo", status_code=status.HTTP_204_NO_CONTENT)
def delete_photo(user: CurrentUser, db: DbSession, storage: AppStorage, request: Request) -> None:
    old = user.avatar_key
    user.avatar_key = user.avatar_content_type = None
    record(
        db,
        actor_id=user.id,
        action=AuditAction.DELETE,
        resource_type="profile",
        resource_id=user.id,
        details={"photo": "removed" if old else "none"},
        request=request,
    )
    db.commit()
    if old:
        storage.delete(old)


# --- Sessions ------------------------------------------------------------------


class SessionOut(BaseModel):
    id: uuid.UUID
    device: str | None
    started_at: datetime | None
    last_active_at: datetime
    ends_at: datetime
    current: bool


def _current_session(request: Request, settings: AppSettings) -> uuid.UUID | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    try:
        return decode_access_token(header[7:], settings.jwt_secret.get_secret_value()).session_id
    except InvalidTokenError:
        return None


def _live_tokens(db: DbSession, user: User) -> list[RefreshToken]:
    now = datetime.now(UTC)
    return list(
        db.scalars(
            select(RefreshToken)
            .where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.session_expires_at > now,
                RefreshToken.expires_at > now,
            )
            .order_by(RefreshToken.created_at.desc())
        )
    )


@router.get("/me/sessions", response_model=list[SessionOut])
def my_sessions(
    user: CurrentUser, db: DbSession, settings: AppSettings, request: Request
) -> list[SessionOut]:
    """One row per signed-in device: its newest unrevoked refresh token."""
    current = _current_session(request, settings)
    out: list[SessionOut] = []
    for t in _live_tokens(db, user):
        out.append(
            SessionOut(
                # Older sessions (before 14.13) have no session id: their token's id.
                id=t.session_id or t.id,
                device=t.user_agent,
                started_at=t.session_started_at,
                last_active_at=t.created_at,
                ends_at=t.session_expires_at,
                current=t.session_id is not None and t.session_id == current,
            )
        )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="session",
        resource_id=user.id,
        details={"count": len(out)},
        request=request,
    )
    db.commit()
    return out


@router.post("/me/sessions/{session_id}/sign-out", status_code=status.HTTP_204_NO_CONTENT)
def sign_out_session(
    session_id: uuid.UUID, user: CurrentUser, db: DbSession, request: Request
) -> None:
    result = db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
            (RefreshToken.session_id == session_id) | (RefreshToken.id == session_id),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    if not result.rowcount:  # type: ignore[attr-defined]
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="no such session")
    record(
        db,
        actor_id=user.id,
        action=AuditAction.DELETE,
        resource_type="session",
        resource_id=session_id,
        details={"sign_out": "one"},
        request=request,
    )
    db.commit()


@router.post("/me/sessions/sign-out-all", status_code=status.HTTP_204_NO_CONTENT)
def sign_out_everywhere(user: CurrentUser, db: DbSession, request: Request) -> None:
    """Every session ends at once, this one too (its access token stops working)."""
    result = db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.DELETE,
        resource_type="session",
        resource_id=user.id,
        details={"sign_out": "all", "tokens": result.rowcount},  # type: ignore[attr-defined]
        request=request,
    )
    db.commit()


# --- Sharing -------------------------------------------------------------------


class ShareWith(BaseModel):
    user_id: uuid.UUID
    name: str
    level: str
    since: datetime


class MeetingShares(BaseModel):
    conversation_id: uuid.UUID
    title: str
    created_at: datetime
    shared_with: list[ShareWith]


@router.get("/me/shares", response_model=list[MeetingShares])
def my_shares(user: CurrentUser, db: DbSession, request: Request) -> list[MeetingShares]:
    """The meetings I own that anyone else can open, and who (newest meeting first)."""
    rows = db.execute(
        select(Conversation, ConversationAccess, User)
        .join(ConversationAccess, ConversationAccess.conversation_id == Conversation.id)
        .join(User, User.id == ConversationAccess.user_id)
        .where(Conversation.owner_id == user.id, ConversationAccess.user_id != user.id)
        .order_by(Conversation.created_at.desc(), User.display_name)
    ).all()
    by_meeting: dict[uuid.UUID, MeetingShares] = {}
    for conversation, grant, person in rows:
        entry = by_meeting.setdefault(
            conversation.id,
            MeetingShares(
                conversation_id=conversation.id,
                title=conversation.title,
                created_at=conversation.created_at,
                shared_with=[],
            ),
        )
        entry.shared_with.append(
            ShareWith(
                user_id=person.id,
                name=person.display_name or person.username,
                level=str(grant.level.value if hasattr(grant.level, "value") else grant.level),
                since=grant.created_at,
            )
        )
    out = list(by_meeting.values())
    record(
        db,
        actor_id=user.id,
        action=AuditAction.READ,
        resource_type="sharing",
        resource_id=user.id,
        details={"meetings": len(out), "grants": len(rows)},
        request=request,
    )
    db.commit()
    return out


# --- Download my data ----------------------------------------------------------


def _transcripts(db: DbSession, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, list]:
    segments = list(
        db.scalars(
            restrict_to_accessible(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.conversation_id.in_(ids),
                    TranscriptSegment.transcript_id.in_(current_transcript_ids()),
                )
                .order_by(TranscriptSegment.start_ms, TranscriptSegment.source),
                user,
                TranscriptSegment.conversation_id,
            )
        )
    )
    texts = redacted_texts(db, segments)  # the redacted view, as everywhere text leaves
    speakers = speakers_of(db, segments)
    out: dict[uuid.UUID, list] = defaultdict(list)
    for s in segments:
        label, name = speakers[s.id]
        out[s.conversation_id].append(
            {
                "id": str(s.id),
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "track": s.source,
                "speaker": name or label,
                "text": texts.get(s.id, ""),
            }
        )
    return out


def _summaries(db: DbSession, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, list]:
    items = list(
        db.scalars(
            restrict_to_accessible(
                select(SummaryItem)
                .join(Summary, Summary.id == SummaryItem.summary_id)
                .where(
                    Summary.conversation_id.in_(ids),
                    Summary.transcript_id.in_(current_transcript_ids()),
                    Summary.replaced_at.is_(None),
                    shown_to_employees(),
                )
                .order_by(SummaryItem.position),
                user,
                SummaryItem.conversation_id,
            )
        )
    )
    cites: dict[uuid.UUID, list[str]] = defaultdict(list)
    if items:
        for item_id, segment_id in db.execute(
            select(SummaryCitation.item_id, SummaryCitation.segment_id)
            .where(SummaryCitation.item_id.in_([i.id for i in items]))
            .order_by(SummaryCitation.item_id, SummaryCitation.position)
        ):
            cites[item_id].append(str(segment_id))
    corrected = edited_texts(db, [i.id for i in items])
    out: dict[uuid.UUID, list] = defaultdict(list)
    for i in items:
        out[i.conversation_id].append(
            {
                "kind": str(i.kind.value if hasattr(i.kind, "value") else i.kind),
                "text": scrub_text(corrected.get(i.id, i.text))[0],
                "owner": scrub_text(i.owner)[0] if i.owner else None,
                "due": scrub_text(i.due)[0] if i.due else None,
                "verdict": i.verdict,
                "cites": cites[i.id],
            }
        )
    return out


@router.get("/me/export")
def export_my_data(user: CurrentUser, db: DbSession, request: Request) -> Response:
    meetings = list(
        db.scalars(
            restrict_to_accessible(
                select(Conversation)
                .where(Conversation.owner_id == user.id)
                .order_by(Conversation.created_at.desc())
                .limit(EXPORT_MAX_MEETINGS + 1),
                user,
                Conversation.id,
            )
        )
    )
    truncated = len(meetings) > EXPORT_MAX_MEETINGS
    meetings = meetings[:EXPORT_MAX_MEETINGS]
    ids = [m.id for m in meetings]
    transcripts = _transcripts(db, user, ids)
    summaries = _summaries(db, user, ids)
    mine = select(ActionPointAssignee.action_point_id).where(ActionPointAssignee.user_id == user.id)
    points = list(
        db.scalars(
            restrict_action_points(
                select(ActionPoint).where(ActionPoint.id.in_(mine)), user
            ).order_by(ActionPoint.created_at.desc())
        )
    )
    action_points = [
        json.loads(o.model_dump_json(exclude={"can_edit"}))
        for o in action_point_outs(db, user, points)
    ]
    body: dict[str, Any] = {
        "exported_at": datetime.now(UTC).isoformat(),
        "format": "smriti-my-data/1",
        "note": (
            "Transcripts are the redacted view (Aadhaar, PAN, card, account and phone numbers"
            " hidden). Summary points the evaluator found unsupported are left out."
        ),
        "me": {"username": user.username, "display_name": user.display_name, "email": user.email},
        "meetings_truncated_at": EXPORT_MAX_MEETINGS if truncated else None,
        "meetings": [
            {
                "id": str(m.id),
                "title": m.title,
                "created_at": m.created_at.isoformat(),
                "meeting_type": str(m.meeting_type.value),
                "transcript": transcripts.get(m.id, []),
                "summary": summaries.get(m.id, []),
            }
            for m in meetings
        ],
        "action_points": action_points,
    }
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EXPORT,
        resource_type="my_data",
        resource_id=user.id,
        details={
            "meetings": len(meetings),
            "lines": sum(len(v) for v in transcripts.values()),
            "summary_items": sum(len(v) for v in summaries.values()),
            "action_points": len(action_points),
        },
        request=request,
    )
    db.commit()
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    return Response(
        content=json.dumps(body, ensure_ascii=False, indent=1),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="smriti-my-data-{stamp}.json"',
            "Cache-Control": "no-store",
        },
    )


# --- Feedback ------------------------------------------------------------------


class FeedbackIn(BaseModel):
    message: str = Field(min_length=3, max_length=2000)
    page: str | None = Field(default=None, max_length=200)


@router.post("/feedback", status_code=status.HTTP_202_ACCEPTED)
def send_feedback(
    body: FeedbackIn, user: CurrentUser, db: DbSession, request: Request
) -> dict[str, int]:
    """The message goes to my organization's admins as an in-app notification."""
    sent = notify_admins(
        db,
        "feedback",
        {
            "from": user.display_name or user.username,
            "from_user_id": str(user.id),
            "message": body.message.strip(),
            "page": body.page,
        },
        organization_id=user.organization_id,
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.CREATE,
        resource_type="feedback",
        details={"chars": len(body.message), "admins": sent},
        request=request,
    )
    db.commit()
    return {"admins": sent}
