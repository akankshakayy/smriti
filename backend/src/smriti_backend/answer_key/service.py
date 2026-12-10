"""Answer keys (plan 10.54-10.57): the draft from the current transcript, validation,
saving versions, time-range file import, and the reference the evals read.

A line's speaker is one of:
- person: a Smriti user of the meeting's organization (`user_id`); enrolled when they
  have a voiceprint;
- guest: "Guest N", numbered within this meeting only (never a user, never a voice);
- overlap: two or more people at once (scored as overlap, never as one person);
- unsure: left out of scoring;
- none: not labelled yet (a labelled stretch should have none).
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.answer_key.models import AnswerKeyVersion
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    TrackSource,
    Transcript,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids

MAX_LINES = 20000
MAX_TEXT = 5000
MAX_RANGES = 500
MIC_LABEL = "Me"

Kind = Literal["person", "guest", "overlap", "unsure", "none"]


class KeySpeaker(BaseModel):
    kind: Kind = "none"
    user_id: uuid.UUID | None = None
    guest: int | None = Field(default=None, ge=1, le=10000)

    @model_validator(mode="after")
    def _shape(self) -> KeySpeaker:
        if self.kind == "person" and self.user_id is None:
            raise ValueError("a person needs a user_id")
        if self.kind == "guest" and self.guest is None:
            raise ValueError("a guest needs a number")
        if self.kind != "person":
            self.user_id = None
        if self.kind != "guest":
            self.guest = None
        return self


class KeyLine(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    source: TrackSource
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    speaker: KeySpeaker = Field(default_factory=KeySpeaker)
    text: str = Field(default="", max_length=MAX_TEXT)

    @model_validator(mode="after")
    def _order(self) -> KeyLine:
        if self.end_ms <= self.start_ms:
            raise ValueError("a line must end after it starts")
        return self


class KeyIn(BaseModel):
    lines: list[KeyLine] = Field(max_length=MAX_LINES)
    labelled: list[tuple[int, int]] = Field(default_factory=list, max_length=MAX_RANGES)
    # The version this edit started from (None: the first version). A newer saved
    # version means someone else saved meanwhile: 409, nothing overwritten.
    base_number: int | None = None


class KeyError_(ValueError):
    """A key that cannot be saved (a person outside the organization, ...)."""


@dataclass(frozen=True)
class Person:
    user_id: uuid.UUID
    name: str
    enrolled: bool
    in_meeting: bool


def latest(db: Session, conversation_id: uuid.UUID) -> AnswerKeyVersion | None:
    return db.scalars(
        select(AnswerKeyVersion)
        .where(AnswerKeyVersion.conversation_id == conversation_id)
        .order_by(AnswerKeyVersion.number.desc())
        .limit(1)
    ).first()


def merge_ranges(ranges: Iterable[Sequence[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for s, e in sorted((int(a), int(b)) for a, b in ranges if int(b) > int(a)):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def people(db: Session, conversation: Conversation) -> list[Person]:
    """Everyone who can be picked: active users of the meeting's organization, those
    already used in this meeting (confirmed names, the latest key) first."""
    from smriti_backend.speaker_id.models import VoiceProfile

    used: set[uuid.UUID] = set(
        u
        for u in db.scalars(
            select(SpeakerName.user_id).where(
                SpeakerName.conversation_id == conversation.id, SpeakerName.user_id.is_not(None)
            )
        )
        if u
    )
    key = latest(db, conversation.id)
    if key is not None:
        used |= {
            uuid.UUID(str(x["speaker"]["user_id"]))
            for x in key.lines
            if x.get("speaker", {}).get("kind") == "person" and x["speaker"].get("user_id")
        }
    used.add(conversation.owner_id)
    voiced = set(db.scalars(select(VoiceProfile.user_id)))
    users = db.scalars(
        select(User).where(
            User.organization_id == conversation.organization_id, User.is_active.is_(True)
        )
    ).all()
    out = [
        Person(u.id, u.display_name or u.username, u.id in voiced, u.id in used) for u in users
    ]
    return sorted(out, key=lambda p: (not p.in_meeting, p.name.lower()))


def draft(db: Session, conversation: Conversation) -> list[dict[str, Any]]:
    """A first draft from the current transcript: each line with its current speaker
    when people decided it (a confirmed person, a Not enrolled speaker as a guest),
    else "none". Never a suggestion: nothing is labelled that a person did not say."""
    from smriti_backend.conversations.corrections import corrected_texts
    from smriti_backend.speaker_id.labels import effective_labels, naming_states
    from smriti_backend.speaker_id.models import SpeakerEditKind

    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation.id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()
    if base is None:
        return []
    segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == base.id)
            .order_by(TranscriptSegment.start_ms, TranscriptSegment.source)
        )
    )
    labels = effective_labels(db, segments)
    states = naming_states(db, base.id)
    names = {
        n.speaker_label: n
        for n in db.scalars(
            select(SpeakerName).where(SpeakerName.conversation_id == conversation.id)
        )
    }
    fixed = corrected_texts(db, [s.id for s in segments])
    guests: dict[str, int] = {}
    out = []
    for s in segments:
        if s.source is None:
            continue
        label = labels.get(s.id)
        speaker: dict[str, Any] = {"kind": "none"}
        named = names.get(label or "")
        if label == MIC_LABEL:
            speaker = {"kind": "person", "user_id": str(conversation.owner_id)}
        elif label and states.get(label) == SpeakerEditKind.NOT_ENROLLED:
            speaker = {"kind": "guest", "guest": guests.setdefault(label, len(guests) + 1)}
        elif named is not None and named.user_id is not None:
            speaker = {"kind": "person", "user_id": str(named.user_id)}
        elif named is not None:
            speaker = {"kind": "guest", "guest": guests.setdefault(label or "", len(guests) + 1)}
        out.append(
            {
                "id": str(s.id),
                "source": s.source.value,
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "speaker": speaker,
                "text": fixed.get(s.id, s.text),
                "was": label,  # the current speaker label (shown as a hint only)
            }
        )
    return out


def check(db: Session, conversation: Conversation, key: KeyIn) -> list[dict[str, Any]]:
    """Validated lines as stored (persons must be in the meeting's organization)."""
    ids = {x.speaker.user_id for x in key.lines if x.speaker.user_id}
    if ids:
        found = set(
            db.scalars(
                select(User.id).where(
                    User.id.in_(ids), User.organization_id == conversation.organization_id
                )
            )
        )
        if ids - found:
            raise KeyError_("a person is not in this meeting's organization")
    seen: set[str] = set()
    out = []
    for x in sorted(key.lines, key=lambda y: (y.start_ms, y.source.value, y.end_ms)):
        if x.id in seen:
            raise KeyError_("two lines have the same id")
        seen.add(x.id)
        out.append(
            {
                "id": x.id,
                "source": x.source.value,
                "start_ms": x.start_ms,
                "end_ms": x.end_ms,
                "speaker": x.speaker.model_dump(mode="json", exclude_none=True),
                "text": x.text,
            }
        )
    return out


class StaleBase(Exception):
    def __init__(self, newest: int) -> None:
        self.newest = newest


def save(
    db: Session,
    conversation: Conversation,
    key: KeyIn,
    user: User,
    source: str = "editor",
) -> AnswerKeyVersion:
    lines = check(db, conversation, key)
    db.execute(
        select(Conversation.id).where(Conversation.id == conversation.id).with_for_update()
    )
    newest = db.scalar(
        select(func.max(AnswerKeyVersion.number)).where(
            AnswerKeyVersion.conversation_id == conversation.id
        )
    )
    if source == "editor" and (newest or None) != key.base_number:
        raise StaleBase(newest or 0)
    version = AnswerKeyVersion(
        conversation_id=conversation.id,
        number=(newest or 0) + 1,
        source=source,
        lines=lines,
        labelled=merge_ranges(key.labelled),
        created_by=user.id,
    )
    db.add(version)
    db.flush()
    return version


def counts(lines: Sequence[dict[str, Any]], labelled: Sequence[Sequence[int]]) -> dict[str, Any]:
    """Numbers only (for the audit log and the versions list)."""
    kinds: dict[str, int] = {}
    for x in lines:
        k = x.get("speaker", {}).get("kind", "none")
        kinds[k] = kinds.get(k, 0) + 1
    return {
        "lines": len(lines),
        "kinds": kinds,
        "people": len({x["speaker"]["user_id"] for x in lines if x["speaker"].get("user_id")}),
        "guests": len({x["speaker"]["guest"] for x in lines if x["speaker"].get("guest")}),
        "labelled_seconds": round(sum(e - s for s, e in labelled) / 1000, 1),
    }


# --- time-range files ------------------------------------------------------------------

_TIME = re.compile(r"^(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)$")
OVERLAP_WORDS = {"overlap", "overlapping", "crosstalk"}
UNSURE_WORDS = {"unsure", "unknown", "?"}
GUEST_RE = re.compile(r"^guest\s*(\d+)$", re.I)


def parse_time(value: str) -> int:
    """'83.5', '1:23.5' or '0:01:23.5' as milliseconds."""
    m = _TIME.match(value.strip())
    if not m:
        raise KeyError_(f"not a time: {value[:20]!r}")
    a, b, c = m.groups()
    parts = [float(x) for x in (a, b) if x is not None] + [float(c)]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return int(round(seconds * 1000))


def parse_file(
    db: Session, conversation: Conversation, data: bytes, default_source: TrackSource
) -> KeyIn:
    """Rows of `start, end, person[, source]` (comma, tab or semicolon; a header row
    is skipped). A person is matched to a user of the organization by display name,
    username or e-mail (ignoring case); 'Guest 3' is guest 3; any other name becomes a
    guest numbered by first appearance; 'overlap' and 'unsure' as such. The whole
    file's span is marked labelled."""
    text = data.decode("utf-8-sig", errors="replace")
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        dialect = csv.excel
    users = db.scalars(
        select(User).where(User.organization_id == conversation.organization_id)
    ).all()
    by_name: dict[str, uuid.UUID] = {}
    for u in users:
        for n in (u.display_name, u.username, u.email):
            if n:
                by_name.setdefault(n.strip().lower(), u.id)
    guests: dict[str, int] = {}
    rows = list(csv.reader(io.StringIO(text), dialect))
    # "Guest N" numbers the file uses itself are never given to another name.
    used_numbers = {
        int(g.group(1))
        for row in rows
        if len(row) >= 3 and (g := GUEST_RE.match(row[2].strip())) is not None
    }
    lines: list[KeyLine] = []
    for i, row in enumerate(rows):
        cells = [c.strip() for c in row]
        if not cells or not any(cells):
            continue
        if len(cells) < 3:
            raise KeyError_(f"row {i + 1}: needs start, end and person")
        try:
            start, end = parse_time(cells[0]), parse_time(cells[1])
        except KeyError_:
            if i == 0:
                continue  # a header row
            raise
        if end <= start:
            raise KeyError_(f"row {i + 1}: ends before it starts")
        who = cells[2]
        low = who.lower()
        if low in OVERLAP_WORDS:
            speaker = KeySpeaker(kind="overlap")
        elif low in UNSURE_WORDS:
            speaker = KeySpeaker(kind="unsure")
        elif (g := GUEST_RE.match(who)) is not None:
            speaker = KeySpeaker(kind="guest", guest=int(g.group(1)))
        elif low in by_name:
            speaker = KeySpeaker(kind="person", user_id=by_name[low])
        else:
            if low not in guests:
                n = 1
                while n in used_numbers or n in guests.values():
                    n += 1
                guests[low] = n
            speaker = KeySpeaker(kind="guest", guest=guests[low])
        source = default_source
        if len(cells) > 3 and cells[3]:
            try:
                source = TrackSource(cells[3].lower())
            except ValueError as exc:
                raise KeyError_(f"row {i + 1}: source must be mic or system") from exc
        lines.append(
            KeyLine(id=f"f{i}", source=source, start_ms=start, end_ms=end, speaker=speaker)
        )
        if len(lines) > MAX_LINES:
            raise KeyError_("too many rows")
    if not lines:
        raise KeyError_("no rows")
    span = (min(x.start_ms for x in lines), max(x.end_ms for x in lines))
    return KeyIn(lines=lines, labelled=[span])
