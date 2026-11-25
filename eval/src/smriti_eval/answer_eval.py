"""The answers suite: the Q&A agent on the question golden set (the same files as
the search suite, eval/golden/qa/<id>.json).

Each question is answered by the real agent (`smriti_backend.qa.agent`: plan,
search, context, answer, verify, through the real LLM gateway), as the user it
names, so permissions apply. Scores:

- answer_rate: answerable questions that got an answer (not "unknown");
- cites_expected: answerable questions whose answer cites at least one of the
  expected segments (the answer rests on the right lines);
- citation_precision: of the segments an answer cites, the share among the
  expected ones, averaged over answered questions (low = it cites lines the
  reference does not list: check them, the reference may be incomplete);
- unknown_accuracy: unanswerable questions ("answerable": false) answered
  "unknown", the rule-3 check: no evidence, no answer;
- dropped: statements the checks or the verifier left out, per question.

Drafts are skipped unless asked for. Results go to
eval/results/answers/<UTC time>-<commit>.json with the model and prompt versions.
"""

import json
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import User
from smriti_backend.qa.agent import QAAgent, QAConfig
from smriti_backend.qa.models import QuestionStatus
from smriti_backend.settings import Settings
from smriti_eval.asr_eval import git_info
from smriti_eval.coverage import coverage
from smriti_eval.golden import GoldenError
from smriti_eval.qa_eval import Question

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "answers"


@dataclass(frozen=True)
class Scored:
    answered: bool
    cited: list[str]

    def score(self, q: Question) -> dict[str, float | None]:
        expected = q.expected_ids
        hits = set(self.cited) & expected
        if not q.answerable:
            return {"correct_unknown": 0.0 if self.answered else 1.0}
        return {
            "answered": 1.0 if self.answered else 0.0,
            "cites_expected": 1.0 if hits else 0.0,
            "citation_precision": (
                round(len(hits) / len(set(self.cited)), 4) if self.answered and self.cited else None
            ),
        }


def _mean(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(sum(kept) / len(kept), 4) if kept else None


def totals(per_question: Sequence[dict[str, Any]]) -> dict[str, Any]:
    answerable = [q for q in per_question if q["answerable"]]
    unanswerable = [q for q in per_question if not q["answerable"]]
    return {
        "answer_rate": _mean([q["answered"] for q in answerable]),
        "cites_expected": _mean([q["cites_expected"] for q in answerable]),
        "citation_precision": _mean([q["citation_precision"] for q in answerable]),
        "unknown_accuracy": _mean([q["correct_unknown"] for q in unanswerable]),
        "dropped_per_question": _mean([float(q["dropped"]) for q in per_question]),
        "questions": len(per_question),
        "unanswerable": len(unanswerable),
    }


def run(
    questions: Sequence[Question],
    sessions: sessionmaker[Session],
    agent: QAAgent,
    settings: Settings,
    *,
    model: str,
    provider: str | None = None,
    results_dir: Path = RESULTS_DIR,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[dict[str, Any], Path]:
    started = now()
    per_question = []
    for q in questions:
        with sessions() as db:
            user = db.scalars(select(User).where(User.username == q.as_user)).first()
            if user is None:
                raise GoldenError(f"{q.id}: no user {q.as_user!r} in this database")
            user_id = user.id
        scope = q.filters.get("conversation_id")
        began = time.monotonic()
        result = agent.answer(
            user_id, q.question, conversation_id=uuid.UUID(scope) if scope else None
        )
        cited = [s for claim in result.claims for s in claim.cites]
        answered = result.status == QuestionStatus.ANSWERED
        per_question.append(
            {
                "id": q.id,
                "question": q.question,
                "reference_status": q.status,
                "answerable": q.answerable,
                "status": result.status.value,
                **{"answered": None, "cites_expected": None, "citation_precision": None},
                "correct_unknown": None,
                **Scored(answered, cited).score(q),
                "dropped": len(result.dropped),
                "seconds": round(time.monotonic() - began, 1),
                "run_id": str(result.run_id),
                "claims": [c.to_dict() for c in result.claims],
                "dropped_claims": result.dropped,
                "searches": result.searches,
            }
        )
    git = git_info(Path(__file__).resolve().parent)
    result_doc = {
        "suite": "answers",
        "golden_coverage": coverage(),
        "run_at": started.isoformat(),
        "git": git,
        "config": {
            "provider": provider or settings.llm_provider,
            "model": model,
            "prompts": QAConfig.from_settings(settings).prompt_version,
            **{
                k: str(v)
                for k, v in settings.model_dump().items()
                if k.startswith(("qa_", "search_", "context_", "embedding_"))
            },
        },
        "totals": totals(per_question),
        "questions": per_question,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    path = results_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}.json"
    path.write_text(json.dumps(result_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return result_doc, path


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def format_table(result: dict[str, Any]) -> str:
    rows = [["question", "status", "answer", "cites exp.", "precision", "unknown ok", "dropped"]]
    for q in result["questions"]:
        rows.append(
            [
                q["id"],
                q["reference_status"],
                q["status"],
                _fmt(q["cites_expected"]),
                _fmt(q["citation_precision"]),
                _fmt(q["correct_unknown"]),
                str(q["dropped"]),
            ]
        )
    t = result["totals"]
    rows.append(
        [
            "TOTAL",
            "",
            f"rate {_fmt(t['answer_rate'])}",
            _fmt(t["cites_expected"]),
            _fmt(t["citation_precision"]),
            _fmt(t["unknown_accuracy"]),
            _fmt(t["dropped_per_question"]),
        ]
    )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)
