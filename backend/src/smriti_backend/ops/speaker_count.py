"""Speaker counts of recent meetings, and which blocks of an answer key to label next
(plan 10.70). Start-up only, **numbers and ids only** in the log: no names, titles, text.

- `SPEAKER COUNT {...}` per meeting of the last OPS_SPEAKER_COUNT_DAYS days: speakers
  found (all, and with at least MIN_SECONDS of speech), and every sign of how many people
  spoke: the saved count, attendees now and when the live job started, people in the
  answer key, voices a newer diarizer found. `too_few` = found fewer than any of those.
- `SPEAKER COUNTS {...}`: the totals.
- `KEY BLOCKS {...}` per meeting in OPS_KEY_BLOCKS_MEETINGS: each 5-minute block, whether
  it teaches (even) or is held out (odd), labelled seconds, and per voice of the newest
  speaker version the seconds it speaks there and the key person it matched inside the
  labelled stretch ("P1" = most speech). Learning needs labelled speech in both kinds.
- `LABEL BLOCKS {...}`: the same meetings before anyone labelled them: which blocks to
  label first so that most enrolled people are covered (`blocks_to_label`).
"""

import json
import logging
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.answer_key.checks import queue_check
from smriti_backend.answer_key.service import latest
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import (
    Conversation,
    SpeakerName,
    Transcript,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.jobs import Job, JobQueue
from smriti_backend.settings import Settings, get_settings
from smriti_backend.speaker_id.models import MeetingAttendee, SpeakerMatchResult
from smriti_backend.speaker_versions import service as versions
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import Storage, get_storage

logger = logging.getLogger(__name__)

MIN_SECONDS = 15.0  # a voice with less is not counted as a person
BLOCK_MS = 5 * 60 * 1000  # as `smriti_worker.key_eval.BLOCK_MS`: even teach, odd held out
LABEL_MIN_MS = 20_000  # of one person's speech in a block worth labelling for them


def _log(tag: str, data: dict[str, Any]) -> None:
    logger.info("%s %s", tag, json.dumps(data, sort_keys=True, default=str, separators=(",", ":")))


def _live_start(db: Session, cid: uuid.UUID) -> datetime | None:
    jobs = db.scalars(
        select(Job).where(Job.conversation_id == cid, Job.stage == "transcribe_indic")
    ).all()
    started = [j.first_started_at or j.created_at for j in jobs if j.payload.get("live")]
    return min(started) if started else None


def _key_people(lines: list[dict[str, Any]]) -> set[str]:
    out = set()
    for x in lines:
        s = x.get("speaker") or {}
        if s.get("kind") == "person":
            out.add(f"u{s.get('user_id')}")
        elif s.get("kind") == "guest":
            out.add(f"g{s.get('guest')}")
    return out


def meeting_count(db: Session, c: Conversation) -> dict[str, Any] | None:
    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == c.id, Transcript.id.in_(current_transcript_ids())
        )
    ).first()
    if base is None:
        return None
    segments = db.scalars(
        select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id)
    ).all()
    # As the diarizer made them (this measures it), not as people corrected them.
    spoken: Counter[str] = Counter()
    for s in segments:
        if s.speaker_label:
            spoken[s.speaker_label] += s.end_ms - s.start_ms
    if not spoken:
        return None
    live = _live_start(db, c.id)
    added = db.scalars(
        select(MeetingAttendee.created_at).where(MeetingAttendee.conversation_id == c.id)
    ).all()
    key = latest(db, c.id)
    newer = versions.newest_ready_base(db, c.id)
    found = sum(1 for ms in spoken.values() if ms >= MIN_SECONDS * 1000)
    signs = {
        "saved_count": c.expected_speakers or 0,
        "attendees": len(added) if len(added) >= 2 else 0,
        "key_people": len(_key_people(key.lines)) if key else 0,
        "new_version_voices": (
            sum(1 for v in newer.speakers or [] if (v.get("seconds") or 0) >= MIN_SECONDS)
            if newer
            else 0
        ),
    }
    return {
        "meeting": str(c.id),
        "day": c.created_at.date().isoformat(),
        "type": c.meeting_type.value,
        "minutes": round(max(s.end_ms for s in segments) / 60000, 1),
        "live": live is not None,
        "provider": base.provider,
        "speakers": len(spoken),
        "speakers_15s": found,
        **signs,
        "attendees_at_live_start": (
            sum(1 for a in added if a <= live) if live is not None else None
        ),
        "people_at_least": max(signs.values()),
        "too_few": max(signs.values()) > len(spoken),
    }


def key_blocks(db: Session, storage: Storage, cid: uuid.UUID) -> dict[str, Any]:
    key = latest(db, cid)
    if key is None:
        return {"meeting": str(cid), "key": None}
    base = versions.newest_ready_base(db, cid)
    version = (versions.joint_of(db, base) or base) if base else None
    if version is not None and version.status != "ready":
        version = base
    turns: list[dict[str, Any]] = []
    if version is not None and version.turns_key:
        with storage.open(version.turns_key) as f:
            turns = json.loads(f.read())["turns"]
    ranges = [(int(a), int(b)) for a, b in key.labelled]

    def inside(s: int, e: int) -> int:
        return sum(max(0, min(e, b) - max(s, a)) for a, b in ranges)

    speech: Counter[str] = Counter()
    lines = []
    for x in key.lines:
        who = next(iter(_key_people([x])), None)
        ms = inside(int(x["start_ms"]), int(x["end_ms"]))
        if who and ms:
            speech[who] += ms
            lines.append((x["source"], int(x["start_ms"]), int(x["end_ms"]), who))
    alias = {who: f"P{i + 1}" for i, (who, _) in enumerate(speech.most_common())}
    held: dict[str, Counter[str]] = defaultdict(Counter)
    for t in turns:
        for src, s, e, who in lines:
            ms = min(t["end_ms"], e) - max(t["start_ms"], s)
            if src == t["source"] and ms > 0:
                held[t["label"]][alias[who]] += ms
    person = {v: c.most_common(1)[0][0] for v, c in held.items()}
    end = max([t["end_ms"] for t in turns] + [int(x["end_ms"]) for x in key.lines])
    blocks = []
    for n in range(end // BLOCK_MS + 1):
        lo, hi = n * BLOCK_MS, (n + 1) * BLOCK_MS
        said: Counter[str] = Counter()
        for t in turns:
            if (ms := min(t["end_ms"], hi) - max(t["start_ms"], lo)) > 0:
                said[t["label"]] += ms
        blocks.append(
            {
                "from_min": n * 5,
                "use": "held_out" if n % 2 else "teach",
                "labelled_s": round(inside(lo, hi) / 1000),
                "voices": {
                    f"{v}={person[v]}" if v in person else v: round(ms / 1000)
                    for v, ms in said.most_common()
                    if ms >= 5000
                },
            }
        )
    return {
        "meeting": str(cid),
        "key": key.number,
        "labelled": ranges,
        "people": {
            alias[w]: {"seconds": round(ms / 1000), "guest": w.startswith("g")}
            for w, ms in speech.most_common()
        },
        "blocks": blocks,
    }


def log_key_blocks(db: Session, storage: Storage, version_id: uuid.UUID) -> None:
    """After a new speaker version: which blocks to label next, for meetings with a
    labelled stretch."""
    version = db.get(SpeakerVersion, version_id)
    if version is None:
        return
    key = latest(db, version.conversation_id)
    if key is not None and key.labelled:
        _log("KEY BLOCKS", key_blocks(db, storage, version.conversation_id))
    elif str(version.conversation_id) in (get_settings().ops_key_blocks_meetings or ""):
        _log("LABEL BLOCKS", blocks_to_label(db, storage, version.conversation_id))


def pick_blocks(said: dict[int, dict[str, int]], most: int = 6) -> list[dict[str, Any]]:
    """Which 5-minute blocks to label first: each step the block where the most people not
    covered yet speak at least LABEL_MIN_MS, then the one with the most of their speech."""
    steps: list[dict[str, Any]] = []
    covered: set[str] = set()
    left = dict(said)
    while left and len(steps) < most:
        gains = {}
        for n, people in left.items():
            new = [ms for p, ms in people.items() if p not in covered and ms >= LABEL_MIN_MS]
            gains[n] = (len(new), sum(new), -n)
        best = max(gains, key=gains.__getitem__)
        if not gains[best][0]:
            break
        heard = {p for p, ms in left.pop(best).items() if ms >= LABEL_MIN_MS}
        steps.append({"from_min": best * 5, "new": len(heard - covered), "people": len(heard)})
        covered |= heard
    return steps


def blocks_to_label(db: Session, storage: Storage, cid: uuid.UUID) -> dict[str, Any]:
    """For a meeting nobody labelled yet: where enrolled people probably speak, from the
    current speakers' matching and, when ready, the newest speaker version's. A guess
    until people label; aliases, minutes and seconds only."""
    said: dict[str, dict[int, Counter[str]]] = {}
    alias: dict[str, str] = {}

    def add(source: str, who: str, start: int, end: int) -> None:
        name = alias.setdefault(who, f"P{len(alias) + 1}")
        for n in range(start // BLOCK_MS, end // BLOCK_MS + 1):
            ms = min(end, (n + 1) * BLOCK_MS) - max(start, n * BLOCK_MS)
            if ms > 0:
                said.setdefault(source, {}).setdefault(n, Counter())[name] += ms

    run_id = db.scalar(
        select(SpeakerMatchResult.run_id)
        .where(SpeakerMatchResult.conversation_id == cid)
        .order_by(SpeakerMatchResult.created_at.desc())
        .limit(1)
    )
    results = db.scalars(select(SpeakerMatchResult).where(SpeakerMatchResult.run_id == run_id))
    who = {r.speaker_label: str(r.best_user_id) for r in results
           if r.best_user_id and _probable(r.outcome, r.reason)}  # fmt: skip
    segments = db.scalars(
        select(TranscriptSegment).where(
            TranscriptSegment.conversation_id == cid,
            TranscriptSegment.transcript_id.in_(current_transcript_ids()),
        )
    ).all()
    for s in segments:
        if s.speaker_label in who:
            add("current", who[s.speaker_label], s.start_ms, s.end_ms)
    base = versions.newest_ready_base(db, cid)
    version = (versions.joint_of(db, base) or base) if base else None
    if version is not None and version.status != "ready":
        version = base
    if version is not None and version.turns_key:
        who = {v["label"]: str(v["best_user"]) for v in version.speakers or []
               if v.get("best_user") and _probable(v.get("outcome"), v.get("reason"))}  # fmt: skip
        with storage.open(version.turns_key) as f:
            for t in json.loads(f.read())["turns"]:
                if t["label"] in who:
                    add("new_version", who[t["label"]], t["start_ms"], t["end_ms"])
    return {
        "meeting": str(cid),
        "minutes": max((s.end_ms for s in segments), default=0) // 60000,
        **{
            source: {
                "enrolled_heard": len({p for b in blocks.values() for p in b}),
                "label_first": pick_blocks({n: dict(b) for n, b in blocks.items()}),
                "seconds": {
                    n * 5: {p: round(ms / 1000) for p, ms in b.most_common()}
                    for n, b in sorted(blocks.items())
                },
            }
            for source, blocks in said.items()
        },
    }


def _probable(outcome: str | None, reason: str | None) -> bool:
    return outcome == "suggested" or reason == "ambiguous"


def label_next(
    db: Session, org: uuid.UUID, model: str, days: int = 60, now: datetime | None = None
) -> dict[str, Any]:
    """10.73: which meetings to label or confirm next so that the most enrolled people get
    a voiceprint of the voice model in use: each step the meeting where the most people
    still without one were present (owner, attendees, confirmed names), and its two
    neighbouring 5-minute blocks with the most speakers and turns. Ids and counts only."""
    from smriti_backend.speaker_id.models import VoiceProfile

    since = (now or datetime.now(UTC)) - timedelta(days=days)
    missing = set(
        db.scalars(
            select(VoiceProfile.user_id)
            .join(User, User.id == VoiceProfile.user_id)
            .where(
                User.organization_id == org, User.is_active.is_(True), VoiceProfile.model != model
            )
        )
    )
    start = len(missing)
    present: dict[uuid.UUID, set[uuid.UUID]] = {}
    meetings: dict[uuid.UUID, Conversation] = {}
    for c in db.scalars(
        select(Conversation).where(
            Conversation.organization_id == org,
            Conversation.recording_completed_at.is_not(None),
            Conversation.created_at >= since,
        )
    ):
        meetings[c.id] = c
        present[c.id] = {c.owner_id} if c.owner_id else set()
    for table in (MeetingAttendee, SpeakerName):
        for cid, user in db.execute(
            select(table.conversation_id, table.user_id).where(
                table.conversation_id.in_(meetings), table.user_id.is_not(None)
            )
        ):
            present[cid].add(user)
    steps: list[dict[str, Any]] = []
    while missing and len(steps) < 8:
        cid = max(
            present,
            key=lambda c: (len(present[c] & missing), meetings[c].created_at),
            default=None,
        )
        if cid is None or not present[cid] & missing:
            break
        new = present.pop(cid) & missing
        missing -= new
        steps.append(
            {
                "meeting": str(cid),
                "day": meetings[cid].created_at.date().isoformat(),
                "new_people": len(new),
                "people_left": len(missing),
                "from_minute": _busiest(db, cid),
            }
        )
    return {
        "days": days,
        "enrolled_without": start,
        "present_nowhere": len(missing),
        "steps": steps,
    }


def _busiest(db: Session, cid: uuid.UUID) -> int:
    """The start (minute) of the pair of neighbouring 5-minute blocks (one teaches, one is
    held out) where the most speakers and turns were heard."""
    voices: dict[int, set[str]] = {}
    turns: dict[int, int] = {}
    last = None
    for start_ms, label in db.execute(
        select(TranscriptSegment.start_ms, TranscriptSegment.speaker_label)
        .where(
            TranscriptSegment.conversation_id == cid,
            TranscriptSegment.transcript_id.in_(current_transcript_ids()),
        )
        .order_by(TranscriptSegment.start_ms)
    ):
        pair = start_ms // 600_000
        voices.setdefault(pair, set()).add(label or "")
        turns[pair] = turns.get(pair, 0) + (2 if label != last else 1)
        last = label
    if not voices:
        return 0
    return 10 * max(voices, key=lambda p: (len(voices[p]), turns[p], -p))


def run(
    sessions: sessionmaker[Session], queue: JobQueue, org: uuid.UUID, settings: Settings
) -> None:
    if settings.ops_speaker_count_days:
        since = datetime.now(UTC) - timedelta(days=settings.ops_speaker_count_days)
        with sessions() as db:
            rows = []
            for c in db.scalars(
                select(Conversation)
                .where(
                    Conversation.organization_id == org,
                    Conversation.recording_completed_at.is_not(None),
                    Conversation.created_at >= since,
                )
                .order_by(Conversation.created_at)
            ):
                if (row := meeting_count(db, c)) is not None:
                    rows.append(row)
                    _log("SPEAKER COUNT", row)
        few = [r for r in rows if r["speakers"] <= 2]
        _log(
            "SPEAKER COUNTS",
            {
                "days": settings.ops_speaker_count_days,
                "meetings": len(rows),
                "one_speaker": sum(1 for r in rows if r["speakers"] == 1),
                "two_speakers": sum(1 for r in rows if r["speakers"] == 2),
                "one_or_two_and_more_people_present": sum(1 for r in few if r["too_few"]),
                "one_or_two_and_nothing_to_compare": sum(
                    1 for r in few if not r["people_at_least"]
                ),
                "too_few_of_any_count": sum(1 for r in rows if r["too_few"]),
            },
        )
    for item in (settings.ops_key_blocks_meetings or "").split(","):
        if not item.strip():
            continue
        cid = uuid.UUID(item.strip())
        with sessions.begin() as db:
            found = db.scalar(
                select(func.count()).where(
                    Conversation.id == cid, Conversation.organization_id == org
                )
            )
            if not found:
                _log("KEY BLOCKS", {"matches": 0})
                continue
            _log("KEY BLOCKS", key_blocks(db, get_storage(), cid))
            key = latest(db, cid)
            if key is None or not key.labelled:
                _log("LABEL BLOCKS", blocks_to_label(db, get_storage(), cid))
                continue
            if queue_check(db, queue, cid, key_number=None, requested_by=None):
                _log("VOICEPRINT CHECK QUEUED", {"meeting": str(cid)})
            # Versions made ready before scoring followed them (10.70).
            for v in db.scalars(
                select(SpeakerVersion).where(
                    SpeakerVersion.conversation_id == cid, SpeakerVersion.status == "ready"
                )
            ).all():
                if versions.score_version(db, queue, v.id):
                    _log("KEY SCORE QUEUED", {"meeting": str(cid)})
                    break
