"""Did an answer key's learning help voice matching (plan 10.71)? Numbers only.

The same speech is matched with three sets of voiceprints, against every enrolled person:

- `enrolled`: the enrollment voiceprints, what production compares with while
  SPEAKER_MATCH_USE_LEARNED is off;
- `before`: everyone's voiceprint with learning, the key's people as they were just
  before this key taught them;
- `after`: the same, the key's people as this key left them.

On two kinds of speech:

- the key's labelled blocks, each person's clean speech as one speaker (so a wrong
  separation does not matter). Even blocks taught the voiceprints (`taught`: their
  "after" is flattered); odd blocks were held out.
- other recent meetings where the taught people were confirmed or labelled, as
  diarized. Only meetings that never taught any of these people count as the test;
  when there are none, up to 2 that did are reported apart (`used_for_learning`).

Each speaker, and each 10 s of a person's speech, is named right, named wrong, "could be
A or B" (two people within the margin) or unknown, at the bar for a meeting without
attendees and at the attendee bar.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

import numpy as np
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.jobs.progress import report
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.decision import Rules
from smriti_backend.storage import Storage

logger = logging.getLogger(__name__)

STAGE = "voiceprint_check"
TRIAL_SECONDS = 10.0
MAX_TRIALS = 30  # per person and stretch, spread evenly
OTHER_MEETINGS = 3
USED_MEETINGS = 2
Prints = dict[uuid.UUID, np.ndarray]


def print_sets(
    db: Session, settings: Settings, org: uuid.UUID, model: str, cid: uuid.UUID, label: str
) -> tuple[dict[str, Prints], list[uuid.UUID]]:
    """The three sets, and the people this key taught."""
    from smriti_backend.auth.models import User
    from smriti_backend.speaker_id.models import (
        VoiceProfile,
        VoiceProfileUpdate,
        VoiceProfileVersion,
    )
    from smriti_worker.voice_eval import unit

    def vector(blob: bytes, user: uuid.UUID) -> np.ndarray:
        return unit(np.asarray(crypto.decrypt_vector(blob, user, settings)))

    sets: dict[str, Prints] = {"enrolled": {}, "before": {}, "after": {}}
    for p in db.scalars(
        select(VoiceProfile)
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == org, User.is_active.is_(True), VoiceProfile.model == model)
    ):
        sets["enrolled"][p.user_id] = vector(p.anchor_encrypted or p.embedding_encrypted, p.user_id)
        now = vector(p.embedding_encrypted, p.user_id)
        sets["before"][p.user_id] = sets["after"][p.user_id] = now
    taught = []
    for u in db.scalars(
        select(VoiceProfileUpdate).where(
            VoiceProfileUpdate.conversation_id == cid,
            VoiceProfileUpdate.speaker_label == label,
            VoiceProfileUpdate.applied.is_(True),
            VoiceProfileUpdate.model == model,
        )
    ):
        if u.user_id not in sets["after"] or u.version is None:
            continue
        versions = {
            v.version: v
            for v in db.scalars(
                select(VoiceProfileVersion).where(
                    VoiceProfileVersion.user_id == u.user_id,
                    VoiceProfileVersion.version <= u.version,
                    VoiceProfileVersion.model == model,
                )
            )
        }
        earlier = [n for n in versions if n < u.version]
        if u.version not in versions:
            continue
        if earlier:
            sets["before"][u.user_id] = vector(
                versions[max(earlier)].embedding_encrypted, u.user_id
            )
        else:  # 10.73: this key made their first voiceprint of this model
            sets["before"].pop(u.user_id, None)
        sets["after"][u.user_id] = vector(versions[u.version].embedding_encrypted, u.user_id)
        taught.append(u.user_id)
    return sets, sorted(taught, key=str)


def classify(scores: dict[uuid.UUID, float], person: str, threshold: float, margin: float) -> str:
    """One trial: correct / wrong / could_be_a_or_b / unknown."""
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if not ranked or ranked[0][1] < threshold:
        return "unknown"
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < margin:
        return "could_be_a_or_b"
    return "correct" if person == f"u:{ranked[0][0]}" else "wrong"


def _count(outcomes: Sequence[str]) -> dict[str, int]:
    c = Counter("wrong" if o.startswith("wrong") else o for o in outcomes)
    return {
        "correct": c["correct"],
        "wrong": c["wrong"],
        "could_be_a_or_b": c["could_be_a_or_b"] + c["ambiguous"],
        "unknown": c["unknown"],
        "total": len(outcomes),
    }


def evaluate(
    m: Any,  # noqa: ANN401 - voice_eval.Meeting
    e: Any,  # noqa: ANN401 - voice_eval.Embedder
    sets: dict[str, Prints],
    taught: Sequence[uuid.UUID],
    bars: dict[str, Rules],
    settings: Settings,
) -> dict[str, Any]:
    from smriti_worker.voice_eval import (
        Scorer,
        Setting,
        clusters_of,
        embed_clusters,
        judge,
        person_lines,
        windows,
    )

    clusters = clusters_of(m)
    embed_clusters(m, clusters, e, settings)
    trials: list[tuple[str, np.ndarray]] = []
    for person, lines in sorted(person_lines(m).items()):
        cuts = windows(m, lines, TRIAL_SECONDS)
        if len(cuts) > MAX_TRIALS:
            cuts = [cuts[int(i * len(cuts) / MAX_TRIALS)] for i in range(MAX_TRIALS)]
        trials += [(person, v) for x in cuts if (v := e.embed(x)) is not None]
    scorers = {name: Scorer(prints, None, 0) for name, prints in sets.items()}
    out: dict[str, Any] = {
        "speakers": len(clusters),
        "enrolled_speakers": sum(1 for c in clusters if c.enrolled_truth is not None),
        "trials": len(trials),
        "results": {},
    }
    scored = {
        name: [(p, sc.scores(v, lambda _u: True)) for p, v in trials]
        for name, sc in scorers.items()
    }
    for bar, rules in bars.items():
        setting = Setting(
            threshold=rules.threshold,
            margin=rules.margin,
            piece_min=rules.piece_min_score,
            consistency=rules.consistency,
            min_speech=rules.min_speech,
        )
        out["results"][bar] = {
            "threshold": round(rules.threshold, 3),
            **{
                name: {
                    "speakers": _count([judge(c, sc, setting, rules) for c in clusters]),
                    "trials": _count(
                        [classify(s, p, rules.threshold, rules.margin) for p, s in scored[name]]
                    ),
                }
                for name, sc in scorers.items()
            },
        }
    # How close the taught people's speech is to their own voiceprint, and to the
    # closest other person's: names need the first high and well ahead of the second.
    out["closeness"] = []
    for i, user in enumerate(taught, 1):
        row: dict[str, Any] = {"person": i}
        for name in sets:
            mine = [s for p, s in scored[name] if p == f"u:{user}"]
            row["trials"] = len(mine)
            if mine and user in sets[name]:
                row[name] = {
                    "own": round(float(np.mean([s[user] for s in mine])), 3),
                    "closest_other": round(
                        float(
                            np.mean(
                                [max((x for u, x in s.items() if u != user), default=0.0)
                                 for s in mine]
                            )
                        ),
                        3,
                    ),
                }  # fmt: skip
        out["closeness"].append(row)
    return out


def key_meetings(
    db: Session, storage: Storage, settings: Settings, cid: uuid.UUID, number: int | None
) -> dict[int, Any]:
    """{block number: a meeting of that block's clean labelled speech, one speaker per
    key person}."""
    from smriti_backend.conversations.models import TrackSource
    from smriti_backend.speaker_id.answer_key import MeetingKey
    from smriti_backend.speaker_id.matching import ORGANIZATION, rules_for
    from smriti_worker import key_eval
    from smriti_worker.speakers import SpeakerAudio
    from smriti_worker.voice_eval import Line, Meeting

    key = key_eval._load(db, cid, number)
    if key is None or not key.labelled:
        return {}
    spans = key_eval.exclusive_spans(
        key_eval.key_spans(key.lines, key.labelled, key_eval._voiced(db))
    )
    reader = SpeakerAudio(db, storage, cid)
    audio = {src: pcm for src in reader.tracks if (pcm := reader.pcm(src)) is not None}
    by_block: dict[int, list[Line]] = defaultdict(list)
    for sp in spans:
        source = TrackSource(sp.source)
        if source not in audio:
            continue
        part = audio[source][
            sp.start_ms * key_eval.SAMPLE_RATE // 1000 : sp.end_ms * key_eval.SAMPLE_RATE // 1000
        ]
        by_block[sp.start_ms // key_eval.BLOCK_MS].append(
            Line(
                uuid.uuid4(),
                sp.start_ms,
                sp.end_ms,
                source,
                sp.person,
                sp.person,
                key_eval.quality_ok(part, settings),
            )
        )
    rules = rules_for(db, cid, ORGANIZATION, settings)
    return {
        n: Meeting(0, cid, MeetingKey(cid, cid, [], {}), lines, audio, None, rules)
        for n, lines in sorted(by_block.items())
    }


def other_meetings(
    db: Session, org: uuid.UUID, cid: uuid.UUID, taught: Sequence[uuid.UUID]
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Meetings where a taught person was confirmed by name, newest first: those that
    never taught any of them, and those that did."""
    from smriti_backend.conversations.models import Conversation, SpeakerName
    from smriti_backend.speaker_id.models import VoiceProfileUpdate

    ids = db.scalars(
        select(Conversation.id)
        .where(
            Conversation.organization_id == org,
            Conversation.id != cid,
            exists().where(
                SpeakerName.conversation_id == Conversation.id,
                or_(*(SpeakerName.user_id == u for u in taught)),
            ),
        )
        .order_by(Conversation.created_at.desc())
    ).all()
    used = set(
        db.scalars(
            select(VoiceProfileUpdate.conversation_id).where(
                VoiceProfileUpdate.user_id.in_(taught), VoiceProfileUpdate.applied.is_(True)
            )
        )
    )
    return [i for i in ids if i not in used], [i for i in ids if i in used]


def handle(
    payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage, settings: Settings
) -> dict[str, Any] | None:
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.speaker_id.matching import ATTENDEES, ORGANIZATION, rules_for
    from smriti_worker.key_eval import _store
    from smriti_worker.voice_eval import Embedder, load_meeting

    cid, number = uuid.UUID(payload["conversation_id"]), int(payload["key_number"])
    model = f"sherpa-onnx:{settings.diarization_embedding_model.stem}"

    def bars(db: Session, meeting: uuid.UUID) -> dict[str, Rules]:
        return {
            "no_attendees": rules_for(db, meeting, ORGANIZATION, settings),
            "attendees": rules_for(db, meeting, ATTENDEES, settings),
        }

    with sessions() as db:
        org = db.get(Conversation, cid).organization_id  # type: ignore[union-attr]
        sets, taught = print_sets(db, settings, org, model, cid, f"answer key v{number}")
        if not taught:
            return None
        blocks = key_meetings(db, storage, settings, cid, number)
        key_bars = bars(db, cid)
        fresh, used = other_meetings(db, org, cid, taught)
    e = Embedder(settings.diarization_embedding_model, settings.voice_eval_threads)
    result: dict[str, Any] = {
        "key_number": number,
        "people_taught": len(taught),
        "enrolled_prints": len(sets["enrolled"]),
        "production_uses": "after" if settings.speaker_match_use_learned else "enrolled",
        "blocks": [],
        "other_meetings_found": len(fresh),
        "other_meetings_used_for_learning": len(used),
        "meetings": [],
    }
    for i, (n, m) in enumerate(blocks.items(), 1):
        report(sessions, STAGE, cid, "blocks", i, len(blocks))
        row = {"from_minute": n * 5, "taught": n % 2 == 0}
        result["blocks"].append({**row, **evaluate(m, e, sets, taught, key_bars, settings)})
        _log("BLOCK", {"key_number": number, **result["blocks"][-1]})
    del blocks
    todo = [(i, False) for i in fresh] or [(i, True) for i in used[:USED_MEETINGS]]
    for i, (other, was_used) in enumerate(todo, 1):
        if len(result["meetings"]) >= OTHER_MEETINGS:
            break
        report(sessions, STAGE, cid, "meetings", i, min(len(todo), OTHER_MEETINGS))
        m = load_meeting(sessions, storage, settings, other)
        spoke = {x.person for x in m.lines if x.clean} if m else set()
        if m is None or not spoke & {f"u:{u}" for u in taught}:
            continue
        with sessions() as db:
            day = db.get(Conversation, other).created_at.date().isoformat()  # type: ignore[union-attr]
            other_bars = bars(db, other)
        row = {"day": day, "used_for_learning": was_used}
        result["meetings"].append({**row, **evaluate(m, e, sets, taught, other_bars, settings)})
        _log("MEETING", {"key_number": number, **result["meetings"][-1]})
    _log("DONE", {k: v for k, v in result.items() if k not in ("blocks", "meetings")})
    _store(sessions, cid, number, "voiceprints", result, payload.get("requested_by"))
    return result


def _log(section: str, data: dict[str, Any]) -> None:
    logger.info(
        "VOICEPRINT CHECK %s %s", section, json.dumps(data, sort_keys=True, separators=(",", ":"))
    )
