"""The transcript's script views (plan 10.29), worker side.

- `romanize` (queued by `screen` and after line corrections): the Roman view at once
  with the rule-based romanizer (glossary, the hand-checked English dictionary, common
  Hindi words), then, when the organization's Indic worker is alive, a `transliterate`
  job: the worker sends IndicXlit's candidates for the meeting's distinct Devanagari
  words (no lines, no audio) and the view is made again with them
  (`remote_asr.api.transliteration`).
- `translate_transcript` (queued only when a person asks): every line in English
  through the LLM gateway (`transcript.translate@1`, the cloud allow-list applies),
  stored as the "english" script, labelled machine translation.
"""

import logging
import uuid
from xml.sax.saxutils import escape

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.guardrails.output import TranslationReply, check_schema, scrub_text
from smriti_backend.jobs import JobQueue
from smriti_backend.llm import ContextItem, LLMGateway, get_prompt
from smriti_backend.pii.service import redacted_texts
from smriti_backend.qa.claims import parse_object
from smriti_backend.scripts_view.models import Script
from smriti_backend.scripts_view.service import RULES, current_segments, save_lines, save_roman
from smriti_backend.search.reindex import request_reindex
from smriti_backend.speaker_id.labels import effective_labels
from smriti_worker.summarize import chunk_lines, number_lines

logger = logging.getLogger(__name__)
TRANSLATE_PROMPT = ("transcript.translate", 1)


def romanize_rules(
    conversation_id: uuid.UUID, sessions: sessionmaker[Session], queue: JobQueue | None = None
) -> dict[str, int]:
    with sessions.begin() as db:
        counts = save_roman(db, conversation_id, {}, RULES)
        if queue is not None:
            request_reindex(db, queue, conversation_id)  # Roman words are searchable
        record(db, actor_id=None, action=AuditAction.CREATE, resource_type="segment_scripts",
               resource_id=conversation_id, details={"script": "roman", "converter": RULES,
                                                     **counts})  # fmt: skip
    logger.info("conversation %s: roman view (rules) %s", conversation_id, counts)
    return counts


def translate_transcript(
    conversation_id: uuid.UUID,
    sessions: sessionmaker[Session],
    gateway: LLMGateway,
    max_chars: int,
    queue: JobQueue | None = None,
) -> dict[str, int]:
    """Translate every current line; returns counts (lines, translated, kept as is)."""
    with sessions() as db:
        segments = current_segments(db, conversation_id)
        texts = redacted_texts(db, segments)
        lines = number_lines(segments, texts, effective_labels(db, segments))
    template = get_prompt(*TRANSLATE_PROMPT)
    done: dict[uuid.UUID, tuple[str, str]] = {}
    for chunk in chunk_lines(lines, max_chars):
        prompt = template.render(transcript="\n".join(escape(line.render()) for line in chunk))
        completion = gateway.complete_json(
            prompt,
            purpose="transcript.translate",
            conversation_id=conversation_id,
            context=[ContextItem("transcript_segment", str(ln.segment_id), ln.ref) for ln in chunk],
        )
        data = parse_object(completion.text)
        check_schema(TranslationReply, data)
        by_ref = {ln.ref: ln for ln in chunk}
        for entry in data.get("lines") or []:
            if not isinstance(entry, dict):
                continue
            ref = str(entry.get("ref", "")).strip().strip("[]").upper()
            text = " ".join(str(entry.get("text") or "").split())
            line = by_ref.get(ref if ref.startswith("S") else f"S{ref}")
            if line is None or not text or line.segment_id in done:
                continue  # only lines the model was shown, once each
            done[line.segment_id] = (scrub_text(text)[0], texts[line.segment_id])
    with sessions.begin() as db:
        save_lines(db, conversation_id, Script.ENGLISH, done,
                   f"{gateway.model_name}@{TRANSLATE_PROMPT[0]}@{TRANSLATE_PROMPT[1]}")  # fmt: skip
        counts = {"lines": len(lines), "translated": len(done)}
        if queue is not None:
            request_reindex(db, queue, conversation_id)  # English words are searchable
        record(db, actor_id=None, action=AuditAction.CREATE, resource_type="segment_scripts",
               resource_id=conversation_id, details={"script": "english", **counts})  # fmt: skip
    logger.info("conversation %s: english view %s", conversation_id, counts)
    return counts
