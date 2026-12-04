"""Store and read the transcript's script views (plan 10.29).

Every view is made from a line's REDACTED text (`pii.service.redacted_texts`, which
includes corrections), so no view holds PII, and each row keeps the SHA-256 of the
text it came from: a line corrected afterwards shows its original script until it is
converted again (never a stale conversion). Rows are keyed by the current version's
segment ids, so citations open the same lines in every view.
"""

import hashlib
import uuid
from collections.abc import Mapping, Sequence

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from smriti_backend.context.models import GlossaryTerm, Person
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.pii.service import redacted_texts
from smriti_backend.scripts_view.models import Script, SegmentScript
from smriti_backend.scripts_view.romanize import VERSION, Glossary, Stats, romanize_text

RULES = f"rules+{VERSION}"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def current_segments(db: Session, conversation_id: uuid.UUID) -> list[TranscriptSegment]:
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(
                TranscriptSegment.conversation_id == conversation_id,
                TranscriptSegment.transcript_id.in_(current_transcript_ids()),
            )
            .order_by(TranscriptSegment.start_ms, TranscriptSegment.source)
        )
    )


def glossary_of(db: Session, organization_id: uuid.UUID) -> Glossary:
    terms = db.execute(
        select(GlossaryTerm.term, GlossaryTerm.aliases).where(
            GlossaryTerm.organization_id == organization_id
        )
    ).all()
    people = db.execute(
        select(Person.name, Person.aliases).where(Person.organization_id == organization_id)
    ).all()
    entries: list[tuple[str, Sequence[str]]] = [(t, a or []) for t, a in terms]
    for name, aliases in people:  # each part of a name: "Priya Sharma" -> Priya, Sharma
        for part in name.split():
            entries.append((part, [a for a in aliases or [] if " " not in a.strip()]))
    return Glossary.of(entries)


def save_roman(
    db: Session,
    conversation_id: uuid.UUID,
    candidates: Mapping[str, Sequence[str]],
    converter: str,
) -> dict[str, int]:
    """Convert every current line (in the caller's transaction); returns counts."""
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        return {}
    segments = current_segments(db, conversation_id)
    texts = redacted_texts(db, segments)
    glossary = glossary_of(db, conversation.organization_id)
    stats = Stats()
    rows = []
    for s in segments:
        source = texts[s.id]
        rows.append(
            {
                "segment_id": s.id,
                "script": Script.ROMAN.value,
                "conversation_id": conversation_id,
                "text": romanize_text(source, candidates, glossary, stats),
                "source_sha256": sha(source),
                "converter": converter,
            }
        )
    db.execute(
        delete(SegmentScript).where(
            SegmentScript.conversation_id == conversation_id,
            SegmentScript.script == Script.ROMAN.value,
        )
    )
    if rows:
        db.execute(insert(SegmentScript), rows)
    return {"lines": len(rows), **stats.as_dict()}


def save_lines(
    db: Session,
    conversation_id: uuid.UUID,
    script: Script,
    lines: Mapping[uuid.UUID, tuple[str, str]],
    converter: str,
) -> None:
    """{segment id: (text, the redacted source text)} for one script (upserted)."""
    for segment_id, (text, source) in lines.items():
        db.execute(
            insert(SegmentScript)
            .values(
                segment_id=segment_id,
                script=script.value,
                conversation_id=conversation_id,
                text=text,
                source_sha256=sha(source),
                converter=converter,
            )
            .on_conflict_do_update(
                index_elements=["segment_id", "script"],
                set_={"text": text, "source_sha256": sha(source), "converter": converter},
            )
        )


def script_texts(
    db: Session,
    segments: Sequence[TranscriptSegment],
    script: Script,
    redacted: Mapping[uuid.UUID, str],
) -> dict[uuid.UUID, tuple[str, str]]:
    """{segment id: (text in `script`, converter)} for lines whose conversion is of
    their current redacted text."""
    if not segments:
        return {}
    rows = db.execute(
        select(
            SegmentScript.segment_id,
            SegmentScript.text,
            SegmentScript.source_sha256,
            SegmentScript.converter,
        ).where(
            SegmentScript.segment_id.in_([s.id for s in segments]),
            SegmentScript.script == script.value,
        )
    ).all()
    return {
        sid: (text, converter)
        for sid, text, digest, converter in rows
        if sid in redacted and sha(redacted[sid]) == digest
    }
