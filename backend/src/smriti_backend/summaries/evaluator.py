"""The summary evaluator (plan 9.2), run by the worker's `evaluate_summary` stage
right after `summarize`.

A separate prompt, `summary.evaluate@1` (a worker never grades its own work),
checks every item of the meeting's current summary against only the lines the
item cites. It sees the redacted view, the same text the summary was written
from. The verdicts:

- supported: kept;
- partial: shown with a "check this" marker;
- unsupported: hidden from employees (summary API, agent tool, context engine),
  kept in the database with the reason, and logged.

Each item stores its verdict, the reason and the evaluator's snapshot. The summary
stores its pass rate (supported / items) and when it was evaluated. An item the
evaluator gives no verdict for counts as unsupported (no evidence of support); a
reply with no verdict for any item of its batch is asked again once first (10.34).
Batches of `BATCH` items are checked `parallel` at a time (10.34: time, not tokens).
Evaluating an already evaluated summary does nothing.
"""

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.output import OutputSchemaError, check_schema
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.pii.service import redacted_texts
from smriti_backend.qa.claims import QAOutputError, parse_object
from smriti_backend.speaker_id.labels import speakers_of
from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem
from smriti_backend.summaries.speakers import (
    is_anonymous,
    mentions_name,
    names_anonymous,
    suggested_only_names,
)

logger = logging.getLogger(__name__)

EVALUATE_PROMPT = ("summary.evaluate", 3)  # + the speaker rule (10.67)
PROMPT_VERSION = f"{EVALUATE_PROMPT[0]}@{EVALUATE_PROMPT[1]}"
VERDICTS = ("supported", "partial", "unsupported")
BATCH = 15


class EvaluationOutputError(Exception):
    """The evaluator's reply is unusable (worth a retry)."""


class _Reply(BaseModel):
    model_config = ConfigDict(extra="allow")
    verdicts: list[Any] = []


def _verdicts(reply: str, ids: list[str]) -> dict[str, tuple[str, str]]:
    try:
        data = parse_object(reply)
        check_schema(_Reply, data)
    except (QAOutputError, OutputSchemaError) as exc:
        raise EvaluationOutputError(str(exc)) from exc
    out: dict[str, tuple[str, str]] = {}
    for entry in data.get("verdicts") or []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("item", "")).strip().strip("[]").upper()
        verdict = str(entry.get("verdict", "")).strip().lower()
        if key in ids and key not in out and verdict in VERDICTS:
            out[key] = (verdict, " ".join(str(entry.get("reason") or "").split())[:500])
    return out


def evaluate_summary(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    parallel: int = 1,
) -> float | None:
    """Evaluate the current summary's items. Returns the pass rate, or None if there
    is no summary, it has no items, or it was already evaluated."""
    with sessions() as db:
        summary = db.scalars(
            select(Summary).where(
                Summary.conversation_id == conversation_id,
                Summary.transcript_id.in_(current_transcript_ids()),
                Summary.replaced_at.is_(None),
            )
        ).first()
        if summary is None or summary.evaluated_at is not None:
            return None
        items = list(
            db.scalars(
                select(SummaryItem)
                .where(SummaryItem.summary_id == summary.id)
                .order_by(SummaryItem.position)
            )
        )
        cites: dict[uuid.UUID, list[uuid.UUID]] = {}
        for item_id, segment_id in db.execute(
            select(SummaryCitation.item_id, SummaryCitation.segment_id)
            .where(SummaryCitation.item_id.in_([i.id for i in items]))
            .order_by(SummaryCitation.position)
        ):
            cites.setdefault(item_id, []).append(segment_id)
        segments = {
            s.id: s
            for s in db.scalars(
                select(TranscriptSegment).where(
                    TranscriptSegment.id.in_([s for ids in cites.values() for s in ids])
                )
            )
        }
        texts = redacted_texts(db, segments.values())
        # Speakers as corrected (10.14), with the names people confirmed (10.67).
        labels = {
            sid: name or label for sid, (label, name) in speakers_of(db, segments.values()).items()
        }
        suggested = suggested_only_names(db, conversation_id)
        summary_id = summary.id
        # Items carried over with a person's edit (Summarize again) keep their verdict.
        work = [
            (i.id, i.kind.value, i.text, i.owner, i.due, cites.get(i.id, []))
            for i in items
            if i.verdict is None
        ]
    if not work:
        return None

    # 10.67, decided by code before any LLM call: an item naming an anonymous speaker,
    # or a person Smriti only suggested (not said in its lines), is unsupported.
    preset: dict[uuid.UUID, tuple[str, str, uuid.UUID | None]] = {}
    for item_id, _kind, text, owner, _due, segs in work:
        said = " ".join(texts.get(s, "") for s in segs)
        if (
            names_anonymous(text)
            or is_anonymous(owner)
            or any(
                mentions_name(f"{text} {owner or ''}", n) and not mentions_name(said, n)
                for n in suggested
            )
        ):
            preset[item_id] = ("unsupported", "names a speaker who is not confirmed", None)
    work = [w for w in work if w[0] not in preset]

    def check(batch: list[Any]) -> list[tuple[uuid.UUID, tuple[str, str, uuid.UUID | None]]]:
        ids = [f"I{n}" for n in range(1, len(batch) + 1)]
        blocks = []
        for key, (_, kind, text, owner, due, segs) in zip(ids, batch, strict=True):
            statement = (
                text + (f" Owner: {owner}." if owner else "") + (f" Due: {due}." if due else "")
            )
            evidence = "\n".join(
                f"<line>{escape(_line(segments[s], texts[s], labels[s]))}</line>"
                for s in segs
                if s in segments
            )
            blocks.append(
                f"<item id={quoteattr(key)} kind={quoteattr(kind)}>\n"
                f"<statement>{escape(statement)}</statement>\n"
                f"<evidence>\n{evidence or '(no lines)'}\n</evidence>\n</item>"
            )
        prompt = get_prompt(*EVALUATE_PROMPT).render(items="\n".join(blocks))
        context = [
            ContextItem("summary_item", str(b[0]), k) for k, b in zip(ids, batch, strict=True)
        ]
        for _attempt in range(2):
            completion = gateway.complete_json(
                prompt,
                purpose="summary.evaluate",
                conversation_id=conversation_id,
                context=context,
            )
            verdicts = _verdicts(completion.text, ids)
            if verdicts:
                break
            # No verdict for any item: a failed reply, not a judgement. Asked once more.
            logger.warning(
                "conversation %s: evaluator gave no verdicts, asking again", conversation_id
            )
        return [
            (
                item_id,
                (*verdicts.get(key, ("unsupported", "the evaluator gave no verdict")),
                 completion.snapshot_id),
            )
            for key, (item_id, *_rest) in zip(ids, batch, strict=True)
        ]  # fmt: skip

    batches = [work[i : i + BATCH] for i in range(0, len(work), BATCH)]
    results: dict[uuid.UUID, tuple[str, str, uuid.UUID | None]] = dict(preset)
    if batches:
        with ThreadPoolExecutor(max_workers=max(1, min(parallel, len(batches)))) as pool:
            results.update(
                (item_id, result) for done in pool.map(check, batches) for item_id, result in done
            )

    with sessions.begin() as db:
        summary = db.get(Summary, summary_id, with_for_update=True)
        if summary is None or summary.evaluated_at is not None:
            return None
        for item in db.scalars(select(SummaryItem).where(SummaryItem.summary_id == summary_id)):
            if item.id not in results:
                continue  # carried over with its verdict
            verdict, reason, snapshot_id = results[item.id]
            item.verdict, item.verdict_reason, item.evaluator_snapshot_id = (
                verdict,
                reason,
                snapshot_id,
            )
        counts = {v: sum(1 for r in results.values() if r[0] == v) for v in VERDICTS}
        summary.pass_rate = round(counts["supported"] / len(results), 4)
        summary.evaluated_at = datetime.now(UTC)
        summary.evaluator_prompt = PROMPT_VERSION
        record(
            db,
            actor_id=None,  # the pipeline, not a user
            action=AuditAction.EDIT,
            resource_type="summary_evaluation",
            resource_id=summary_id,
            details={
                "conversation_id": str(conversation_id),
                "prompt": PROMPT_VERSION,
                **counts,
                "pass_rate": summary.pass_rate,
                "hidden": [
                    {"item_id": str(i), "reason": r[1]}
                    for i, r in results.items()
                    if r[0] == "unsupported"
                ],
            },
        )
        rate = summary.pass_rate
    logger.info(
        "conversation %s: summary evaluated, pass rate %.2f %s", conversation_id, rate, counts
    )
    return rate


def _line(segment: TranscriptSegment, text: str, label: str | None) -> str:
    seconds = segment.start_ms // 1000
    who = label or "unknown speaker"
    return f"{seconds // 60:02d}:{seconds % 60:02d} {who}: {' '.join(text.split())}"
