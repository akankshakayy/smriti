"""The golden data pack (plan 10.9): drafts for a person to correct, one folder per
meeting listed in eval/golden/selected.txt.

    eval/golden/pack/<conversation id>/
      README.md            exactly what to check and correct, step by step
      transcript/          the ASR golden sample draft (meta.json, audio/,
                           reference_transcript.txt, reference_turns.tsv)
      summary.json         the pipeline's summary, every item with its cited lines
      action_points.json   the action points golden file draft (actions format)
      questions/q1..q6.json  Q&A golden question drafts (qa format): 5 the meeting
                           answers, 1 it does not

Everything here is meeting content: git ignores it (eval/golden/**), and
`make eval-sync` backs it up to Eko's server. An existing folder is never
overwritten, because it may already hold corrections.
"""

import json
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.models import (
    ActionExtraction,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    ActionPointDependency,
)
from smriti_backend.auth.models import User
from smriti_backend.context.transcript import load_transcript
from smriti_backend.conversations.models import Conversation, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.llm import LLMGateway, get_prompt
from smriti_backend.qa.claims import parse_object
from smriti_backend.storage import Storage
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem
from smriti_eval.drafts import write_draft

GOLDEN = Path(__file__).resolve().parents[2] / "golden"
SELECTED = GOLDEN / "selected.txt"
PACK = GOLDEN / "pack"
QUESTIONS = 6
QUESTIONS_PROMPT = ("golden.questions", 1)

MEETING_README = """# Golden data pack: {title}

Conversation `{cid}` · generated {generated} · **every file here is a DRAFT made by the pipeline**

Correct each part, then set `"reference_status": "verified"` (or, for the transcript,
in `transcript/meta.json`) and move it to its golden folder, as below. Only verified
files are scored by `make eval`. Run `make eval-sync` afterwards to back them up.

## 1. Transcript: `transcript/`

1. Listen to `transcript/audio/` while reading `reference_transcript.txt`.
2. Fix every word to what was really said, in the script it was said in (Hindi in
   Devanagari or Roman as spoken; keep English words in Roman). Do not "improve" grammar.
3. Mark words you truly cannot hear as `[inaudible]`. Keep the `[track start-end]` prefixes.
4. In `reference_turns.tsv`, fix who speaks when: one row per turn, real names are NOT
   needed. Use `Speaker 1`, `Speaker 2`, … consistently across the meeting.
5. In `meta.json`, set `"reference_status": "verified"`. Then move the folder to
   `eval/golden/asr/<a-short-name>/`.

## 2. Summary: `summary.json`

For each item: is it true, important and correctly cited? Delete wrong items, fix the
text, add missing decisions, commitments and action items (with the segment ids of
the lines that say them), and make sure an owner or deadline is only filled when
the lines say it. Set `"reference_status": "verified"`. It's kept here until the
summary golden set (plan 9.1) has its runner.

## 3. Action points: `action_points.json`

1. Delete anything that is not a task someone must do after the meeting.
2. Add every missing one, with `segment_ids` (and `quotes`) of the lines that say it.
3. `assignees`: names exactly as said, or the speaker label (`"Speaker 2"`) when a
   speaker committed themselves; `[]` if nobody was named. Never guess a name.
4. `deadline_phrase`: exactly as said (`"by Friday"`), or `null`. Not a date.
5. `blocked_by`: keys of other action points it waits on, only if the meeting says so.
6. Set `"reference_status": "verified"`, then move the file to
   `eval/golden/actions/meetings/{cid}.json`.

## 4. Questions: `questions/q1.json` … `q{questions}.json`

Five should be answered by the meeting, one should not (`"answerable": false`).

1. Is it a question someone would really ask? Reword it if not; keep it short.
2. `expected`: exactly the segments that contain the answer: add missing ones, remove
   ones that don't. Each entry keeps its `text` so it can be found again later.
3. For the unanswerable one, check the meeting really does not answer it.
4. Set `"reference_status": "verified"` and move the file to `eval/golden/qa/`.

The transcript segment ids are listed with their text in `segments.tsv`.
"""

TOP_README = """# Golden data packs (drafts to correct)

Each folder is one meeting from `eval/golden/selected.txt` (one conversation id per
line; `#` starts a comment). Make or refresh the packs with:

    make golden-pack

An existing folder is never overwritten. Delete it first to regenerate it.
Open each folder's README.md: it says exactly what to correct and where each
corrected file goes. Nothing here is committed (meeting content); `make eval-sync`
backs it up to Eko's server.
"""


def read_selected(path: Path = SELECTED) -> list[uuid.UUID]:
    if not path.exists():
        return []
    ids = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            ids.append(uuid.UUID(line))
    return ids


def _segments(db: Session, cid: uuid.UUID) -> list[TranscriptSegment]:
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(
                TranscriptSegment.conversation_id == cid,
                TranscriptSegment.transcript_id.in_(current_transcript_ids()),
            )
            .order_by(TranscriptSegment.start_ms)
        )
    )


def _summary(db: Session, cid: uuid.UUID, texts: dict[str, str]) -> dict[str, Any]:
    summary = db.scalars(
        select(Summary).where(
            Summary.conversation_id == cid, Summary.transcript_id.in_(current_transcript_ids())
        )
    ).first()
    items = []
    if summary is not None:
        for item in db.scalars(
            select(SummaryItem)
            .where(SummaryItem.summary_id == summary.id)
            .order_by(SummaryItem.position)
        ):
            segs = [
                str(s)
                for s in db.scalars(
                    select(SummaryCitation.segment_id)
                    .where(SummaryCitation.item_id == item.id)
                    .order_by(SummaryCitation.position)
                )
            ]
            items.append(
                {
                    "kind": item.kind.value,
                    "text": item.text,
                    "owner": item.owner,
                    "due": item.due,
                    "segment_ids": segs,
                    "cited_text": [texts.get(s, "") for s in segs],
                }
            )
    return {
        "conversation_id": str(cid),
        "reference_status": "draft",
        "source": summary.prompt_version if summary else None,
        "items": items,
    }


def _actions(db: Session, cid: uuid.UUID, texts: dict[str, str]) -> dict[str, Any]:
    points = list(
        db.scalars(
            select(ActionPoint)
            .where(ActionPoint.origin_conversation_id == cid)
            .order_by(ActionPoint.created_at)
        )
    )
    keys = {p.id: f"a{i}" for i, p in enumerate(points, start=1)}
    out = []
    for p in points:
        people = [
            a.speaker_label if not a.confirmed and a.speaker_label else a.display_name
            for a in db.scalars(
                select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == p.id)
            )
        ]
        deadline = db.scalars(
            select(ActionPointDeadline).where(
                ActionPointDeadline.action_point_id == p.id,
                ActionPointDeadline.stated_as.is_not(None),
            )
        ).first()
        blocked = [
            keys[b]
            for b in db.scalars(
                select(ActionPointDependency.blocked_by_id).where(
                    ActionPointDependency.action_point_id == p.id
                )
            )
            if b in keys
        ]
        out.append(
            {
                "key": keys[p.id],
                "title": p.title,
                "assignees": people,
                "deadline_phrase": deadline.stated_as if deadline else None,
                "blocked_by": blocked,
                "segment_ids": p.evidence_segment_ids,
                "quotes": [texts.get(s, "") for s in p.evidence_segment_ids],
            }
        )
    extracted = db.scalars(
        select(ActionExtraction.prompt_version).where(ActionExtraction.conversation_id == cid)
    ).first()
    return {
        "id": f"meeting-{str(cid)[:8]}",
        "conversation_id": str(cid),
        "reference_status": "draft",
        "action_points": out,
        "notes": f"Draft from the pipeline ({extracted or 'no extraction yet: add them by hand'}).",
    }


def _questions(
    db: Session, cid: uuid.UUID, owner: User, gateway: LLMGateway
) -> tuple[list[dict[str, Any]], str | None]:
    meeting = load_transcript(db, owner, cid)
    if meeting is None:
        return [], "no transcript"
    lines = {f"S{i}": x for i, x in enumerate(meeting.lines, start=1)}
    prompt = get_prompt(*QUESTIONS_PROMPT).render(
        transcript="\n".join(escape(x.render(ref)) for ref, x in lines.items()),
        count=str(QUESTIONS),
        answerable=str(QUESTIONS - 1),
    )
    try:
        reply = parse_object(
            gateway.complete_json(prompt, purpose="golden.questions", conversation_id=cid).text
        )
    except Exception as exc:  # noqa: BLE001  (a draft pack is still useful without questions)
        return [], f"{type(exc).__name__}: {exc}"
    segs = {str(s.id): s for s in _segments(db, cid)}
    out = []
    for i, q in enumerate(reply.get("questions") or [], start=1):
        if not isinstance(q, dict) or not isinstance(q.get("question"), str):
            continue
        refs = [
            str(r).strip("[] ").upper()
            for r in (q.get("citations") or [])
            if isinstance(r, str | int)
        ]
        expected = []
        for ref in refs:
            line = lines.get(ref if ref.startswith("S") else f"S{ref}")
            if line and line.segment_id in segs:
                s = segs[line.segment_id]
                expected.append(
                    {
                        "segment_id": line.segment_id,
                        "conversation_id": str(cid),
                        "start_ms": s.start_ms,
                        "text": s.text,
                    }
                )
        answerable = q.get("answerable") is not False
        out.append(
            {
                "id": f"{str(cid)[:8]}-q{i}",
                "question": q["question"],
                "as_user": owner.username,
                "reference_status": "draft",
                "answerable": answerable and bool(expected),
                "expected": expected if answerable else [],
                "notes": f"Draft answer from the model: {q.get('answer')!r}. "
                "Check it against the lines.",
            }
        )
    return out[:QUESTIONS], None


def build_pack(
    ids: Sequence[uuid.UUID],
    sessions: sessionmaker[Session],
    storage: Storage,
    gateway: LLMGateway,
    out: Path = PACK,
    generated: str = "",
) -> list[tuple[uuid.UUID, str]]:
    """Write one draft folder per meeting. Returns (id, what happened) per meeting."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "README.md").write_text(TOP_README, encoding="utf-8")
    report = []
    for cid in ids:
        folder = out / str(cid)
        if folder.exists():
            report.append((cid, "skipped: folder exists (it may hold corrections)"))
            continue
        with sessions() as db:
            conversation = db.get(Conversation, cid)
            if conversation is None:
                report.append((cid, "skipped: no such meeting"))
                continue
            owner = db.get(User, conversation.owner_id)
            segments = _segments(db, cid)
            if not segments or owner is None:
                report.append((cid, "skipped: no transcript yet"))
                continue
            texts = {str(s.id): s.text for s in segments}
            folder.mkdir(parents=True)
            title = conversation.title
            summary = _summary(db, cid, texts)
            actions = _actions(db, cid, texts)
            questions, problem = _questions(db, cid, owner, gateway)
            (folder / "segments.tsv").write_text(
                "segment_id\tstart_ms\tend_ms\tspeaker\ttext\n"
                + "".join(
                    "\t".join(
                        [
                            str(s.id),
                            str(s.start_ms),
                            str(s.end_ms),
                            s.speaker_label or "",
                            " ".join(s.text.split()),
                        ]
                    )
                    + "\n"
                    for s in segments
                ),
                encoding="utf-8",
            )
        write_draft(cid, "transcript", sessions, storage, root=folder)
        (folder / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (folder / "action_points.json").write_text(
            json.dumps(actions, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (folder / "questions").mkdir()
        for i, q in enumerate(questions, start=1):
            (folder / "questions" / f"q{i}.json").write_text(
                json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if problem or len(questions) < QUESTIONS:
            (folder / "questions" / "TODO.md").write_text(
                f"Only {len(questions)} question drafts could be made "
                f"({problem or 'the model gave fewer'}). "
                f"Write the rest by hand in the same format.\n",
                encoding="utf-8",
            )
        (folder / "README.md").write_text(
            MEETING_README.format(title=title, cid=cid, generated=generated, questions=QUESTIONS),
            encoding="utf-8",
        )
        report.append(
            (
                cid,
                f"written: {len(summary['items'])} summary items, "
                f"{len(actions['action_points'])} action points, {len(questions)} questions",
            )
        )
    return report
