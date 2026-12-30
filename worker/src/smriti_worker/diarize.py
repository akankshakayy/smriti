"""The `diarize` stage: anonymous speaker labels for a conversation's transcript.

Runs the Diarizer on every audio track, then writes a new `diarized` transcript
version derived from the raw ASR one (CLAUDE.md rule 2: the raw version is never
touched). Each raw segment is split where the speaker changes, using the word
timings ASR kept; every new segment points back to its raw segment, so a
citation can always be traced to the original text.

Labels are "Speaker 1", "Speaker 2", ... numbered by first appearance across the
conversation. Tracks are diarized separately; no label is ever turned into a name
(rule 3).

Online meetings: the mic track is the person recording, labelled "Me" (it is not
diarized). Without headphones the mic also picks up the remote side from the
speakers, which would put each remote line in the transcript twice; mic speech
that is echo of the system track (`smriti_worker.echo`) is left out of the
diarized version and listed, with its score, in the stored diarization record.
The raw version keeps all of it. In-room meetings have only the mic, which is
diarized as before.
"""

import json
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from sqlalchemy import Select, String, exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session, aliased, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.context.models import GlossaryTerm, Person
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_raw_id, current_transcript, is_current
from smriti_backend.jobs import Job, JobQueue, JobStatus
from smriti_backend.recordings.parts import current_audio
from smriti_backend.speaker_id.attendees import speaker_hint
from smriti_backend.storage import Storage
from smriti_backend.transcript_normalize import GlossaryEntry, Normalizer, default_normalizer
from smriti_worker.diarization import Diarizer, SpeakerTurn
from smriti_worker.echo import (
    FRAME_MS,
    EchoAnalysis,
    EchoConfig,
    EchoRegion,
    decode,
    envelope,
    find_echo,
)
from smriti_worker.keep_decided import (
    PIN_BASE,
    Decided,
    carry,
    load_decided,
    pin_decided_pieces,
)

logger = logging.getLogger(__name__)

# A word outside every turn takes the nearest turn's speaker if it is this close.
NEAREST_TURN_MS = 1000
# A speaker change shorter than this inside a segment is treated as noise (often
# overlapping speech or a cough) and merged into its neighbour.
MIN_SPLIT_MS = 500

# (track, speaker number within that track)
TrackSpeaker = tuple[TrackSource, int]

# Online meetings: the mic track's own speaker, and its echo of the system track.
MIC_LABEL = "Me"
ME = 0
ECHO = -1


class DiarizationInputError(Exception):
    """The conversation cannot be diarized as it stands; retrying will not help."""


@dataclass(frozen=True)
class Word:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class RawSegment:
    id: uuid.UUID
    source: TrackSource
    start_ms: int
    end_ms: int
    text: str
    language: str | None
    words: list[Word] = field(default_factory=list)


@dataclass(frozen=True)
class Piece:
    """One segment of the diarized version."""

    source_segment_id: uuid.UUID
    source: TrackSource
    start_ms: int
    end_ms: int
    text: str
    language: str | None
    speaker: int | None


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def speaker_at(start_ms: int, end_ms: int, turns: Sequence[SpeakerTurn]) -> int | None:
    """The speaker who talks most during [start_ms, end_ms], else the nearest one."""
    talk: dict[int, int] = defaultdict(int)
    for turn in turns:
        talk[turn.speaker] += _overlap(start_ms, end_ms, turn.start_ms, turn.end_ms)
    best = max(talk.items(), key=lambda item: item[1], default=None)
    if best is not None and best[1] > 0:
        return best[0]
    gaps = [(max(turn.start_ms - end_ms, start_ms - turn.end_ms), turn.speaker) for turn in turns]
    nearest = min(gaps, default=None)
    if nearest is not None and nearest[0] <= NEAREST_TURN_MS:
        return nearest[1]
    return None


def _runs(words: list[Word], speakers: list[int | None]) -> list[tuple[int | None, list[Word]]]:
    """Consecutive words with the same speaker; unknown words join their neighbour."""
    known = [s for s in speakers if s is not None]
    current = known[0] if known else None
    runs: list[tuple[int | None, list[Word]]] = []
    for word, speaker in zip(words, speakers, strict=True):
        current = speaker if speaker is not None else current
        if runs and runs[-1][0] == current:
            runs[-1][1].append(word)
        else:
            runs.append((current, [word]))
    # Merge short blips into the previous run (or the next one, for the first).
    merged: list[tuple[int | None, list[Word]]] = []
    for speaker, run_words in runs:
        too_short = run_words[-1].end_ms - run_words[0].start_ms < MIN_SPLIT_MS
        if merged and (too_short or merged[-1][0] == speaker):
            merged[-1][1].extend(run_words)
        else:
            merged.append((speaker, list(run_words)))
    if len(merged) > 1:
        first_speaker, first_words = merged[0]
        if first_words[-1].end_ms - first_words[0].start_ms < MIN_SPLIT_MS:
            merged[1] = (merged[1][0], first_words + merged[1][1])
            merged.pop(0)
    return merged


def split_by_speaker(segment: RawSegment, turns: Sequence[SpeakerTurn]) -> list[Piece]:
    """The pieces of one raw segment, split where its speaker changes."""

    def piece(start_ms: int, end_ms: int, text: str, speaker: int | None) -> Piece:
        return Piece(segment.id, segment.source, start_ms, end_ms, text, segment.language, speaker)

    if not segment.words:
        speaker = speaker_at(segment.start_ms, segment.end_ms, turns)
        return [piece(segment.start_ms, segment.end_ms, segment.text, speaker)]

    speakers = [speaker_at(w.start_ms, w.end_ms, turns) for w in segment.words]
    runs = _runs(segment.words, speakers)
    if len(runs) == 1:
        # Not split: keep the raw text and timing exactly.
        return [piece(segment.start_ms, segment.end_ms, segment.text, runs[0][0])]
    return [
        piece(
            words[0].start_ms,
            words[-1].end_ms,
            "".join(w.text for w in words).strip(),
            speaker,
        )
        for speaker, words in runs
    ]


def speaker_labels(pieces: Sequence[Piece]) -> dict[TrackSpeaker, str]:
    """ "Speaker 1", "Speaker 2", ... in order of first appearance in the conversation."""
    labels: dict[TrackSpeaker, str] = {}
    for p in sorted(pieces, key=lambda p: (p.start_ms, p.source.value)):
        if p.speaker is not None and (p.source, p.speaker) not in labels:
            labels[(p.source, p.speaker)] = f"Speaker {len(labels) + 1}"
    return labels


@dataclass(frozen=True)
class _Track:
    source: TrackSource
    storage_key: str


@dataclass(frozen=True)
class _Input:
    raw_transcript_id: uuid.UUID
    meeting_type: MeetingType
    segments: list[RawSegment]
    tracks: list[_Track]
    organization_id: uuid.UUID | None = None
    # A remote provider's own speaker turns per track and speaker scores (10.17).
    provider_output: dict | None = None
    # How many people spoke (10.20): the meeting's number, else its attendees.
    speakers_hint: int | None = None
    # Recording parts the raw version covers (10.22): with more than one, the joined
    # audio is diarized here and labels follow the previous diarized version.
    audio_parts: int = 1
    previous: list[tuple[TrackSource, int, int, str]] = field(default_factory=list)
    # Re-identify (10.53): what people decided on the current version, kept.
    decided: "Decided | None" = None


def _reidentified(
    sessions: sessionmaker[Session], conversation_id: uuid.UUID, request: dict
) -> bool:
    """A diarized version was made for this meeting after the request (a retried job)."""
    from datetime import datetime

    asked = datetime.fromisoformat(str(request["requested_at"]))
    with sessions() as session:
        return (
            session.scalar(
                select(Transcript.id).where(
                    Transcript.conversation_id == conversation_id,
                    Transcript.kind == TranscriptKind.DIARIZED,
                    Transcript.created_at > asked,
                )
            )
            is not None
        )


def track_target(hint: int | None, online: bool) -> int | None:
    """The target for one diarized track: online, the system track holds everyone but
    the person recording ("Me", on the mic)."""
    if not hint:
        return None
    return max(1, hint - 1) if online else hint


# Bump when the normalizer's rules change (recorded with every diarized version).
NORMALIZER_VERSION = "transcript_normalize@1"


def org_normalizer(session: Session, organization_id: uuid.UUID | None) -> Normalizer:
    """Glossary terms and people of the meeting's organization, plus the
    English-in-Devanagari dictionary (`transcript_normalize`)."""
    entries = [
        GlossaryEntry(term, tuple(aliases or ()))
        for term, aliases in session.execute(
            select(GlossaryTerm.term, GlossaryTerm.aliases).where(
                GlossaryTerm.organization_id == organization_id
            )
        )
    ] + [
        GlossaryEntry(name, tuple(aliases or ()))
        for name, aliases in session.execute(
            select(Person.name, Person.aliases).where(Person.organization_id == organization_id)
        )
    ]
    return default_normalizer(entries)


def normalize_pieces(pieces: list[Piece], normalizer: Normalizer) -> tuple[list[Piece], dict]:
    """Every piece's text normalized (junk, glossary spellings, English words in Roman
    script); the raw version is untouched (rule 2). Returns counts only."""
    out: list[Piece] = []
    rules: Counter[str] = Counter()
    changed = 0
    for p in pieces:
        text, changes = normalizer.normalize(p.text)
        if changes:
            changed += 1
            rules.update(c.rule for c in changes)
        out.append(replace(p, text=text) if text != p.text else p)
    return out, {"version": NORMALIZER_VERSION, "changed_segments": changed, "changes": dict(rules)}


def provider_turns(data: _Input) -> dict[TrackSource, list[SpeakerTurn]]:
    """The remote provider's turns per track (it diarized before transcribing)."""
    turns = (data.provider_output or {}).get("turns") or {}
    return {
        TrackSource(source): [
            SpeakerTurn(int(t["start_ms"]), int(t["end_ms"]), int(t["speaker"])) for t in items
        ]
        for source, items in turns.items()
    }


def speaker_matches(data: _Input, labels: dict[tuple[TrackSource, int], str]) -> dict | None:
    """The provider's speaker scores keyed by this version's labels (user ids and
    numbers only), for identify_speakers."""
    scores = (data.provider_output or {}).get("speaker_scores")
    if not scores:
        return None
    by_label = {}
    for sp in scores.get("speakers") or []:
        label = labels.get((TrackSource(sp["source"]), int(sp["speaker"])))
        if label and label != MIC_LABEL:
            by_label[label] = {"seconds": sp.get("seconds"), "scores": sp.get("scores") or []}
    return {
        "model": scores.get("model"),
        "attendees": scores.get("attendees") or [],
        "labels": by_label,
    }


def mic_turns(duration_ms: int, echo: Sequence[EchoRegion]) -> list[SpeakerTurn]:
    """The mic track of an online meeting as turns: echo regions and "Me" between them."""
    turns: list[SpeakerTurn] = []
    at = 0
    for region in sorted(echo, key=lambda r: r.start_ms):
        if region.start_ms > at:
            turns.append(SpeakerTurn(at, region.start_ms, ME))
        turns.append(SpeakerTurn(region.start_ms, region.end_ms, ECHO))
        at = max(at, region.end_ms)
    if duration_ms > at:
        turns.append(SpeakerTurn(at, duration_ms, ME))
    return turns


def previous_labels(
    session: Session, conversation_id: uuid.UUID, version_id: uuid.UUID | None = None
) -> list[tuple[TrackSource, int, int, str]]:
    """The labelled lines (track, start, end, label) of `version_id`, else of the
    newest diarized version."""
    newest = version_id or session.scalar(
        select(Transcript.id)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.DIARIZED,
        )
        .order_by(Transcript.created_at.desc(), Transcript.id)
        .limit(1)
    )
    if newest is None:
        return []
    rows = session.execute(
        select(
            TranscriptSegment.source,
            TranscriptSegment.start_ms,
            TranscriptSegment.end_ms,
            TranscriptSegment.speaker_label,
        ).where(
            TranscriptSegment.transcript_id == newest,
            TranscriptSegment.speaker_label.is_not(None),
        )
    ).all()
    return [(r.source, r.start_ms, r.end_ms, r.speaker_label) for r in rows]


def carry_labels(
    labels: dict[TrackSpeaker, str],
    pieces: Sequence[Piece],
    previous: Sequence[tuple[TrackSource, int, int, str]],
) -> dict[TrackSpeaker, str]:
    """Give each new speaker the old label it overlaps most in time (one-to-one, same
    track, biggest overlaps first); the others get labels not used before. "Me"
    stays "Me"."""
    overlap: Counter[tuple[TrackSpeaker, str]] = Counter()
    by_source: dict[TrackSource, list[tuple[int, int, str]]] = defaultdict(list)
    for source, start, end, label in previous:
        by_source[source].append((start, end, label))
    for p in pieces:
        if p.speaker is None or labels.get((p.source, p.speaker)) == MIC_LABEL:
            continue
        for start, end, label in by_source.get(p.source, []):
            if label == MIC_LABEL:
                continue
            ms = _overlap(p.start_ms, p.end_ms, start, end)
            if ms > 0:
                overlap[((p.source, p.speaker), label)] += ms
    out: dict[TrackSpeaker, str] = {k: v for k, v in labels.items() if v == MIC_LABEL}
    taken: set[str] = set()
    for (speaker, label), _ in overlap.most_common():
        if speaker in out or label in taken:
            continue
        out[speaker] = label
        taken.add(label)
    used = {label for *_, label in previous} | taken
    number = 0
    for speaker in sorted(labels, key=lambda k: _label_number(labels[k])):
        if speaker in out:
            continue
        number += 1
        while f"Speaker {number}" in used:
            number += 1
        out[speaker] = f"Speaker {number}"
        used.add(out[speaker])
    return out


def _label_number(label: str) -> int:
    try:
        return int(label.rsplit(" ", 1)[-1])
    except ValueError:
        return 0


def _diarized_exists(session: Session, raw_transcript_id: uuid.UUID) -> bool:
    """A diarized version was already made from this raw version."""
    stmt = select(Transcript.id).where(
        Transcript.derived_from_id == raw_transcript_id, Transcript.kind == TranscriptKind.DIARIZED
    )
    return session.scalars(stmt).first() is not None


def latest_raw_ids() -> Select[tuple[uuid.UUID]]:
    """SELECT of the newest raw ASR version's id for every conversation (a
    re-transcription adds a newer one; diarization follows it)."""
    return (
        select(Transcript.id)
        .where(Transcript.kind == TranscriptKind.RAW_ASR)
        .ext(distinct_on(Transcript.conversation_id))
        .order_by(Transcript.conversation_id, Transcript.created_at.desc(), Transcript.id)
    )


def _attach_words(db_segments: Sequence[TranscriptSegment], raw_output: dict) -> list[RawSegment]:
    """Pair each raw segment row with its word timings from the stored ASR output.

    Rows were written from that output, so per track both list the same segments;
    they are matched in time order and checked."""
    # A recording continued later has one entry per source and part (plan 10.22).
    json_by_source: dict[str, list[dict]] = defaultdict(list)
    for track in raw_output["tracks"]:
        json_by_source[track["source"]].extend(track["segments"])
    for stored in json_by_source.values():
        stored.sort(key=lambda s: (s["start_ms"], s["end_ms"]))
    rows_by_source: dict[str, list[TranscriptSegment]] = defaultdict(list)
    for row in sorted(db_segments, key=lambda s: (s.start_ms, s.end_ms)):
        rows_by_source[row.source.value if row.source else ""].append(row)

    result: list[RawSegment] = []
    for source, rows in rows_by_source.items():
        stored = json_by_source.get(source, [])
        if len(stored) != len(rows):
            raise DiarizationInputError(
                f"raw output has {len(stored)} {source!r} segments, database has {len(rows)}"
            )
        for row, data in zip(rows, stored, strict=True):
            if (row.start_ms, row.end_ms, row.text) != (
                data["start_ms"],
                data["end_ms"],
                data["text"],
            ):
                raise DiarizationInputError(f"segment {row.id} does not match the raw output")
            result.append(
                RawSegment(
                    id=row.id,
                    source=TrackSource(source),
                    start_ms=row.start_ms,
                    end_ms=row.end_ms,
                    text=row.text,
                    language=row.language,
                    words=[
                        Word(w["start_ms"], w["end_ms"], w["word"]) for w in data.get("words", [])
                    ],
                )
            )
    return result


def _load_input(
    sessions: sessionmaker[Session],
    storage: Storage,
    conversation_id: uuid.UUID,
    again: bool = False,
    run: bool = False,
) -> _Input | None:
    """What to diarize (the newest raw version; for `again`, the raw version of the
    current one), or None if it is already diarized. For a Run again version (`run`,
    10.62), the current version's speakers lend their labels, so names people
    confirmed stay with the same voices."""
    with sessions() as session:
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise DiarizationInputError(f"conversation {conversation_id} not found")
        chosen = current_raw_id(session, conversation_id) if again else None
        raw = session.scalars(
            select(Transcript).where(
                Transcript.conversation_id == conversation_id,
                Transcript.id == chosen
                if chosen is not None
                else Transcript.id.in_(latest_raw_ids()),
            )
        ).first()
        if raw is None or raw.raw_output_key is None:
            raise DiarizationInputError(f"conversation {conversation_id} has no raw transcript")
        if _diarized_exists(session, raw.id) and not again:
            return None
        db_segments = session.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == raw.id)
        ).all()
        tracks = sorted(
            current_audio(session, conversation_id).values(), key=lambda t: t.source.value
        )
        with storage.open(raw.raw_output_key) as f:
            raw_output = json.load(f)
        return _Input(
            raw_transcript_id=raw.id,
            meeting_type=conversation.meeting_type,
            segments=_attach_words(db_segments, raw_output),
            tracks=[_Track(t.source, t.storage_key) for t in tracks],
            organization_id=conversation.organization_id,
            provider_output=raw_output.get("provider_output"),
            speakers_hint=speaker_hint(session, conversation),
            audio_parts=raw.audio_parts,
            previous=_previous(session, conversation_id, raw, run),
            decided=load_decided(session, conversation_id) if again else None,
        )


def _previous(
    session: Session, conversation_id: uuid.UUID, raw: Transcript, run: bool
) -> list[tuple[TrackSource, int, int, str]]:
    """Labelled lines whose labels the new speakers take over (see carry_labels)."""
    if run:
        current = current_transcript(session, conversation_id)
        if current is None or current.kind != TranscriptKind.DIARIZED:
            return []
        return previous_labels(session, conversation_id, current.id)
    return previous_labels(session, conversation_id) if raw.audio_parts > 1 else []


def _find_echo(
    data: _Input, storage: Storage, config: EchoConfig
) -> tuple[EchoAnalysis | None, int]:
    """Echo of the system track on the mic track, and the mic track's length."""
    by_source = {t.source: t for t in data.tracks}
    mic_end = max((s.end_ms for s in data.segments if s.source == TrackSource.MIC), default=0)
    system = by_source.get(TrackSource.SYSTEM)
    if not config.enabled or system is None or TrackSource.MIC not in by_source:
        return None, mic_end
    with storage.open(by_source[TrackSource.MIC].storage_key) as audio:
        mic_env = envelope(decode(audio))
    with storage.open(system.storage_key) as audio:
        system_env = envelope(decode(audio))
    analysis = find_echo(mic_env, system_env, config)
    return analysis, max(mic_end, len(mic_env) * FRAME_MS)


def diarize_conversation(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    diarizer: Diarizer,
    queue: JobQueue,
    echo_config: EchoConfig | None = None,
    reidentify: dict | None = None,
    run_id: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Create the diarized transcript version and enqueue `screen` in the same
    transaction. Returns its id, or None if it already existed (a retried job is a
    no-op). `reidentify` (plan 10.20, {"num_speakers", "requested_at"}): diarize the
    current raw version again from the audio with that many speakers as the target
    (never a cap: more voices found are kept), as a new diarized version (no
    re-transcription; done once per request)."""
    echo_config = echo_config or EchoConfig()
    if reidentify is not None and _reidentified(sessions, conversation_id, reidentify):
        logger.info("conversation %s: speakers already re-identified", conversation_id)
        return None
    data = _load_input(
        sessions,
        storage,
        conversation_id,
        again=reidentify is not None,
        run=run_id is not None and reidentify is None,
    )
    if data is None:
        logger.info("conversation %s is already diarized", conversation_id)
        return None

    # Only tracks with speech need diarizing; no transaction is held meanwhile.
    online = data.meeting_type == MeetingType.ONLINE
    sources_with_speech = {s.source for s in data.segments}
    turns: dict[TrackSource, list[SpeakerTurn]] = {}
    # A provider that diarized before transcribing (the Indic worker) gave its turns:
    # they are used as they are (its segments were cut along them).
    given = {} if reidentify is not None or data.audio_parts > 1 else provider_turns(data)
    target = int(reidentify["num_speakers"]) if reidentify is not None else data.speakers_hint
    model_name = diarizer.model_name
    if given:
        model_name = str((data.provider_output or {}).get("diarization_model") or "provider")
    # Where the separation library stopped (10.78); None: the raw version's own turns.
    handled: list[dict] | None = None if given else []
    for track in data.tracks:
        if track.source not in sources_with_speech:
            continue
        if online and track.source == TrackSource.MIC:
            continue  # the person recording: "Me", see below
        if given:
            turns[track.source] = given.get(track.source, [])
            continue
        logger.info("diarizing %s track of %s", track.source.value, conversation_id)
        wanted = track_target(target, online)
        with storage.open(track.storage_key) as audio:
            if wanted:
                turns[track.source] = diarizer.diarize(audio, num_speakers=wanted)
            else:
                turns[track.source] = diarizer.diarize(audio)
        take = getattr(diarizer, "take_handled", None)
        if take and handled is not None:
            handled += [{"source": track.source.value, **h} for h in take()]

    analysis: EchoAnalysis | None = None
    if online and TrackSource.MIC in sources_with_speech:
        analysis, duration_ms = _find_echo(data, storage, echo_config)
        turns[TrackSource.MIC] = mic_turns(duration_ms, analysis.regions if analysis else [])

    pieces = [
        piece
        for segment in data.segments
        for piece in split_by_speaker(segment, turns.get(segment.source, []))
    ]
    removed = [p for p in pieces if p.source == TrackSource.MIC and p.speaker == ECHO]
    pieces = [p for p in pieces if not (p.source == TrackSource.MIC and p.speaker == ECHO)]
    pieces.sort(key=lambda p: (p.start_ms, p.source.value))
    if online:
        labels = speaker_labels([p for p in pieces if p.source != TrackSource.MIC])
        labels[(TrackSource.MIC, ME)] = MIC_LABEL
    else:
        labels = speaker_labels(pieces)
    if data.previous and reidentify is None:
        # Audio added to the meeting (10.22): the same voices keep their labels, so
        # names confirmed before stay right.
        labels = carry_labels(labels, pieces, data.previous)
    kept: dict = {}
    if reidentify is not None and data.decided is not None:
        # Speakers people decided keep their speech and naming; only the rest is
        # clustered again (10.53).
        pieces, labels, kept = pin_decided_pieces(pieces, labels, data.decided)
    removed_ms = sum(p.end_ms - p.start_ms for p in removed)
    with sessions() as session:
        pieces, normalization = normalize_pieces(
            pieces, org_normalizer(session, data.organization_id)
        )
    # The worker's scores are for its own turns: not for speakers found again (10.20).
    matches = (
        None if reidentify is not None or data.audio_parts > 1 else speaker_matches(data, labels)
    )
    if online:
        logger.info(
            "conversation %s: removed %.1f s of mic echo (%d piece(s); echo delay %s ms)",
            conversation_id,
            removed_ms / 1000,
            len(removed),
            analysis.delay_ms if analysis else "n/a",
        )

    transcript_id = uuid.uuid4()
    output_key = f"conversations/{conversation_id}/transcripts/{transcript_id}/diarization.json"
    output = {
        "transcript_id": str(transcript_id),
        "conversation_id": str(conversation_id),
        "derived_from": str(data.raw_transcript_id),
        "model": model_name,
        # Glossary / script normalization of the text (counts only; raw untouched).
        "normalization": normalization,
        # A remote provider's speaker scores by label (user ids and numbers only).
        "speaker_matches": matches,
        "tracks": [
            {
                "source": source.value,
                "turns": [
                    {
                        **turn.to_dict(),
                        "label": "echo"
                        if source == TrackSource.MIC and turn.speaker == ECHO
                        else labels.get((source, turn.speaker)),
                    }
                    for turn in source_turns
                ],
            }
            for source, source_turns in turns.items()
        ],
        "echo": None
        if not online
        else {
            "enabled": echo_config.enabled,
            "threshold": echo_config.threshold,
            "delay_ms": analysis.delay_ms if analysis else None,
            "regions": [r.to_dict() for r in analysis.regions] if analysis else [],
            "removed_ms": removed_ms,
            "removed": [
                {
                    "source_segment_id": str(p.source_segment_id),
                    "start_ms": p.start_ms,
                    "end_ms": p.end_ms,
                    "text": p.text,
                }
                for p in removed
            ],
        },
    }
    storage.save(output_key, json.dumps(output, ensure_ascii=False).encode())

    try:
        with sessions.begin() as session:
            if reidentify is None and _diarized_exists(session, data.raw_transcript_id):
                # Lost a race with another run; keep the first one.
                storage.delete(output_key)
                return None
            raw_provider, raw_fallback, raw_handled = session.execute(
                select(
                    Transcript.provider, Transcript.fallback_reason, Transcript.handled_windows
                ).where(Transcript.id == data.raw_transcript_id)
            ).one()
            session.add(
                Transcript(
                    id=transcript_id,
                    conversation_id=conversation_id,
                    kind=TranscriptKind.DIARIZED,
                    derived_from_id=data.raw_transcript_id,
                    # The text is the raw version's: same recognizer (and fallback).
                    provider=raw_provider,
                    fallback_reason=raw_fallback,
                    handled_windows=raw_handled if handled is None else handled or None,
                    model=model_name,
                    raw_output_key=output_key,
                    speakers_requested=target if reidentify is not None else None,
                )
            )
            session.flush()
            new_segments = [
                TranscriptSegment(
                    conversation_id=conversation_id,
                    transcript_id=transcript_id,
                    source_segment_id=p.source_segment_id,
                    source=p.source,
                    speaker_label=labels.get((p.source, p.speaker))
                    if p.speaker is not None
                    else None,
                    language=p.language,
                    start_ms=p.start_ms,
                    end_ms=p.end_ms,
                    text=p.text,
                )
                for p in pieces
            ]
            session.add_all(new_segments)
            record(
                session,
                actor_id=None,  # the pipeline, not a user
                action=AuditAction.CREATE,
                resource_type="transcript",
                resource_id=transcript_id,
                details={
                    "conversation_id": str(conversation_id),
                    "kind": TranscriptKind.DIARIZED.value,
                    "derived_from": str(data.raw_transcript_id),
                    "model": model_name,
                    "segment_count": len(pieces),
                    "normalized_segments": normalization["changed_segments"],
                    "speaker_count": len(labels),
                    "echo_removed_ms": removed_ms if online else None,
                },
            )
            if reidentify is not None:
                # Decided speakers kept their label: their names, naming edits and exact
                # text corrections come along; only names of speakers that are gone are
                # removed (10.53, audited). Voice matching runs again for the rest.
                session.flush()
                new_base = session.get(Transcript, transcript_id)
                kept_labels = {labels[k] for k in labels if k[1] is not None and k[1] <= PIN_BASE}
                carried = carry(
                    session,
                    conversation_id,
                    new_base,
                    new_segments,
                    data.decided or Decided(),
                    kept_labels,
                )
                record(
                    session,
                    actor_id=reidentify.get("actor_id") and uuid.UUID(reidentify["actor_id"]),
                    action=AuditAction.EDIT,
                    resource_type="speakers",
                    resource_id=conversation_id,
                    details={
                        "event": "reidentified",
                        "num_speakers": target,
                        "speakers_found": len(labels),
                        "names_cleared": carried["names_removed"],
                        **{k: v for k, v in kept.items()},
                        **{k: v for k, v in carried.items() if k != "names_removed"},
                        "transcript_id": str(transcript_id),
                    },
                )
            session.flush()
            if not is_current(session, transcript_id):
                # A Run again version waits to be compared and chosen (10.62): the
                # later stages run when a person makes it current.
                logger.info(
                    "conversation %s: diarized version %s is not current (Run again)",
                    conversation_id,
                    transcript_id,
                )
                return transcript_id
            # The current version changed: screen it for PII (plan 6.2), which then
            # queues summarize and the search re-index.
            queue.enqueue("screen", {"conversation_id": str(conversation_id)}, session=session)
            # How loud each line was, for "low audio, please check" (10.21).
            queue.enqueue(
                "measure_levels", {"conversation_id": str(conversation_id)}, session=session
            )
            # Suggest names for the new speakers from enrolled attendees (10.13).
            queue.enqueue(
                "identify_speakers", {"conversation_id": str(conversation_id)}, session=session
            )
    except BaseException:
        if storage.exists(output_key):
            storage.delete(output_key)
        raise
    logger.info(
        "conversation %s: diarized transcript %s, %d segments, %d speakers",
        conversation_id,
        transcript_id,
        len(pieces),
        len(labels),
    )
    return transcript_id


def enqueue_missing(sessions: sessionmaker[Session], queue: JobQueue) -> list[uuid.UUID]:
    """Enqueue `diarize` for every transcribed conversation whose newest raw version
    has no diarized version and no diarize job waiting or running. Returns those
    conversations."""
    latest_raw = aliased(Transcript)
    diarized_version = aliased(Transcript)
    diarized = exists().where(
        latest_raw.conversation_id == Conversation.id,
        latest_raw.id.in_(latest_raw_ids()),
        diarized_version.derived_from_id == latest_raw.id,
        diarized_version.kind == TranscriptKind.DIARIZED,
    )
    transcribed = exists().where(
        Transcript.conversation_id == Conversation.id, Transcript.kind == TranscriptKind.RAW_ASR
    )
    queued = exists().where(
        Job.stage == "diarize",
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
        Job.payload["conversation_id"].astext == func.cast(Conversation.id, String),
    )
    with sessions.begin() as session:
        ids = list(
            session.scalars(
                select(Conversation.id)
                .where(transcribed, ~diarized, ~queued)
                .order_by(Conversation.created_at)
            )
        )
        for conversation_id in ids:
            queue.enqueue("diarize", {"conversation_id": str(conversation_id)}, session=session)
    return ids
