"""The search golden set: questions with the transcript segments that answer them.

    eval/golden/qa/<question id>.json     (format: golden/qa/question.schema.json)

Each question runs through the real search (`smriti_backend.search.service`, the
same hybrid ranking, embeddings and permissions as GET /search) as the user it
names, and is scored on the segments the expected answer is in:

- recall@k: the share of the expected segments inside the top k results' chunks,
  averaged over questions;
- MRR: the mean of 1 / rank of the first result holding an expected segment
  (0 if none in the top 10).

Drafts ("reference_status": "draft") are skipped unless asked for. Results go to
eval/results/qa/<UTC time>-<commit>.json with the search configuration.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.llm.embeddings import EmbeddingGateway
from smriti_backend.search.service import Filters, search
from smriti_backend.settings import Settings
from smriti_eval.asr_eval import git_info
from smriti_eval.coverage import coverage
from smriti_eval.golden import GoldenError

QA_DIR = Path(__file__).resolve().parents[2] / "golden" / "qa"
RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "qa"
DEPTHS = (5, 10)


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    as_user: str
    status: str
    expected: list[dict[str, Any]]
    filters: dict[str, Any]
    # False: nothing in the meetings answers it; the agent must say "unknown".
    answerable: bool = True

    @property
    def expected_ids(self) -> set[str]:
        return {str(e["segment_id"]) for e in self.expected}


def load_question(path: Path) -> Question:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldenError(f"{path.name}: unreadable: {exc}") from exc
    for key in ("question", "as_user", "reference_status", "expected"):
        if key not in data:
            raise GoldenError(f"{path.name}: missing {key!r}")
    if data["reference_status"] not in ("draft", "verified"):
        raise GoldenError(f"{path.name}: reference_status must be draft or verified")
    answerable = data.get("answerable", True)
    if not isinstance(answerable, bool):
        raise GoldenError(f"{path.name}: answerable must be true or false")
    if not isinstance(data["expected"], list) or any(
        not isinstance(e, dict) or "segment_id" not in e for e in data["expected"]
    ):
        raise GoldenError(f"{path.name}: expected must be a list of {{segment_id: ...}}")
    if answerable and not data["expected"]:
        raise GoldenError(f"{path.name}: expected needs at least one segment_id")
    if not answerable and data["expected"]:
        raise GoldenError(f"{path.name}: an unanswerable question expects no segments")
    return Question(
        id=data.get("id", path.stem),
        question=data["question"],
        as_user=data["as_user"],
        status=data["reference_status"],
        expected=data["expected"],
        filters=data.get("filters", {}),
        answerable=answerable,
    )


def load_all(root: Path = QA_DIR) -> list[Question]:
    if not root.exists():
        return []
    return [
        load_question(p) for p in sorted(root.glob("*.json")) if not p.name.endswith(".schema.json")
    ]


def filters_of(raw: dict[str, Any]) -> Filters:
    def day(value: object) -> date | None:
        return date.fromisoformat(str(value)) if value else None

    return Filters(
        date_from=day(raw.get("date_from")),
        date_to=day(raw.get("date_to")),
        speaker=raw.get("speaker"),
        conversation_id=raw.get("conversation_id"),
        workspace_id=raw.get("workspace_id"),
        person_id=raw.get("person_id"),
    )


def score(expected: set[str], ranked_segments: Sequence[Sequence[str]]) -> dict[str, float]:
    """recall@k and reciprocal rank for one question's ranked results (each result
    given as the segment ids of its chunk)."""
    out: dict[str, float] = {}
    for k in DEPTHS:
        found = {s for chunk in ranked_segments[:k] for s in chunk} & expected
        out[f"recall@{k}"] = len(found) / len(expected)
    first = next(
        (
            rank
            for rank, chunk in enumerate(ranked_segments[: max(DEPTHS)], 1)
            if set(chunk) & expected
        ),
        None,
    )
    out["rr"] = 1 / first if first else 0.0
    return out


def run(
    questions: Sequence[Question],
    db: Session,
    embeddings: EmbeddingGateway | None,
    settings: Settings,
    *,
    results_dir: Path = RESULTS_DIR,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[dict[str, Any], Path]:
    started = now()
    per_question = []
    for q in questions:
        if not q.answerable:
            continue  # nothing to find: scored by the answers suite only
        user = db.scalars(select(User).where(User.username == q.as_user)).first()
        if user is None:
            raise GoldenError(f"{q.id}: no user {q.as_user!r} in this database")
        results = search(
            db,
            user,
            q.question,
            filters=filters_of(q.filters),
            limit=max(DEPTHS),
            candidates=settings.search_candidates,
            rrf_k=settings.search_rrf_k,
            min_similarity=settings.search_vector_min_similarity,
            embeddings=embeddings,
        )
        ranked = [h.chunk.segment_ids for h in results.hits]
        per_question.append(
            {
                "id": q.id,
                "question": q.question,
                "reference_status": q.status,
                "mode": results.mode.value,
                **score(q.expected_ids, ranked),
                "top": [
                    {
                        "chunk_id": str(h.chunk.id),
                        "segment_ids": h.chunk.segment_ids,
                        "keyword_rank": h.keyword_rank,
                        "vector_rank": h.vector_rank,
                    }
                    for h in results.hits
                ],
            }
        )
    n = len(per_question) or 1
    totals = {
        f"recall@{k}": round(sum(q[f"recall@{k}"] for q in per_question) / n, 4) for k in DEPTHS
    }
    totals["mrr"] = round(sum(q["rr"] for q in per_question) / n, 4)
    totals["questions"] = len(per_question)
    git = git_info(Path(__file__).resolve().parent)
    result = {
        "suite": "qa",
        "golden_coverage": coverage(),
        "run_at": started.isoformat(),
        "git": git,
        "config": {
            "embedder": embeddings.model_name if embeddings else None,
            **{
                k: str(v)
                for k, v in settings.model_dump().items()
                if k.startswith(("search_", "embedding_"))
            },
        },
        "totals": totals,
        "questions": per_question,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    path = results_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, path


def format_table(result: dict[str, Any]) -> str:
    rows = [["question", "status", "mode", "recall@5", "recall@10", "rr"]]
    rows += [
        [
            q["id"],
            q["reference_status"],
            q["mode"],
            f"{q['recall@5']:.2f}",
            f"{q['recall@10']:.2f}",
            f"{q['rr']:.2f}",
        ]
        for q in result["questions"]
    ]
    t = result["totals"]
    rows.append(
        ["TOTAL", "", "", f"{t['recall@5']:.3f}", f"{t['recall@10']:.3f}", f"MRR {t['mrr']:.3f}"]
    )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)
