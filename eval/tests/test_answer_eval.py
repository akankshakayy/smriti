"""The answers suite: scoring of cited answers and "unknown", the golden format's
`answerable` flag, and a run (with a stub agent: no LLM). Synthetic data only."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.service import create_local_user
from smriti_backend.qa.agent import QAResult
from smriti_backend.qa.claims import Claim
from smriti_backend.qa.models import QuestionStatus
from smriti_backend.settings import Settings
from smriti_eval import answer_eval, qa_eval
from smriti_eval.golden import GoldenError


def q(qid: str, expected: list[str], answerable: bool = True) -> qa_eval.Question:
    return qa_eval.Question(
        qid, f"question {qid}", "evaluser", "verified", [{"segment_id": s} for s in expected], {},
        answerable,
    )  # fmt: skip


def test_scores_for_answered_and_unanswerable_questions() -> None:
    right = answer_eval.Scored(True, ["a", "x"]).score(q("1", ["a", "b"]))
    assert right == {"answered": 1.0, "cites_expected": 1.0, "citation_precision": 0.5}
    unknown = answer_eval.Scored(False, []).score(q("2", ["a"]))
    assert unknown == {"answered": 0.0, "cites_expected": 0.0, "citation_precision": None}
    assert answer_eval.Scored(False, []).score(q("3", [], False)) == {"correct_unknown": 1.0}
    assert answer_eval.Scored(True, ["a"]).score(q("4", [], False)) == {"correct_unknown": 0.0}


def test_golden_questions_may_be_unanswerable_but_then_expect_nothing(tmp_path: Path) -> None:
    def write(name: str, **data: object) -> None:
        base = {"question": "Who approved the bonus?", "as_user": "u", "reference_status": "draft"}
        (tmp_path / f"{name}.json").write_text(json.dumps({**base, **data}))

    write("ok", answerable=False, expected=[])
    [loaded] = qa_eval.load_all(tmp_path)
    assert loaded.answerable is False and loaded.expected == []

    write("bad", answerable=False, expected=[{"segment_id": str(uuid.uuid4())}])
    with pytest.raises(GoldenError, match="unanswerable"):
        qa_eval.load_all(tmp_path)
    (tmp_path / "bad.json").unlink()
    write("empty", expected=[])
    with pytest.raises(GoldenError, match="at least one"):
        qa_eval.load_all(tmp_path)


class StubAgent:
    """Answers by question id: cites `seg-a` for "1", "unknown" otherwise."""

    def answer(self, user_id: uuid.UUID, question: str, **_: object) -> QAResult:
        if question.endswith("1"):
            claim = Claim("Budget review is on Friday.", ["R1"], ["seg-a"], "supported")
            return QAResult(uuid.uuid4(), QuestionStatus.ANSWERED, [claim])
        return QAResult(
            uuid.uuid4(),
            QuestionStatus.UNKNOWN,
            dropped=[{"text": "a guess", "reason": "cites no meeting passage"}],
        )


@pytest.mark.integration
def test_run_writes_scores_and_skips_nothing(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    with sessions.begin() as db:
        create_local_user(db, username="evaluser", password="x" * 12)
    questions = [q("1", ["seg-a"]), q("2", ["seg-b"]), q("3", [], answerable=False)]

    result, path = answer_eval.run(
        questions,
        sessions,
        StubAgent(),  # type: ignore[arg-type]
        Settings(),
        model="fake-llm:test",
        results_dir=tmp_path,
        now=lambda: datetime(2026, 11, 22, tzinfo=UTC),
    )

    assert result["totals"] == {
        "answer_rate": 0.5,
        "cites_expected": 0.5,
        "citation_precision": 1.0,
        "unknown_accuracy": 1.0,
        "dropped_per_question": pytest.approx(0.6667, abs=1e-3),
        "questions": 3,
        "unanswerable": 1,
    }
    assert result["config"]["model"] == "fake-llm:test"
    assert result["config"]["prompts"] == "qa.plan@1;qa.answer@1;qa.verify@1"
    assert path.name.startswith("20261122T000000Z-")
    assert json.loads(path.read_text())["suite"] == "answers"
    assert "TOTAL" in answer_eval.format_table(result)
    with pytest.raises(GoldenError, match="no user"):
        answer_eval.run(
            [qa_eval.Question("x", "q", "nobody", "verified", [{"segment_id": "s"}], {})],
            sessions,
            StubAgent(),  # type: ignore[arg-type]
            Settings(),
            model="m",
            results_dir=tmp_path,
        )
