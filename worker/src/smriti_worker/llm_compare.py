"""Claude against the on-prem LLM on the same meetings (plan 10.24), stage
`llm_compare` (queued with OPS_RUN_STAGES `["llm_compare"]`, or
`python -m smriti_worker enqueue llm_compare '{"conversation_id": ...}'`).

For one meeting, each LLM (the cloud default and LLM_ONPREM_PROVIDER) writes the
summary and proposes and verifies action points exactly as the pipeline would, without
storing anything. One judge, the deployment's own evaluator (`summary.evaluate`
through the normal gateway), grades both summaries, so neither grades its own work.
Only numbers are kept: seconds, items, the judge's pass rate and verdicts, action
points kept and the verifier's drops, as one `llm-compare` eval run per LLM (the
performance dashboard). Calls are recorded as snapshots with purposes `compare.*`, so
they never count as the meeting's own pipeline. Cloud calls still pass the cloud
guard: only allow-listed meetings can be compared.
"""

import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.actions import extraction
from smriti_backend.conversations.models import Transcript, TranscriptSegment
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.home.preferences import summary_language_for
from smriti_backend.llm import ContextItem, get_prompt
from smriti_backend.llm.gateway import (
    CloudGuard,
    Completion,
    LLMGateway,
    PostgresSnapshotStore,
    get_gateway,
)
from smriti_backend.llm.prompts import RenderedPrompt
from smriti_backend.llm.routes import client_for
from smriti_backend.llm.switch import DatabaseAISwitch
from smriti_backend.metrics.evals import import_result
from smriti_backend.metrics.meeting import VERIFIER_DROP
from smriti_backend.pii.service import redacted_texts
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.labels import effective_labels
from smriti_backend.summaries.evaluator import BATCH, EVALUATE_PROMPT, VERDICTS, _verdicts
from smriti_worker.summarize import Item, Line, number_lines, summarize_lines

logger = logging.getLogger(__name__)
SUITE = "llm-compare"


class Prefixed:
    """A gateway whose calls are recorded as `compare.<purpose>`."""

    def __init__(self, gateway: LLMGateway) -> None:
        self._gateway = gateway
        self.model_name = gateway.model_name

    def complete_json(
        self,
        prompt: RenderedPrompt,
        *,
        purpose: str,
        **kw: Any,  # noqa: ANN401
    ) -> Completion:
        return self._gateway.complete_json(prompt, purpose=f"compare.{purpose}", **kw)


def _lines(sessions: sessionmaker[Session], cid: uuid.UUID) -> list[Line]:
    with sessions() as db:
        tid = db.scalars(
            select(Transcript.id).where(
                Transcript.conversation_id == cid, Transcript.id.in_(current_transcript_ids())
            )
        ).first()
        if tid is None:
            return []
        segments = db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.transcript_id == tid)
        ).all()
        return number_lines(segments, redacted_texts(db, segments), effective_labels(db, segments))


def judge(items: list[Item], lines: list[Line], gateway: Any, cid: uuid.UUID) -> dict[str, int]:  # noqa: ANN401
    """The deployment's evaluator on items held in memory: verdict counts."""
    by_ref = {line.ref: line for line in lines}
    counts = dict.fromkeys(VERDICTS, 0)
    for start in range(0, len(items), BATCH):
        batch = items[start : start + BATCH]
        ids = [f"I{n}" for n in range(1, len(batch) + 1)]
        blocks = []
        for key, item in zip(ids, batch, strict=True):
            statement = (
                item.text
                + (f" Owner: {item.owner}." if item.owner else "")
                + (f" Due: {item.due}." if item.due else "")
            )
            evidence = "\n".join(
                f"<line>{escape(by_ref[r].render())}</line>" for r in item.refs if r in by_ref
            )
            blocks.append(
                f"<item id={quoteattr(key)} kind={quoteattr(item.kind.value)}>\n"
                f"<statement>{escape(statement)}</statement>\n"
                f"<evidence>\n{evidence or '(no lines)'}\n</evidence>\n</item>"
            )
        completion = gateway.complete_json(
            get_prompt(*EVALUATE_PROMPT).render(items="\n".join(blocks)),
            purpose="summary.evaluate",
            conversation_id=cid,
            context=[ContextItem("compare_item", k, k) for k in ids],
        )
        verdicts = _verdicts(completion.text, ids)
        for key in ids:
            counts[verdicts.get(key, ("unsupported", ""))[0]] += 1
    return counts


def run_one(
    name: str,
    gateway: Any,  # noqa: ANN401
    judge_gateway: Any,  # noqa: ANN401
    cid: uuid.UUID,
    lines: list[Line],
    sessions: sessionmaker[Session],
    settings: Settings,
) -> dict[str, Any]:
    with sessions() as db:
        language = summary_language_for(db, cid, settings.summary_language)
    started = time.monotonic()
    items, exchange = summarize_lines(lines, gateway, settings.summary_chunk_chars, language, cid)
    summary_s = time.monotonic() - started
    verdicts = judge(items, lines, judge_gateway, cid)
    started = time.monotonic()
    kept, _, log = extraction.dry_run(cid, sessions, gateway, settings)
    actions_s = time.monotonic() - started
    return {
        "id": str(cid),
        "conversation_id": str(cid),
        "llm": name,
        "summary_seconds": round(summary_s, 1),
        "summary_items": len(items),
        "summary_dropped": len(exchange.dropped),
        "pass_rate": round(verdicts["supported"] / len(items), 4) if items else None,
        **{f"verdict_{k}": v for k, v in verdicts.items()},
        "action_seconds": round(actions_s, 1),
        "action_points": len(kept),
        "verifier_drops": sum(d.get("why") == VERIFIER_DROP for d in log.dropped),
    }


def compare_meeting(
    cid: uuid.UUID, sessions: sessionmaker[Session], settings: Settings
) -> list[dict[str, Any]]:
    """One row per LLM for this meeting (numbers only), also stored as eval runs."""
    if not settings.llm_onprem_provider:
        raise ValueError("LLM_ONPREM_PROVIDER is not set: nothing to compare with")
    lines = _lines(sessions, cid)
    if not lines:
        raise ValueError(f"conversation {cid} has no transcript")
    judge_gateway = get_gateway()
    llms = {
        settings.llm_provider: client_for(settings, settings.llm_provider, None, sessions),
        settings.llm_onprem_provider: client_for(
            settings, settings.llm_onprem_provider, None, sessions
        ),
    }
    rows = []
    for name, client in llms.items():
        gateway = LLMGateway(
            client,
            PostgresSnapshotStore(sessions),
            DatabaseAISwitch(sessions),
            CloudGuard(settings, sessions),
        )
        row = run_one(name, Prefixed(gateway), judge_gateway, cid, lines, sessions, settings)
        row["model"] = client.model_name
        rows.append(row)
        numbers = {k: v for k, v in row.items() if k not in ("id", "conversation_id")}
        logger.info("llm compare %s with %s: %s", cid, name, numbers)
        with sessions.begin() as db:
            import_result(
                db,
                {
                    "suite": SUITE,
                    "run_at": datetime.now(UTC).isoformat(),
                    "config": {"provider": name, "model": client.model_name},
                    "totals": {k: v for k, v in row.items() if isinstance(v, int | float)},
                    "samples": [row],
                },
            )
    return rows


# --- 10.67: the old summary prompt against the new one -----------------------------

PROMPT_SUITE = "summary-prompt-compare"
OLD_EXTRACT = ("summary.extract", 6)
QUALITY_JUDGE = ("summary.evaluate", 2)  # judges quality only, not the new speaker rule


class _Pinned:
    """Extraction prompts from a given template version (no context engine)."""

    def __init__(self, pin: tuple[str, int], language: str, max_chars: int) -> None:
        self.pin, self.language, self.max_chars = pin, language, max_chars
        self.prompt_version = f"{pin[0]}@{pin[1]}"

    def chunks(self, lines: list[Line]) -> list[list[Line]]:
        from smriti_worker.summarize import chunk_lines

        return chunk_lines(lines, self.max_chars)

    def build(self, chunk: list[Line]) -> tuple[RenderedPrompt, list[ContextItem]]:
        from smriti_worker.summarize import MAX_POINTS

        prompt = get_prompt(*self.pin).render(
            max_points=str(MAX_POINTS),
            language=self.language,
            transcript="\n".join(escape(line.render()) for line in chunk),
        )
        return prompt, [
            ContextItem("transcript_segment", str(line.segment_id), line.ref) for line in chunk
        ]


def compare_prompts(
    cid: uuid.UUID, sessions: sessionmaker[Session], settings: Settings
) -> list[dict[str, Any]]:
    """summary.extract@6 against the pinned prompt on one meeting, nothing stored but
    numbers: items, the quality judge's pass rate, and how many items named an
    anonymous speaker (removed by code, counted here) or had one as owner."""
    from smriti_worker import summarize as s

    lines = _lines(sessions, cid)
    if not lines:
        raise ValueError(f"conversation {cid} has no transcript")
    with sessions() as db:
        language = summary_language_for(db, cid, settings.summary_language)
    gateway = Prefixed(get_gateway())
    rows = []
    for pin in (OLD_EXTRACT, s.EXTRACT_PROMPT):
        builder = _Pinned(pin, language, settings.summary_chunk_chars)
        started = time.monotonic()
        items, exchange = summarize_lines(
            lines, gateway, settings.summary_chunk_chars, language, cid, builder
        )
        seconds = time.monotonic() - started
        verdicts = _judge_with(items, lines, gateway, cid, QUALITY_JUDGE)
        whys = [d.get("why") for d in exchange.dropped]
        row = {
            "id": str(cid),
            "conversation_id": str(cid),
            "prompt": builder.prompt_version,
            "summary_seconds": round(seconds, 1),
            "summary_items": len(items),
            "pass_rate": round(verdicts["supported"] / len(items), 4) if items else None,
            **{f"verdict_{k}": v for k, v in verdicts.items()},
            "anonymous_in_text": whys.count("anonymous speaker removed"),
            "anonymous_owner": whys.count("anonymous speaker is not an owner"),
        }
        rows.append(row)
        numbers = {k: v for k, v in row.items() if k not in ("id", "conversation_id")}
        logger.info("SUMMARY PROMPT COMPARE %s", numbers)
        with sessions.begin() as db:
            import_result(
                db,
                {
                    "suite": PROMPT_SUITE,
                    "run_at": datetime.now(UTC).isoformat(),
                    "config": {"prompt": builder.prompt_version, "judge": "summary.evaluate@2"},
                    "totals": {k: v for k, v in numbers.items() if isinstance(v, int | float)},
                    "samples": [row],
                },
            )
    return rows


def _judge_with(
    items: list[Item],
    lines: list[Line],
    gateway: Any,  # noqa: ANN401
    cid: uuid.UUID,
    pin: tuple[str, int],
) -> dict[str, int]:
    import smriti_worker.llm_compare as me

    saved = me.EVALUATE_PROMPT
    me.EVALUATE_PROMPT = pin  # judge() reads the module's pin
    try:
        return judge(items, lines, gateway, cid)
    finally:
        me.EVALUATE_PROMPT = saved
