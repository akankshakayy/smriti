"""Download and share a meeting (plan 14.22). Anyone who can open the meeting; no
access = 404 as everywhere. Every download and copy is audited as an `export`
(what, format, options; never text).

- `GET /conversations/{id}/download?what=summary|transcript&format=pdf|docx|txt`
  (+ for the transcript `script=original|roman|english`, `timestamps`, `speakers`).
- `GET /conversations/{id}/email-text`: subject and body for "Copy as email".
"""

import re
import unicodedata
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel

from smriti_backend.access.dependencies import ViewableConversation
from smriti_backend.api.deps import DbSession
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.dependencies import CurrentUser
from smriti_backend.exports import content, render
from smriti_backend.settings import get_settings

router = APIRouter(tags=["exports"])

MEDIA = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain; charset=utf-8",
}


def filename(title: str, when: str, what: str, ext: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_title).strip("-")[:60] or "meeting"
    day = when.split(",")[0].replace(" ", "-")
    return f"{slug}-{day}-{what}.{ext}"


@router.get("/conversations/{conversation_id}/download")
def download(
    conversation: ViewableConversation,
    user: CurrentUser,
    db: DbSession,
    request: Request,
    what: Literal["summary", "transcript"] = "summary",
    format: Literal["pdf", "docx", "txt"] = "pdf",  # noqa: A002 - the query name
    script: Literal["original", "roman", "english"] = "original",
    timestamps: bool = True,
    speakers: bool = True,
) -> Response:
    settings = get_settings()
    if what == "summary" and format == "txt":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Summary: PDF or Word.")
    try:
        doc = (
            content.meeting_doc(db, user, conversation, settings)
            if what == "summary"
            else content.transcript_doc(db, conversation, settings, script, timestamps, speakers)
        )
    except content.EnglishNotReady as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="The English translation isn't made yet: ask for it on the transcript first.",
        ) from exc
    body = (
        render.to_pdf(doc)
        if format == "pdf"
        else render.to_docx(doc)
        if format == "docx"
        else content.as_text(doc).encode()
    )
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EXPORT,
        resource_type="meeting_download",
        resource_id=conversation.id,
        details={
            "what": what,
            "format": format,
            **(
                {"script": script, "timestamps": timestamps, "speakers": speakers}
                if what == "transcript"
                else {"items": sum(len(e) for _, e in doc.sections)}
            ),
            "bytes": len(body),
        },
        request=request,
    )
    db.commit()
    name = filename(conversation.title, doc.when, what, format)
    return Response(
        body,
        media_type=MEDIA[format],
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}"
            ),
            "Cache-Control": "no-store",
        },
    )


class EmailText(BaseModel):
    subject: str
    text: str


@router.get("/conversations/{conversation_id}/email-text", response_model=EmailText)
def email_text(
    conversation: ViewableConversation, user: CurrentUser, db: DbSession, request: Request
) -> EmailText:
    doc = content.meeting_doc(db, user, conversation, get_settings())
    subject, text = content.as_email(doc)
    record(
        db,
        actor_id=user.id,
        action=AuditAction.EXPORT,
        resource_type="meeting_download",
        resource_id=conversation.id,
        details={"what": "email_text", "items": sum(len(e) for _, e in doc.sections)},
        request=request,
    )
    db.commit()
    return EmailText(subject=subject, text=text)
