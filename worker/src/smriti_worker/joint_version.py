"""A joint speaker version (plan 10.66): the voices of an existing new speaker version
(another diarizer's turns, 10.58) named for the whole meeting at once
(`speaker_id.joint`): enrolled voices split merged speakers and merge split ones, one
person goes to at most one voice, "unknown" is always allowed.

It writes a NEW `speaker_versions` row and its own turns file: the base version, the
meeting's current speakers, names and suggestions are never changed. Each clean piece of
a voice (no other voice on the track at once, not faint) is embedded with the production
voice model, the same model the enrolled voiceprints were made with. Numbers and user ids
only (`SPEAKER VERSION JOINT …` log lines)."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import Conversation, TrackSource
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.decision import too_little
from smriti_backend.speaker_id.joint import PieceScore, Voice, decide_meeting
from smriti_backend.speaker_id.matching import ORGANIZATION, rules_for
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.speaker_versions.service import JOINT
from smriti_backend.storage import Storage
from smriti_worker.speaker_version import clean_speech, clips_of, enrolled, voices_of
from smriti_worker.speakers import SAMPLE_RATE, SpeakerAudio, _scores

logger = logging.getLogger(__name__)

MAX_PIECES = 150  # per voice, spread evenly over its clean speech


def _log(tag: str, data: dict[str, Any]) -> None:
    logger.info("SPEAKER VERSION JOINT %s %s", tag, json.dumps(data, sort_keys=True, default=str))


def spans_of(start_ms: int, end_ms: int, piece_ms: int) -> list[tuple[int, int]]:
    """A clean stretch cut into pieces of `piece_ms` (a short tail joins the last piece
    when it is under half a piece)."""
    out = []
    s = start_ms
    while s < end_ms:
        e = min(end_ms, s + piece_ms)
        if out and e - s < piece_ms // 2:
            out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
        s = e
    return out


def run(
    version_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: Any,  # noqa: ANN401 - VoiceprintExtractor (embed, model_name)
) -> dict[str, Any] | None:
    started = time.perf_counter()
    with sessions() as db:
        version = db.get(SpeakerVersion, version_id)
        if version is None or version.turns_key is None:
            return None
        conversation = db.get(Conversation, version.conversation_id)
        assert conversation is not None
        with storage.open(version.turns_key) as f:
            turns = json.loads(f.read())["turns"]
        voiceprints = enrolled(db, conversation.organization_id, extractor.model_name, settings)
        rules = rules_for(db, conversation.id, ORGANIZATION, settings)
        audio = SpeakerAudio(db, storage, conversation.id)
        created = version.created_at
    by_label = voices_of(turns)
    piece_ms = int(settings.speaker_match_piece_seconds * 1000)
    voices: list[Voice] = []
    clips: dict[str, list[dict[str, Any]]] = {}
    for label in sorted(by_label, key=lambda x: int(x.split()[-1])):
        speech, clean = clean_speech(by_label, label, audio, settings.low_audio_dbfs)
        clips[label] = clips_of(clean, by_label[label])
        early = too_little(speech, rules) if voiceprints else None
        cuts = [
            (p.source, s, e) for p in clean for s, e in spans_of(p.start_ms, p.end_ms, piece_ms)
        ]
        if len(cuts) > MAX_PIECES:
            step = len(cuts) / MAX_PIECES
            cuts = [cuts[int(i * step)] for i in range(MAX_PIECES)]
        pieces = []
        if early is None and voiceprints:
            for src, s, e in cuts:
                pcm = audio.pcm(TrackSource(src))
                if pcm is None:
                    continue
                v = extractor.embed(pcm[s * SAMPLE_RATE // 1000 : e * SAMPLE_RATE // 1000])
                if v is not None:
                    pieces.append(PieceScore(src, s, e, _scores(v, voiceprints)))
        voices.append(
            Voice(
                label=label,
                turns=[(src, s, e) for src, spans in by_label[label].items() for s, e in spans],
                pieces=pieces,
                eligible=early is None and bool(voiceprints) and bool(pieces),
                reason=(
                    early.reason.value
                    if early and early.reason
                    else None
                    if voiceprints
                    else "not_enrolled"
                ),
            )  # fmt: skip
        )
    voices, named, changes = decide_meeting(voices, rules)
    by_named = {n.label: n for n in named}
    speakers, new_turns = [], []
    for v in voices:
        n = by_named[v.label]
        seconds = sum(e - s for _, s, e in v.turns) / 1000
        for src, s, e in sorted(v.turns, key=lambda t: (t[1], t[0])):
            new_turns.append({"source": src, "start_ms": s, "end_ms": e, "label": v.label})
        speakers.append(
            {
                "label": v.label,
                "seconds": round(seconds, 1),
                "clean_seconds": round(v.clean_seconds, 1),
                "outcome": "suggested" if n.user else "unknown",
                "sureness": n.sureness,
                "reason": n.reason,
                "user_id": str(n.user) if n.user else None,
                "best_user": str(n.best_user) if n.best_user else None,
                "best_score": n.best_score,
                "second_user": str(n.second_user) if n.second_user else None,
                "second_score": n.second_score,
                "threshold": n.threshold,
                "margin": n.margin,
                "consistency": n.consistency,
                "split_from": v.split_from,
                "merged": v.merged,
                "clips": clips.get(v.label)
                or clips_of([], {src: [(s, e)] for src, s, e in v.turns[:3]}),
            }
        )
    new_turns.sort(key=lambda t: (t["start_ms"], t["source"]))
    counts = {
        "speakers": len(speakers),
        "named": sum(1 for s in speakers if s["user_id"]),
        "sure": sum(1 for s in speakers if s["sureness"] == "sure"),
        "likely": sum(1 for s in speakers if s["sureness"] == "likely"),
        "could_be_a_or_b": sum(1 for s in speakers if s["sureness"] == "could_be_a_or_b"),
        "unknown": sum(1 for s in speakers if s["sureness"] == "unknown"),
        "another_voice": sum(1 for s in speakers if s["reason"] == "another_voice"),
        "voices_before": len(by_label),
        **changes,
        "enrolled_people": len(voiceprints),
        "threshold": rules.threshold,
        "margin": rules.margin,
        "voice_model": extractor.model_name if extractor is not None else None,
        "method": JOINT,
        "matching_seconds": round(time.perf_counter() - started, 1),
    }
    with sessions.begin() as db:
        version = db.get(SpeakerVersion, version_id, with_for_update=True)
        if version is None:
            return None
        key = f"conversations/{version.conversation_id}/speaker_versions/{version.id}.json"
        storage.save(key, json.dumps({"model": version.model, "method": JOINT,
                                      "turns": new_turns}).encode(), overwrite=True)  # fmt: skip
        version.turns_key = key
        now = datetime.now(UTC)
        version.speakers = speakers
        version.summary = {
            **(version.summary or {}),
            "matching": counts,
            "voices_found": len(speakers),
            "turns": len(new_turns),
            "total_seconds": round((now - created).total_seconds(), 1),
        }
        version.status = "ready"
        version.finished_at = now
        result = dict(version.summary)
    _log("READY", counts)
    return result


def notify_owner(sessions: sessionmaker[Session], version_id: uuid.UUID) -> None:
    """The meeting's owner hears that new names are ready to check (counts only; the
    link opens the Speakers tab's new version). Nothing changes until they confirm."""
    from smriti_backend.notifications.models import Notification

    with sessions.begin() as db:
        version = db.get(SpeakerVersion, version_id)
        if version is None or version.status != "ready":
            return
        conversation = db.get(Conversation, version.conversation_id)
        if conversation is None or conversation.owner_id is None:
            return
        counts = (version.summary or {}).get("matching", {})
        db.add(
            Notification(
                user_id=conversation.owner_id,
                kind="speaker_version_ready",
                conversation_id=conversation.id,
                payload={
                    "version_id": str(version.id),
                    "counts": {
                        k: counts.get(k, 0)
                        for k in (
                            "speakers",
                            "named",
                            "sure",
                            "likely",
                            "could_be_a_or_b",
                            "unknown",
                        )
                    },
                },  # fmt: skip
            )
        )
