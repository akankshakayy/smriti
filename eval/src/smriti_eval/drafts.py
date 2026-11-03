"""Draft golden samples from recordings already in Smriti.

`python -m smriti_eval asr-draft <conversation id> <sample name>` copies the
conversation's audio tracks into eval/golden/asr/<sample name>/ and writes its
current transcript version (text and anonymous speaker labels) as the
reference files, marked "draft". A person then corrects them by hand and sets
"reference_status": "verified"; only then does the sample count in scores.

An existing sample is never overwritten (it may hold hand corrections). The
export is written to the audit log (CLAUDE.md rule 5).
"""

import json
import uuid
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import Conversation, Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.storage import Storage
from smriti_eval.golden import (
    GOLDEN_DIR,
    META_FILE,
    TRANSCRIPT_FILE,
    TURNS_FILE,
    format_time,
    sha256_of,
)

TRANSCRIPT_HEADER = """\
# DRAFT reference transcript for "{title}", generated from Smriti's own output
# ({model}). Correct it by listening to the audio, then set
# "reference_status": "verified" in meta.json. Until then it is not scored.
#
# One utterance per line: [track start-end] text exactly as spoken.
# Write each word in the script it was spoken in (Hindi in Devanagari, English
# in Roman); spelling variants across scripts are normalized when scoring.
# Times are m:ss.ss. Fix or delete wrong lines, add missing speech.
"""
TURNS_HEADER = """\
# DRAFT speaker turns (from the diarizer; labels are anonymous). Correct the
# times and make each real person one label per track. Tab-separated, seconds.
track\tstart\tend\tspeaker
"""


class DraftError(Exception):
    pass


def turns_from_segments(segments: Sequence[TranscriptSegment]) -> list[tuple[str, int, int, str]]:
    """Consecutive segments of the same speaker on a track become one turn."""
    turns: list[tuple[str, int, int, str]] = []
    for seg in sorted(segments, key=lambda s: (s.source.value if s.source else "", s.start_ms)):
        if not seg.speaker_label or seg.source is None:
            continue
        source = seg.source.value
        if turns and turns[-1][0] == source and turns[-1][3] == seg.speaker_label:
            turns[-1] = (source, turns[-1][1], max(turns[-1][2], seg.end_ms), seg.speaker_label)
        else:
            turns.append((source, seg.start_ms, seg.end_ms, seg.speaker_label))
    return turns


def write_draft(
    conversation_id: uuid.UUID,
    sample_name: str,
    sessions: sessionmaker[Session],
    storage: Storage,
    root: Path = GOLDEN_DIR,
) -> Path:
    if not sample_name.replace("-", "").replace("_", "").isalnum():
        raise DraftError("sample name: letters, digits, - and _ only")
    target = root / sample_name
    if target.exists():
        raise DraftError(f"{target} already exists; not overwriting (it may hold corrections)")

    with sessions() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise DraftError(f"conversation {conversation_id} not found")
        transcript = session.scalars(
            select(Transcript).where(
                Transcript.conversation_id == conversation_id,
                Transcript.id.in_(current_transcript_ids()),
            )
        ).first()
        if transcript is None:
            raise DraftError(f"conversation {conversation_id} has no transcript")
        segments = session.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript.id)
            .order_by(TranscriptSegment.start_ms)
        ).all()
        tracks = session.scalars(
            select(AudioTrack).where(AudioTrack.conversation_id == conversation_id)
        ).all()
        title, meeting_type = conversation.title, conversation.meeting_type.value
        transcript_id, kind = transcript.id, transcript.kind.value
        # A diarized version's text comes from the raw ASR version it derives from.
        source = (
            session.get(Transcript, transcript.derived_from_id)
            if transcript.derived_from_id
            else None
        )
        model = f"{source.model} + {transcript.model}" if source else transcript.model

    (target / "audio").mkdir(parents=True)
    meta_tracks = []
    for track in sorted(tracks, key=lambda t: t.source.value):
        suffix = PurePosixPath(track.storage_key).suffix or ".audio"
        audio = target / "audio" / f"{track.source.value}{suffix}"
        with storage.open(track.storage_key) as src:
            audio.write_bytes(src.read())
        meta_tracks.append(
            {
                "source": track.source.value,
                "audio": f"audio/{audio.name}",
                "sha256": sha256_of(audio),
            }
        )

    lines = [
        f"[{s.source.value if s.source else 'mic'} {format_time(s.start_ms)}-"
        f"{format_time(s.end_ms)}] {' '.join(s.text.split())}"
        for s in sorted(segments, key=lambda s: (s.start_ms, s.source.value if s.source else ""))
    ]
    (target / TRANSCRIPT_FILE).write_text(
        TRANSCRIPT_HEADER.format(title=title, model=model) + "\n" + "\n".join(lines) + "\n",
        encoding="utf-8",
    )
    turns = turns_from_segments(segments)
    (target / TURNS_FILE).write_text(
        TURNS_HEADER
        + "".join(f"{src}\t{s / 1000:.2f}\t{e / 1000:.2f}\t{who}\n" for src, s, e, who in turns),
        encoding="utf-8",
    )
    meta = {
        "id": sample_name,
        "title": title,
        "language": "set me: hi | en | hinglish",
        "meeting_type": meeting_type,
        "reference_status": "draft",
        "tracks": meta_tracks,
        "drafted_from": {
            "conversation_id": str(conversation_id),
            "transcript_id": str(transcript_id),
            "transcript_kind": kind,
            "model": model,
        },
        "notes": "",
    }
    (target / META_FILE).write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")

    with sessions.begin() as session:
        record(
            session,
            actor_id=None,  # an operator command, not a signed-in user
            action=AuditAction.EXPORT,
            resource_type="conversation",
            resource_id=conversation_id,
            details={
                "purpose": "eval golden sample draft",
                "sample": sample_name,
                "transcript_id": str(transcript_id),
                "tracks": [t["source"] for t in meta_tracks],
            },
        )
    return target
