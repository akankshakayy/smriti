"""The answer key for voice matching (plan 10.43): who each speaker of a meeting
really is, as people labelled it in the speaker editor.

Per current speaker label (corrected moves and merges applied; "Me" left out):
- ENROLLED (user id): confirmed as a Smriti user who has a voiceprint;
- NOT_ENROLLED: marked "Not enrolled", or confirmed as a typed name or as a user
  without a voiceprint (a real person nobody could have been matched with);
- UNKNOWN: marked unknown (nobody knows: not part of the key);
- UNLABELLED: nothing said yet.

A meeting is LABELLED when every speaker is ENROLLED or NOT_ENROLLED. Numbers and user
ids only leave this module; no names, no text.
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.conversations.models import SpeakerName, Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.speaker_id.labels import effective_labels, naming_states
from smriti_backend.speaker_id.models import SpeakerEditKind, VoiceProfile

MIC_LABEL = "Me"


class Truth(StrEnum):
    ENROLLED = "enrolled"
    NOT_ENROLLED = "not_enrolled"
    UNKNOWN = "unknown"
    UNLABELLED = "unlabelled"


@dataclass(frozen=True)
class KeyEntry:
    label: str
    truth: Truth
    user_id: uuid.UUID | None
    seconds: float
    lines: int


@dataclass(frozen=True)
class MeetingKey:
    conversation_id: uuid.UUID
    base_id: uuid.UUID
    entries: list[KeyEntry]
    # {line id: the person it belongs to}: "u:<user id>" for an enrolled person,
    # "n:<label>" for a not-enrolled one (each such label is its own person), None
    # when unknown/unlabelled.
    person_of_line: dict[uuid.UUID, str | None]

    @property
    def labelled(self) -> bool:
        return bool(self.entries) and all(
            e.truth in (Truth.ENROLLED, Truth.NOT_ENROLLED) for e in self.entries
        )

    @property
    def people(self) -> int:
        """Distinct people in the key (two labels of one enrolled person count once)."""
        return len({p for p in self.person_of_line.values() if p})

    def counts(self) -> dict[str, float | int | bool]:
        by = {t: [e for e in self.entries if e.truth == t] for t in Truth}
        total = sum(e.seconds for e in self.entries) or 0.0
        known = (Truth.ENROLLED, Truth.NOT_ENROLLED)
        keyed = sum(e.seconds for e in self.entries if e.truth in known)
        return {
            "speakers": len(self.entries),
            "enrolled": len(by[Truth.ENROLLED]),
            "enrolled_people": len({e.user_id for e in by[Truth.ENROLLED]}),
            "not_enrolled": len(by[Truth.NOT_ENROLLED]),
            "unknown": len(by[Truth.UNKNOWN]),
            "unlabelled": len(by[Truth.UNLABELLED]),
            "people": self.people,
            "labelled": self.labelled,
            "speech_seconds": round(total, 1),
            "labelled_speech_share": round(keyed / total, 3) if total else 0.0,
        }


def meeting_key(db: Session, conversation_id: uuid.UUID) -> MeetingKey | None:
    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()
    if base is None:
        return None
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
    )
    labels = effective_labels(db, segments)
    states = naming_states(db, base.id)
    names = {
        n.speaker_label: n
        for n in db.scalars(
            select(SpeakerName).where(SpeakerName.conversation_id == conversation_id)
        )
    }
    voiced = set(
        db.scalars(
            select(VoiceProfile.user_id).where(
                VoiceProfile.user_id.in_([n.user_id for n in names.values() if n.user_id])
            )
        )
    )
    seconds: dict[str, float] = {}
    lines: dict[str, int] = {}
    for s in segments:
        lb = labels.get(s.id)
        if lb and lb != MIC_LABEL:
            seconds[lb] = seconds.get(lb, 0.0) + (s.end_ms - s.start_ms) / 1000
            lines[lb] = lines.get(lb, 0) + 1
    entries: list[KeyEntry] = []
    person: dict[str, str | None] = {}
    for lb in sorted(seconds):
        named = names.get(lb)
        state = states.get(lb)
        user: uuid.UUID | None = None
        if state == SpeakerEditKind.NOT_ENROLLED:
            truth = Truth.NOT_ENROLLED
        elif state == SpeakerEditKind.UNKNOWN and named is None:
            truth = Truth.UNKNOWN
        elif named is not None and named.user_id is not None and named.user_id in voiced:
            truth, user = Truth.ENROLLED, named.user_id
        elif named is not None:
            truth = Truth.NOT_ENROLLED
        else:
            truth = Truth.UNLABELLED
        entries.append(KeyEntry(lb, truth, user, round(seconds[lb], 1), lines[lb]))
        if truth == Truth.ENROLLED:
            person[lb] = f"u:{user}"
        elif truth == Truth.NOT_ENROLLED:
            person[lb] = f"n:{lb}"  # each not-enrolled label is its own person
        else:
            person[lb] = None
    return MeetingKey(
        conversation_id=conversation_id,
        base_id=base.id,
        entries=entries,
        person_of_line={s.id: person.get(labels.get(s.id) or "") for s in segments},
    )
