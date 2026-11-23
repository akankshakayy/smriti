"""Plan 10.9: the golden data pack: one draft folder per selected meeting, with a
README saying what to correct; existing folders are never overwritten."""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions.models import (
    Acceptance,
    ActionPoint,
    ActionPointAssignee,
    ActionPointDeadline,
    DeadlineSource,
)
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.llm.testing import fake_gateway
from smriti_backend.storage import LocalFileStorage
from smriti_eval import golden_pack
from smriti_eval.golden import load_sample

from .test_drafts import make_diarized_conversation

pytestmark = pytest.mark.integration


def test_selected_ids_ignore_comments(tmp_path: Path) -> None:
    cid = uuid.uuid4()
    path = tmp_path / "selected.txt"
    path.write_text(f"# meetings to correct\n\n{cid}  # the budget review\n")
    assert golden_pack.read_selected(path) == [cid]
    assert golden_pack.read_selected(tmp_path / "missing.txt") == []


def test_a_pack_holds_every_draft_and_says_what_to_correct(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path / "storage")
    cid = make_diarized_conversation(sessions, storage)
    with sessions.begin() as db:
        segs = db.scalars(select(TranscriptSegment).order_by(TranscriptSegment.start_ms)).all()
        point = ActionPoint(
            title="Discuss the budget",
            origin_conversation_id=cid,
            evidence_segment_ids=[str(segs[1].id)],
        )
        db.add(point)
        db.flush()
        db.add(
            ActionPointAssignee(
                action_point_id=point.id,
                display_name="unconfirmed (Speaker 1)",
                speaker_label="Speaker 1",
                evidence_segment_ids=[],
            )
        )
        db.add(
            ActionPointDeadline(
                action_point_id=point.id,
                source=DeadlineSource.STATED,
                stated_as="पहले",
                evidence_segment_ids=[str(segs[2].id)],
                acceptance=Acceptance.BINDING,
                active=True,
            )
        )
    questions = {
        "questions": [
            {"question": f"Question {i}?", "answerable": True, "answer": "x", "citations": ["S2"]}
            for i in range(5)
        ]
        + [
            {
                "question": "Who approved the bonus?",
                "answerable": False,
                "answer": None,
                "citations": [],
            }
        ]
    }
    gateway, client, _ = fake_gateway([questions])
    out = tmp_path / "pack"

    [(got, what)] = golden_pack.build_pack([cid], sessions, storage, gateway, out, "2026-11-23")
    assert got == cid and what.startswith("written: 0 summary items, 1 action points, 6 questions")
    folder = out / str(cid)
    assert (out / "README.md").exists()
    readme = (folder / "README.md").read_text()
    assert (
        "DRAFT" in readme
        and "eval/golden/actions/meetings/" in readme
        and "eval/golden/qa/" in readme
    )
    assert load_sample(folder / "transcript").status == "draft"  # a loadable ASR sample
    actions = json.loads((folder / "action_points.json").read_text())
    assert actions["reference_status"] == "draft"
    assert actions["action_points"] == [
        {
            "key": "a1",
            "title": "Discuss the budget",
            "assignees": ["Speaker 1"],
            "deadline_phrase": "पहले",
            "blocked_by": [],
            "segment_ids": [str(segs[1].id)],
            "quotes": [segs[1].text],
        }
    ]
    qs = [json.loads((folder / "questions" / f"q{i}.json").read_text()) for i in range(1, 7)]
    assert [q["answerable"] for q in qs] == [True] * 5 + [False]
    assert qs[0]["expected"][0]["segment_id"] == str(segs[1].id) and qs[5]["expected"] == []
    assert all(q["reference_status"] == "draft" for q in qs)
    assert "segment_id\tstart_ms" in (folder / "segments.tsv").read_text()
    # The prompt saw the meeting as data, under the security rule.
    assert "Security rule" in client.calls[0][0]["content"]
    # A second run never overwrites (the folder may hold corrections).
    [(_, again)] = golden_pack.build_pack([cid], sessions, storage, gateway, out)
    assert again.startswith("skipped: folder exists")
