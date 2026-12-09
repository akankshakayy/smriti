"""Bake-off run (plan 0.2.4): the production summary and action point stages with one
open model, on a scratch copy of the fetched meeting. Nothing here changes the live
pipeline or its database.

    python -m smriti_eval bakeoff-run <meeting id> --model gpt-oss-20b|sarvam-30b

The meeting fetched by `bakeoff-fetch` is copied into a scratch database
(`<POSTGRES_DB>_bakeoff`, recreated each run): its current transcript as the owner
sees it (redacted text, speakers as corrected, line confidence and loudness, so the
"[unclear]" lines are the same), the confirmed speaker names, the meeting day. Then
the worker's own stage functions run unchanged, with the pinned production prompts:

- summarize (`summary.extract` / `summary.merge`) and action point extraction
  (`actions.extract`) with the open model, on premises (the R730, through an SSH
  tunnel: Ollama for gpt-oss-20b, llama.cpp's server for Sarvam-30B);
- the evaluator (`summary.evaluate`) and the action point verifier (`actions.verify`)
  with the same Claude model as production (haiku), allowed only because the meeting
  is in CLOUD_ALLOWED_RECORDINGS for this run (rule 1: development, allow-listed).

Each stage is retried like a worker job (up to MAX_ATTEMPTS). Every call is a
snapshot in the scratch database; the numbers and the items are written to
eval/bakeoff/<meeting id>/<model>.json (git-ignored).
"""

import json
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from smriti_eval.bakeoff import BAKEOFF_DIR, ROOT

MAX_ATTEMPTS = 3

# Where each open model is served (the R730, through an SSH tunnel to these ports).
MODELS: dict[str, dict[str, str]] = {
    "gpt-oss-20b": {
        "provider": "ollama",
        "base_url": "http://127.0.0.1:11435/v1",
        "model": "smriti-bakeoff-gpt-oss-20b",  # gpt-oss:20b with num_ctx 32768
        "host_process": "ollama",
    },
    "sarvam-30b": {
        "provider": "vllm",  # any OpenAI-compatible server: llama.cpp's llama-server
        "base_url": "http://127.0.0.1:18090/v1",
        "model": "sarvam-30b",
        "host_process": "llama-server",
    },
}
# The production Claude models for the separate checks (eko-deploy.toml).
CLAUDE_CHECK_MODEL = "haiku"
OPEN_PURPOSES = ("summarize.", "actions.extract")


@dataclass(frozen=True)
class Scratch:
    """Everything a run touches, built from its own Settings (plan 3.11): never the
    cached get_settings(), never os.environ. The database is `<POSTGRES_DB>_bakeoff`,
    reached as the scratch role, which cannot even connect to the dev database."""

    settings: Any
    sessions: Any
    storage: Any


def bakeoff_settings(meeting: str, model: str, scratch_dir: Path) -> Any:  # noqa: ANN401
    from smriti_backend.ops.db_guard import check_scratch
    from smriti_backend.ops.scratch_db import ScratchSetupError
    from smriti_backend.settings import Settings

    base = Settings()  # type: ignore[call-arg]  # read afresh from .env
    if not base.scratch_postgres_password:
        raise ScratchSetupError("run `make db-scratch-setup` once first")
    spec = MODELS[model]
    return Settings(  # type: ignore[call-arg]
        environment="development",
        postgres_db=check_scratch(f"{base.postgres_db}_bakeoff"),
        postgres_user=base.scratch_postgres_user,
        postgres_password=base.scratch_postgres_password,
        storage_dir=scratch_dir / "storage",
        llm_provider=spec["provider"],
        llm_base_url=spec["base_url"],
        llm_model=spec["model"],
        llm_timeout_seconds=7200.0,  # CPU: one long part can take many minutes
        llm_routes="",
        llm_onprem_provider="",
        llm_claude_model=CLAUDE_CHECK_MODEL,
        llm_claude_model_summarize="",
        llm_claude_model_actions_extract="",
        llm_claude_model_summary_evaluate=CLAUDE_CHECK_MODEL,
        llm_claude_model_actions_verify=CLAUDE_CHECK_MODEL,
        cloud_allowed_recordings=frozenset({uuid.UUID(meeting)}),
        cloud_allowed_from=None,
        cloud_llm_all_meetings=False,
        context_engine_for_summaries=False,
        embedding_provider="none",
    )


def prepare(settings: Any) -> Scratch:  # noqa: ANN401
    """Recreate the scratch database (dev database dumped first) and migrate it."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    import smriti_backend.models  # noqa: F401  (all models registered)
    from smriti_backend.ops.db_guard import check_scratch, recreate_database
    from smriti_backend.ops.scratch_db import TEMPLATE, scratch_admin_url, scratch_url
    from smriti_backend.storage.local import LocalFileStorage

    name = check_scratch(settings.postgres_db)
    recreate_database(scratch_admin_url(settings), name, template=TEMPLATE, backup=True)
    engine = create_engine(scratch_url(name, settings), pool_pre_ping=True)
    with engine.begin() as conn:
        where = conn.execute(text("SELECT current_database(), current_user")).one()
        if (where[0], where[1]) != (name, settings.scratch_postgres_user):
            raise RuntimeError(f"refusing: connected to {where[0]!r} as {where[1]!r}")
        config = Config(str(ROOT / "backend" / "alembic.ini"))
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    return Scratch(
        settings=settings,
        sessions=sessionmaker(engine, expire_on_commit=False),
        storage=LocalFileStorage(settings.storage_dir),
    )


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def import_meeting(folder: Path, scratch: Scratch) -> uuid.UUID:
    """The fetched meeting as rows in the scratch database (operator organization)."""
    from sqlalchemy import select

    from smriti_backend.auth.models import User
    from smriti_backend.conversations.levels import SegmentLevel
    from smriti_backend.conversations.models import (
        Conversation,
        MeetingType,
        SpeakerName,
        TrackSource,
        Transcript,
        TranscriptKind,
        TranscriptSegment,
    )
    from smriti_backend.orgs.models import Organization

    c = json.loads((folder / "conversation.json").read_text())
    segments = json.loads((folder / "segments.json").read_text())
    summary = json.loads((folder / "summary.json").read_text())
    editor = json.loads((folder / "speaker_editor.json").read_text())
    cid = uuid.UUID(c["id"])
    with scratch.sessions.begin() as db:
        org = db.scalars(select(Organization).where(Organization.is_operator)).one()
        owner = User(
            username="bakeoff-owner",
            display_name="Owner",
            password_hash="!",
            auth_provider="local",
            organization_id=org.id,
        )
        db.add(owner)
        db.flush()
        db.add(
            Conversation(
                id=cid,
                title="bake-off copy",
                owner_id=owner.id,
                meeting_type=MeetingType(c["meeting_type"]),
                created_at=_ts(c["created_at"]),
                recording_completed_at=_ts(c.get("recording_completed_at")),
                recording_parts=c.get("recording_parts") or 1,
                organization_id=org.id,
            )
        )
        db.flush()
        tid = uuid.UUID(summary["transcript_id"])
        db.add(Transcript(id=tid, conversation_id=cid, kind=TranscriptKind.DIARIZED))
        db.flush()
        for s in segments:
            db.add(
                TranscriptSegment(
                    id=uuid.UUID(s["id"]),
                    conversation_id=cid,
                    transcript_id=tid,
                    source=TrackSource(s["source"]) if s.get("source") else None,
                    speaker_label=s.get("speaker_label"),
                    language=s.get("language"),
                    start_ms=s["start_ms"],
                    end_ms=s["end_ms"],
                    text=s["text"],
                    confidence=s.get("line_confidence"),
                )
            )
        db.flush()
        for s in segments:
            if s.get("level_dbfs") is not None:
                db.add(
                    SegmentLevel(
                        segment_id=uuid.UUID(s["id"]),
                        conversation_id=cid,
                        level_dbfs=s["level_dbfs"],
                    )
                )
        for name in confirmed_names(editor):
            db.add(SpeakerName(conversation_id=cid, speaker_label=name[0], display_name=name[1]))
    return cid


def confirmed_names(editor: Any) -> list[tuple[str, str]]:  # noqa: ANN401 - API JSON
    """(label, name) for every speaker with a confirmed name in the speaker editor."""
    speakers = editor.get("speakers", []) if isinstance(editor, dict) else []
    out = []
    for sp in speakers:
        name = sp.get("name") or sp.get("display_name")
        if sp.get("label") and name and sp.get("confirmed", True):
            out.append((sp["label"], name))
    return out


def run_stage(name: str, fn: Any) -> dict[str, Any]:  # noqa: ANN401
    """One stage, retried like a worker job; wall time of every attempt."""
    from smriti_backend.llm.client import LLMConfigError

    attempts = []
    for _attempt in range(1, MAX_ATTEMPTS + 1):
        start = time.monotonic()
        try:
            fn()
        except LLMConfigError as exc:
            attempts.append({"seconds": time.monotonic() - start, "error": type(exc).__name__})
            break  # a setup problem: the worker fails these at once
        except Exception as exc:  # noqa: BLE001 - recorded, retried
            attempts.append({"seconds": time.monotonic() - start, "error": type(exc).__name__})
            traceback.print_exc()
            continue
        attempts.append({"seconds": time.monotonic() - start, "error": None})
        break
    ok = bool(attempts) and attempts[-1]["error"] is None
    return {
        "stage": name,
        "ok": ok,
        "retries": len(attempts) - 1,
        "seconds": sum(a["seconds"] for a in attempts),
        "attempts": attempts,
    }


def run(meeting: str, model: str) -> Path:
    folder = BAKEOFF_DIR / meeting
    from smriti_backend.home.preferences import summary_language_for
    from smriti_backend.llm.gateway import build_gateway
    from smriti_backend.summaries.evaluator import evaluate_summary as run_evaluation
    from smriti_worker.actions import run_extraction
    from smriti_worker.summarize import summarize_conversation

    settings = bakeoff_settings(meeting, model, folder / f"scratch-{model}")
    scratch = prepare(settings)
    cid = import_meeting(folder, scratch)
    sessions = scratch.sessions
    gateway = build_gateway(settings, sessions)
    with sessions() as db:
        language = summary_language_for(db, cid, settings.summary_language)
    started = datetime.now().astimezone()
    stages = [
        run_stage("summarize", lambda: summarize_conversation(
            cid, sessions, scratch.storage, gateway, settings.summary_chunk_chars, language,
            None, None, settings.summary_parallel)),
        run_stage("evaluate_summary", lambda: run_evaluation(
            cid, sessions, gateway, settings.summary_parallel)),
        run_stage("extract_actions", lambda: run_extraction(
            cid, sessions, gateway, settings, None)),
    ]  # fmt: skip
    result = {
        "model": model,
        "served_as": MODELS[model],
        "started_at": started.isoformat(),
        "settings": {
            "summary_chunk_chars": settings.summary_chunk_chars,
            "summary_parallel": settings.summary_parallel,
            "language": language,
            "check_model": CLAUDE_CHECK_MODEL,
        },
        "stages": stages,
        **collect(cid, scratch),
    }
    out = folder / f"{model}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    return out


def _parse_json(text: str | None) -> bool:
    from smriti_worker.summarize import SummaryOutputError, parse_reply

    if not text:
        return False
    try:
        parse_reply(text)
    except (SummaryOutputError, ValueError):
        return False
    return True


def collect(cid: uuid.UUID, scratch: Scratch) -> dict[str, Any]:
    """Numbers and items from the scratch database after the stages."""
    from sqlalchemy import select

    from smriti_backend.actions.models import (
        ActionExtraction,
        ActionPoint,
        ActionPointAssignee,
        ActionPointDeadline,
    )
    from smriti_backend.llm.models import LLMSnapshot
    from smriti_backend.summaries.models import Summary, SummaryCitation, SummaryItem

    with scratch.sessions() as db:
        snaps = db.scalars(select(LLMSnapshot).order_by(LLMSnapshot.created_at)).all()
        calls = [
            {
                "purpose": s.purpose,
                "provider": s.provider,
                "model": s.model,
                "status": s.status.value if hasattr(s.status, "value") else str(s.status),
                "prompt_tokens": s.prompt_tokens,
                "completion_tokens": s.completion_tokens,
                "latency_ms": s.latency_ms,
                "valid_json": _parse_json(s.output)
                if s.purpose.startswith(OPEN_PURPOSES)
                else None,
                "error_type": (s.error or "").split(":", 1)[0][:80] or None,
                "output": s.output if s.purpose.startswith(OPEN_PURPOSES) else None,
            }
            for s in snaps
        ]
        summary = db.scalars(select(Summary).where(Summary.conversation_id == cid)).first()
        items = []
        if summary is not None:
            for item in db.scalars(
                select(SummaryItem)
                .where(SummaryItem.summary_id == summary.id)
                .order_by(SummaryItem.position)
            ):
                cites = db.scalars(
                    select(SummaryCitation.segment_id)
                    .where(SummaryCitation.item_id == item.id)
                    .order_by(SummaryCitation.position)
                ).all()
                items.append(
                    {
                        "kind": item.kind.value,
                        "text": item.text,
                        "owner": item.owner,
                        "due": item.due,
                        "citations": [str(x) for x in cites],
                        "verdict": item.verdict,
                        "verdict_reason": item.verdict_reason,
                    }
                )
        extraction = db.scalars(
            select(ActionExtraction).where(ActionExtraction.conversation_id == cid)
        ).first()
        points = []
        for ap in db.scalars(select(ActionPoint).where(ActionPoint.origin_conversation_id == cid)):
            assignees = db.scalars(
                select(ActionPointAssignee).where(ActionPointAssignee.action_point_id == ap.id)
            ).all()
            deadline = db.scalars(
                select(ActionPointDeadline).where(
                    ActionPointDeadline.action_point_id == ap.id, ActionPointDeadline.active
                )
            ).first()
            points.append(
                {
                    "title": ap.title,
                    "evidence_segment_ids": [str(x) for x in ap.evidence_segment_ids],
                    "assignees": [
                        {
                            "display_name": a.display_name,
                            "confirmed": a.confirmed,
                            "speaker_label": a.speaker_label,
                        }
                        for a in assignees
                    ],  # fmt: skip
                    "deadline": None
                    if deadline is None
                    else {
                        "source": deadline.source.value,
                        "stated_as": deadline.stated_as,
                        "due_date": str(deadline.due_date) if deadline.due_date else None,
                    },
                }
            )
        return {
            "calls": calls,
            "summary": None
            if summary is None
            else {
                "model": summary.model,
                "prompt_version": summary.prompt_version,
                "pass_rate": summary.pass_rate,
                "items": items,
            },
            "summary_dropped": _provenance_dropped(summary, scratch),
            "actions": {
                "proposed_and_kept": points,
                "calls": extraction.calls if extraction else [],
                "dropped": extraction.dropped if extraction else [],
            },
        }


def _provenance_dropped(summary: Any, scratch: Scratch) -> list[dict[str, Any]]:  # noqa: ANN401
    if summary is None or not summary.raw_output_key:
        return []
    with scratch.storage.open(summary.raw_output_key) as f:
        return json.load(f).get("dropped", [])


def main_run(meeting: str, model: str) -> int:
    out = run(meeting, model)
    print(f"results: {out.relative_to(ROOT)}")
    return 0
