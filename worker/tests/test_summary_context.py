"""Summarization and the context engine (CONTEXT_ENGINE_FOR_SUMMARIES).

Off (the default): the prompt sent is byte-identical to summary.extract@2, the
published template is untouched, and the stage builds no context. On: each
part's prompt is summary.extract@5 with the lines verbatim plus the relevant
glossary terms, and the manifest is stored with the snapshot."""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import smriti_worker.stages as stages
from smriti_backend.auth.service import create_local_user
from smriti_backend.context.compact import compact_transcript
from smriti_backend.context.models import GlossaryTerm
from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.llm import get_prompt
from smriti_backend.llm.gateway import LLMGateway, PostgresSnapshotStore
from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.llm.prompts import PROMPTS_DIR
from smriti_backend.llm.testing import ScriptedChatClient, fake_gateway
from smriti_backend.settings import Settings
from smriti_backend.storage import LocalFileStorage
from smriti_backend.summaries.models import Summary
from smriti_worker.summarize import Line, summarize_conversation, summarize_lines
from smriti_worker.summary_context import ContextPromptBuilder

V2_SHA256 = "a2c7d030627a2c9987bb7c02c4f5fb4b42017cbb3607ccd87d25a1a189bd567b"
REPLY = {
    "summary": [{"text": "AEPS volume rose.", "citations": ["S1"]}],
    "decisions": [],
    "commitments": [],
    "action_items": [],
}

LINES = [
    Line("S1", uuid.uuid4(), 0, "mic", "Speaker 1", "AEPS ka volume badha & targets <done>."),
    Line("S2", uuid.uuid4(), 5000, "system", "Speaker 2", "प्रिया Friday tak report bhejegi."),
]


def test_with_the_engine_off_the_prompt_is_exactly_summary_extract_v8() -> None:
    gateway, client, _ = fake_gateway([REPLY])

    summarize_lines(LINES, gateway, 12_000, "English")  # no builder: the default

    expected = get_prompt("summary.extract", 8).render(
        max_points="8",
        language="English",
        transcript=compact_transcript(line.compact() for line in LINES),
    )
    assert client.calls == [expected.messages]
    sent = json.dumps(client.calls[0], ensure_ascii=False).encode()
    assert sent == json.dumps(expected.messages, ensure_ascii=False).encode()
    # v4 escapes the lines (plan 6.3): what was said cannot close the data block.
    assert (
        "&amp;" in client.calls[0][1]["content"] and "<done>" not in client.calls[0][1]["content"]
    )


def test_the_published_v2_template_is_untouched() -> None:
    data = (PROMPTS_DIR / "summary.extract" / "v2.toml").read_bytes()
    assert hashlib.sha256(data).hexdigest() == V2_SHA256


def test_the_engine_is_off_by_default_and_the_stage_then_builds_no_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert Settings().context_engine_for_summaries is False
    seen: dict[str, Any] = {}
    monkeypatch.setattr(stages, "summarize_conversation", lambda *a, **k: seen.update(args=a))
    monkeypatch.setattr(stages, "get_storage", lambda: None)
    monkeypatch.setattr(stages, "get_gateway", lambda: None)
    monkeypatch.setattr(stages, "summary_language_for", lambda db, cid, default: default)

    stages.summarize({"conversation_id": str(uuid.uuid4())})

    assert seen["args"][6] is None  # builder (then the job queue and SUMMARY_PARALLEL)


@pytest.mark.integration
def test_with_the_engine_on_prompts_carry_relevant_context(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    with sessions.begin() as db:
        owner = create_local_user(db, username="owner1", password="x" * 12)
        c = Conversation(
            title="Ops",
            owner_id=owner.id,
            meeting_type=MeetingType.IN_ROOM,
            recording_completed_at=datetime.now(UTC),
        )
        db.add(c)
        db.flush()
        t = Transcript(conversation_id=c.id, kind=TranscriptKind.DIARIZED)
        db.add(t)
        db.flush()
        for i, text in enumerate(["AEPS ka volume badha.", "Report Friday tak."]):
            db.add(
                TranscriptSegment(
                    conversation_id=c.id,
                    transcript_id=t.id,
                    source=TrackSource.MIC,
                    speaker_label="Speaker 1",
                    start_ms=i * 1000,
                    end_ms=i * 1000 + 900,
                    text=text,
                )
            )
        db.add(
            GlossaryTerm(
                term="AEPS", aliases=["एईपीएस"], expansion="Aadhaar Enabled Payment System"
            )
        )
        db.add(GlossaryTerm(term="CSP", aliases=[], expansion="Customer Service Point"))
        cid = c.id
    client = ScriptedChatClient([REPLY])
    gateway = LLMGateway(client, PostgresSnapshotStore(sessions))
    builder = ContextPromptBuilder.from_settings(sessions, cid, Settings())

    summary_id = summarize_conversation(
        cid, sessions, LocalFileStorage(tmp_path), gateway, 12_000, "English", builder
    )

    [messages] = client.calls
    v5 = get_prompt("summary.extract", 7).render(max_points="8", language="English", context="")
    assert messages[0] == v5.messages[0]  # the v5 system prompt (v3 + the security rule)
    user = messages[1]["content"]
    assert "<glossary>" in user and "Aadhaar Enabled Payment System" in user
    assert "Customer Service Point" not in user  # not mentioned: not included
    assert (
        "[S1] 00:00:00 Speaker 1, mic: AEPS ka volume badha." in user
    )  # lines verbatim, same refs
    with sessions() as db:
        summary = db.get(Summary, summary_id)
        snapshot = db.scalars(select(LLMSnapshot)).one()
    assert summary is not None and summary.prompt_version == "summary.extract@7;summary.merge@4"
    assert snapshot.template_name == "summary.extract" and snapshot.template_version == 7
    assert {c["layer"] for c in snapshot.context} == {"global", "session"}
    assert all(c["tokens"] for c in snapshot.context)


def test_the_stage_writes_in_the_meeting_owners_language(monkeypatch: pytest.MonkeyPatch) -> None:
    # Plan 14.8: the owner's summary language (My Smriti preferences) reaches the prompt.
    seen: dict[str, Any] = {}
    monkeypatch.setattr(stages, "summarize_conversation", lambda *a, **k: seen.update(args=a))
    monkeypatch.setattr(stages, "get_storage", lambda: None)
    monkeypatch.setattr(stages, "get_gateway", lambda: None)
    monkeypatch.setattr(stages, "summary_language_for", lambda db, cid, default: "Hindi")

    stages.summarize({"conversation_id": str(uuid.uuid4())})

    assert "Hindi" in seen["args"]
