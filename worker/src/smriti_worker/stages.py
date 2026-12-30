"""Pipeline stage handlers, keyed by the job's `stage` name.

A handler receives the job payload. Raising any exception schedules a retry;
raise PermanentError when retrying cannot help (e.g. invalid input).
"""

import logging
import uuid
from collections.abc import Callable
from datetime import date
from functools import lru_cache
from typing import Any

from smriti_backend.actions import overdue
from smriti_backend.actions.extraction import ActionsInputError
from smriti_backend.actions.follow_up import follow_up as run_follow_up
from smriti_backend.cloud import CloudNotAllowedError
from smriti_backend.conversations.deletion import purge_files as purge_meeting_files
from smriti_backend.db import get_sessionmaker
from smriti_backend.home.preferences import summary_language_for
from smriti_backend.jobs import get_job_queue
from smriti_backend.llm import LLMConfigError, PromptError, get_gateway
from smriti_backend.llm.embeddings import get_embedding_gateway
from smriti_backend.notifications.admins import notify_admins
from smriti_backend.qa.agent import QAAgent
from smriti_backend.qa.service import run_question
from smriti_backend.remote_asr.live import active_live_job
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.crypto import VoiceprintsDisabled
from smriti_backend.storage import get_storage
from smriti_backend.summaries.evaluator import evaluate_summary as run_evaluation
from smriti_worker.actions import run_extraction
from smriti_worker.asr import ProviderUnavailable, UnreadableAudioError, build_chain
from smriti_worker.diarization import DiarizationModelMissingError, get_diarizer
from smriti_worker.diarize import DiarizationInputError, diarize_conversation
from smriti_worker.echo import EchoConfig
from smriti_worker.index import IndexInputError, index_conversation
from smriti_worker.remote import delegate
from smriti_worker.sarvam import SarvamAuthError, SarvamConfigError
from smriti_worker.screen import ScreenInputError, screen_conversation
from smriti_worker.speakers import enroll_voice as run_enroll
from smriti_worker.speakers import identify_speakers as run_identify
from smriti_worker.speakers import learn_voice as run_learn
from smriti_worker.summarize import SummaryInputError, summarize_conversation
from smriti_worker.summary_context import ContextPromptBuilder
from smriti_worker.transcribe import (
    TranscriptionInputError,
    earlier_transcription_running,
    load_work,
    transcribe_conversation,
    wait_for_earlier,
)
from smriti_worker.voiceprint import VoiceprintExtractor

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], None]


class PermanentError(Exception):
    """Fail the job immediately, without retries."""


def ping(payload: dict[str, Any]) -> None:
    """Test stage: proves the worker picks up and completes jobs."""
    logger.info("ping: %s", payload)


def _conversation_id(payload: dict[str, Any]) -> uuid.UUID:
    try:
        return uuid.UUID(payload["conversation_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PermanentError(f"invalid payload {payload!r}: needs conversation_id") from exc


def _optional_id(payload: dict[str, Any], key: str) -> uuid.UUID | None:
    value = payload.get(key)
    if value is None:
        return None
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError) as exc:
        raise PermanentError(f"invalid payload {payload!r}: {key} is not an id") from exc


def transcribe(payload: dict[str, Any]) -> None:
    """Speech recognition for every track of a completed recording, by the first
    provider of the chain that can (ASR_PROVIDERS, or payload["providers"] for an
    explicit request such as re-transcribing with Sarvam; plan 4.11)."""
    settings = get_settings()
    names = payload.get("providers")
    if names is not None and (
        not isinstance(names, list) or not all(isinstance(n, str) for n in names)
    ):
        raise PermanentError("providers must be a list of provider names")
    conversation_id = _conversation_id(payload)
    replaces = _optional_id(payload, "replaces")
    run_id = _optional_id(payload, "run_id")  # Run again (10.62)
    prior = list(payload.get("prior_attempts") or [])
    sessions = get_sessionmaker()
    try:
        work = load_work(sessions, conversation_id, replaces)
    except TranscriptionInputError as exc:
        raise PermanentError(str(exc)) from exc
    if work is None:
        return
    parts = sorted({t.part for t in work.tracks})
    if replaces is None and names is None:
        with sessions() as db:
            live = [p for p in parts if active_live_job(db, conversation_id, p) is not None]
        if live and live == parts:
            # Transcribed live while it was recorded (10.23): its result is on the way.
            logger.info("conversation %s: left to the live transcription", conversation_id)
            return
    if (
        replaces is None
        and work.audio_parts > 1
        and earlier_transcription_running(sessions, conversation_id)
    ):
        # Audio added while the earlier audio is still with the Indic worker (10.22):
        # wait for it, so only the new part is transcribed.
        wait_for_earlier(get_job_queue(), sessions, payload)
        return
    # indic_worker first: hand the meeting to the Indic worker if it is alive (10.17).
    plan = delegate(
        sessions,
        get_job_queue(),
        settings,
        conversation_id,
        list(names or settings.asr_chain),
        replaces,
        parts=parts,
        base=work.base_id,
        run_id=run_id,
    )
    if plan.delegated:
        return
    if not plan.local:
        raise PermanentError(
            "the Indic worker is not available ("
            + ", ".join(a["reason"] for a in plan.attempts)
            + ") and no other provider was chosen"
        )
    primary, *fallbacks = build_chain(settings, plan.local)
    try:
        transcribe_conversation(
            conversation_id,
            get_sessionmaker(),
            get_storage(),
            primary,
            get_job_queue(),
            replaces=replaces,
            settings=settings,
            fallbacks=fallbacks,
            prior_attempts=[*prior, *plan.attempts],
            run_id=run_id,
        )
    except SarvamAuthError as exc:
        # A wrong key never falls back silently: fail and tell the admins.
        with get_sessionmaker().begin() as db:
            notify_admins(
                db,
                "asr_auth_failed",
                {"conversation_id": str(conversation_id), "provider": "sarvam"},
                conversation_id=conversation_id,
            )
        raise PermanentError(str(exc)) from exc
    except ProviderUnavailable as exc:
        if exc.reason in ("credits_exhausted", "not_configured"):
            raise PermanentError(str(exc)) from exc  # a retry cannot fix it
        raise  # rate limits / outage with nothing to fall back to: retry later
    except (
        TranscriptionInputError,
        UnreadableAudioError,
        CloudNotAllowedError,
        SarvamConfigError,
    ) as exc:
        raise PermanentError(str(exc)) from exc


def diarize(payload: dict[str, Any]) -> None:
    """Anonymous speaker labels on top of the raw transcript."""
    try:
        diarize_conversation(
            _conversation_id(payload),
            get_sessionmaker(),
            get_storage(),
            get_diarizer(),
            get_job_queue(),
            EchoConfig.from_settings(get_settings()),
            reidentify=payload.get("reidentify"),
            run_id=_optional_id(payload, "run_id"),
        )
    except (DiarizationInputError, DiarizationModelMissingError, UnreadableAudioError) as exc:
        # A missing model is a setup problem: fail now with the fix in the error,
        # then `python -m smriti_worker backfill-diarize` once it is installed.
        raise PermanentError(str(exc)) from exc


def summarize(payload: dict[str, Any]) -> None:
    """Summary, decisions, commitments and action items, each citing segments."""
    settings = get_settings()
    conversation_id = _conversation_id(payload)
    sessions = get_sessionmaker()
    # The meeting owner's choice (My Smriti preferences, 14.8), else SUMMARY_LANGUAGE.
    with sessions() as db:
        language = summary_language_for(db, conversation_id, settings.summary_language)
    # Off by default: summary.extract@2 exactly, until the summary golden set says otherwise.
    builder = (
        ContextPromptBuilder.from_settings(sessions, conversation_id, settings, language)
        if settings.context_engine_for_summaries
        else None
    )
    try:
        summarize_conversation(
            conversation_id,
            sessions,
            get_storage(),
            get_gateway(),
            settings.summary_chunk_chars,
            language,
            builder,
            get_job_queue(),
            settings.summary_parallel,
            again=bool(payload.get("again")),
        )
    except (SummaryInputError, LLMConfigError, PromptError) as exc:
        # An unknown model is a setup problem: fix LLM_* and run
        # `python -m smriti_worker backfill-summarize`.
        raise PermanentError(str(exc)) from exc


def index(payload: dict[str, Any]) -> None:
    """The meeting's current transcript version as search chunks (keyword + vectors)."""
    try:
        index_conversation(
            _conversation_id(payload), get_sessionmaker(), get_embedding_gateway(), get_settings()
        )
    except (IndexInputError, LLMConfigError) as exc:
        raise PermanentError(str(exc)) from exc


def answer_question(payload: dict[str, Any]) -> None:
    """A question about past meetings: plan, search, answer with citations, verify."""
    question_id = _optional_id(payload, "question_id")
    if question_id is None:
        raise PermanentError(f"invalid payload {payload!r}: needs question_id")
    sessions = get_sessionmaker()
    try:
        run_question(
            question_id, sessions, QAAgent.from_settings(sessions, get_gateway(), get_settings())
        )
    except (LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def assistant_reply(payload: dict[str, Any]) -> None:
    """A message to the Smriti Assistant: plan, then act (confirmed tool calls, 11.8) or
    help (guide sections, answer, verify; 11.7)."""
    from smriti_backend.assistant.actor import AssistantAgent
    from smriti_backend.assistant.agent import run_message

    message_id = _optional_id(payload, "message_id")
    if message_id is None:
        raise PermanentError(f"invalid payload {payload!r}: needs message_id")
    sessions = get_sessionmaker()
    try:
        run_message(message_id, sessions, AssistantAgent(sessions, get_gateway()))
    except (LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def screen(payload: dict[str, Any]) -> None:
    """PII spans of the current transcript version; then summarize and index."""
    try:
        screen_conversation(
            _conversation_id(payload),
            get_sessionmaker(),
            get_job_queue(),
            keep_actions=bool(payload.get("keep_actions")),
        )
    except ScreenInputError as exc:
        raise PermanentError(str(exc)) from exc


def extract_actions(payload: dict[str, Any]) -> None:
    """Action points with assignees, stated deadlines and dependencies, verified."""
    try:
        run_extraction(
            _conversation_id(payload),
            get_sessionmaker(),
            get_gateway(),
            get_settings(),
            get_job_queue(),
        )
    except (ActionsInputError, LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def follow_up(payload: dict[str, Any]) -> None:
    """Proposed status updates for open action points from earlier meetings."""
    try:
        run_follow_up(
            _conversation_id(payload),
            get_sessionmaker(),
            get_gateway(),
            get_settings(),
            get_embedding_gateway(),
        )
    except (LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def llm_compare(payload: dict[str, Any]) -> None:
    """Claude against the on-prem LLM on one meeting (10.24): numbers only."""
    from smriti_worker.llm_compare import compare_meeting

    try:
        compare_meeting(_conversation_id(payload), get_sessionmaker(), get_settings())
    except (ValueError, LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def prompt_compare(payload: dict[str, Any]) -> None:
    """The old summary prompt against the pinned one on one meeting (10.67): numbers only."""
    from smriti_worker.llm_compare import compare_prompts

    try:
        compare_prompts(_conversation_id(payload), get_sessionmaker(), get_settings())
    except (ValueError, LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


def mark_overdue(payload: dict[str, Any]) -> None:
    """The daily overdue check: stores derived statuses (binding deadlines only)."""
    with get_sessionmaker().begin() as db:
        overdue.mark_overdue(db)


def ingest_transcription(payload: dict[str, Any]) -> None:
    """The Indic worker's result becomes the meeting's raw version (10.17)."""
    from smriti_worker.ingest import ingest_transcription as run_ingest

    try:
        result_key = str(payload["result_key"])
    except KeyError as exc:
        raise PermanentError("result_key missing") from exc
    try:
        run_ingest(
            _conversation_id(payload),
            result_key,
            _optional_id(payload, "replaces"),
            get_sessionmaker(),
            get_storage(),
            get_job_queue(),
            get_settings(),
            parts=[int(p) for p in payload.get("parts") or [0]],
            base_id=_optional_id(payload, "base"),
            run_id=_optional_id(payload, "run_id"),
        )
    except TranscriptionInputError as exc:
        raise PermanentError(str(exc)) from exc


def measure_levels(payload: dict[str, Any]) -> None:
    """How loud each line of the current transcript was (10.21)."""
    from smriti_worker.levels import measure_levels as run_levels

    try:
        run_levels(_conversation_id(payload), get_sessionmaker(), get_storage())
    except UnreadableAudioError as exc:
        raise PermanentError(str(exc)) from exc


def voice_enrollment_digest(payload: dict[str, Any]) -> None:
    """The daily voice enrollment summary for each organization's admins."""
    from zoneinfo import ZoneInfo

    from smriti_backend.speaker_id.enrollment_admin import send_digest

    try:
        day = date.fromisoformat(str(payload["day"]))
    except (KeyError, ValueError) as exc:
        raise PermanentError(str(exc)) from exc
    with get_sessionmaker().begin() as db:
        send_digest(db, day, ZoneInfo(get_settings().local_timezone))


def purge_files(payload: dict[str, Any]) -> None:
    """Delete a deleted meeting's files from Storage (idempotent; plan 13.2.5)."""
    try:
        purge_meeting_files(str(payload["prefix"]))
    except (KeyError, ValueError) as exc:
        raise PermanentError(str(exc)) from exc


def evaluate_summary(payload: dict[str, Any]) -> None:
    """The separate evaluator: each summary item against its cited lines (9.2).
    Then the owner is asked whether the meeting may go in the daily e-mail (18.6)."""
    from smriti_backend.meeting_email.service import ask_owner

    conversation_id = _conversation_id(payload)
    try:
        run_evaluation(
            conversation_id,
            get_sessionmaker(),
            get_gateway(),
            get_settings().summary_parallel,
        )
    except (LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc
    with get_sessionmaker().begin() as db:
        ask_owner(db, conversation_id, get_settings())


def meeting_email(payload: dict[str, Any]) -> None:
    """The evening e-mail of approved meetings (18.6): every owner, or one owner who
    approved (or grouped) after the sending time."""
    from smriti_backend.meeting_email.mailer import get_mailer
    from smriti_backend.meeting_email.service import run_evening

    settings = get_settings()
    if not settings.meeting_email_enabled:
        return
    only = _optional_id(payload, "user_id")
    run_evening(
        get_sessionmaker(),
        get_mailer(settings),
        settings,
        only_user=only,
        late=bool(payload.get("late")),
    )


@lru_cache(maxsize=1)
def _voiceprints() -> VoiceprintExtractor:
    return VoiceprintExtractor(get_settings())


def identify_speakers(payload: dict[str, Any]) -> None:
    """Suggest names for a meeting's speakers from its enrolled attendees (10.13)."""
    try:
        run_identify(
            _conversation_id(payload),
            get_sessionmaker(),
            get_storage(),
            get_settings(),
            _voiceprints(),
        )
    except DiarizationModelMissingError as exc:
        raise PermanentError(str(exc)) from exc


def match_candidate(payload: dict[str, Any]) -> None:
    """Open-set voice matching of a new speaker version's voices (10.58)."""
    from smriti_backend.speaker_versions.service import fail
    from smriti_worker import joint_version
    from smriti_worker.speaker_version import run

    version_id = uuid.UUID(payload["version_id"])
    try:
        if payload.get("joint"):
            joint_version.run(
                version_id, get_sessionmaker(), get_storage(), get_settings(), _voiceprints()
            )
            joint_version.notify_owner(get_sessionmaker(), version_id)
            with get_sessionmaker().begin() as db:  # 10.70: scored on the answer key
                from smriti_backend.ops.speaker_count import log_key_blocks
                from smriti_backend.speaker_versions.models import SpeakerVersion
                from smriti_backend.speaker_versions.service import score_version

                queued = score_version(db, get_job_queue(), version_id)
                version = db.get(SpeakerVersion, version_id)
                if queued and version is not None and get_settings().ops_separation_test_set:
                    # 10.76: another diarizer's version joins the test set.
                    get_job_queue().enqueue(
                        "separation_set",
                        {"meetings": [str(version.conversation_id)]},
                        session=db,
                    )
                log_key_blocks(db, get_storage(), version_id)
        else:
            run(version_id, get_sessionmaker(), get_storage(), get_settings(), _voiceprints())
            # 10.66: every diarizer's version gets a joint-naming companion.
            if get_settings().speaker_joint_versions:
                with get_sessionmaker().begin() as db:
                    from smriti_backend.speaker_versions.models import SpeakerVersion

                    base = db.get(SpeakerVersion, version_id)
                    if base is not None and base.status == "ready":
                        from smriti_backend.speaker_versions.service import request_joint

                        request_joint(db, get_job_queue(), base)
    except Exception as exc:
        with get_sessionmaker().begin() as db:
            fail(db, version_id, type(exc).__name__)
        raise PermanentError(f"speaker version matching failed: {type(exc).__name__}") from exc


def voice_eval(payload: dict[str, Any]) -> None:
    """The offline open-set voice matching eval (10.43-10.46): planned here (no model,
    no audio) and queued for the R730 host (10.60); `voice_score` computes the numbers."""
    from smriti_worker.voice_eval import handle

    handle(payload, get_sessionmaker(), get_storage(), get_settings())


def voice_diag(payload: dict[str, Any]) -> None:
    """Why voice matching cannot tell people apart, and the best fix as another new
    speaker version (10.59): numbers only, logged. Planned here and queued for the
    R730 host (10.60: no model or audio in the app). Runs only while
    OPS_VOICE_DIAG_MEETINGS is set: a leftover job fails at once."""
    if not (get_settings().ops_voice_diag_meetings or "").strip():
        raise PermanentError("voice_diag is switched off (OPS_VOICE_DIAG_MEETINGS empty)")
    from smriti_worker.voice_diag import handle

    handle(payload, get_sessionmaker(), get_storage(), get_settings())


def voice_score(payload: dict[str, Any]) -> None:
    """The R730 host's embeddings for a voice eval (10.60): read into memory, deleted
    from storage at once, then scored (numpy only, no model, no audio)."""
    from smriti_worker.voice_clips import score_job

    try:
        score_job(get_sessionmaker(), get_storage(), get_settings(), str(payload["embed_job_id"]))
    except (LookupError, TimeoutError, KeyError, ValueError) as exc:
        raise PermanentError(f"voice embeddings unavailable: {type(exc).__name__}") from exc


def diar_eval(payload: dict[str, Any]) -> None:
    """Speaker separation measured on a labelled meeting and the diarizer variants
    compared on it (10.49, 10.50): numbers only, logged and stored as an eval run."""
    from smriti_worker.diar_eval import handle

    handle(payload, get_sessionmaker(), get_storage(), get_settings())


def test_excerpt(payload: dict[str, Any]) -> None:
    """Cut one short excerpt for the release check (10.80), sealed in the meeting's folder."""
    from smriti_worker.test_excerpt import cut

    cut(payload, get_sessionmaker(), get_storage(), get_settings())


def separation_set(payload: dict[str, Any]) -> None:
    """Every way of separating speakers scored on all labelled blocks (10.76)."""
    from smriti_worker.separation_set import handle

    handle(payload, get_sessionmaker(), get_storage(), get_settings())


def key_eval(payload: dict[str, Any]) -> None:
    """Speaker separation and voice matching scored on a meeting's answer key (10.57)."""
    from smriti_worker.key_eval import handle_scoring

    handle_scoring(payload, get_sessionmaker(), get_storage(), get_settings())


def learn_from_key(payload: dict[str, Any]) -> None:
    """Teach enrolled voiceprints from an answer key, kept only if held-out wrong names
    do not rise (10.56)."""
    from smriti_worker.key_eval import handle_learning

    handle_learning(payload, get_sessionmaker(), get_storage(), get_settings(), get_job_queue())


def voiceprint_check(payload: dict[str, Any]) -> None:
    """Voice matching before and after an answer key taught the voiceprints (10.71)."""
    from smriti_worker.voiceprint_check import handle

    handle(payload, get_sessionmaker(), get_storage(), get_settings())


def enroll_voice(payload: dict[str, Any]) -> None:
    """Turn an enrollment recording into a voiceprint, then delete it (10.12)."""
    try:
        enrollment_id = uuid.UUID(str(payload["enrollment_id"]))
        run_enroll(
            enrollment_id,
            get_sessionmaker(),
            get_storage(),
            get_settings(),
            _voiceprints(),
            get_job_queue(),
        )
    except (KeyError, ValueError, VoiceprintsDisabled, DiarizationModelMissingError) as exc:
        raise PermanentError(str(exc)) from exc


def learn_voice(payload: dict[str, Any]) -> None:
    """Refine an enrolled person's voiceprint from a confirmed meeting (10.14)."""
    try:
        run_learn(
            _conversation_id(payload),
            str(payload["speaker_label"]),
            uuid.UUID(str(payload["user_id"])),
            get_sessionmaker(),
            get_storage(),
            get_settings(),
            _voiceprints(),
            uuid.UUID(str(payload["taught_by"])) if payload.get("taught_by") else None,
        )
    except (KeyError, ValueError, VoiceprintsDisabled, DiarizationModelMissingError) as exc:
        raise PermanentError(str(exc)) from exc


def recalibrate_voice(payload: dict[str, Any]) -> None:
    """The weekly recalibration of the suggestion threshold per organization (10.38)."""
    from smriti_backend.speaker_id.calibration import recalibrate_all

    with get_sessionmaker().begin() as db:
        recalibrate_all(db, get_settings(), str(payload["week"]))


def romanize(payload: dict[str, Any]) -> None:
    """The Roman view (10.29): rules now, IndicXlit candidates from the Indic worker
    when it is alive."""
    from smriti_backend.conversations.models import Conversation
    from smriti_backend.remote_asr.service import TRANSLIT_STAGE, worker_alive
    from smriti_worker.scripts import romanize_rules

    cid = _conversation_id(payload)
    sessions = get_sessionmaker()
    romanize_rules(cid, sessions, get_job_queue())
    settings = get_settings()
    if not settings.transliteration_worker:
        return
    with sessions.begin() as db:
        conversation = db.get(Conversation, cid)
        if conversation is None or not worker_alive(db, conversation.organization_id, settings):
            return
        get_job_queue().enqueue(TRANSLIT_STAGE, {"conversation_id": str(cid)}, session=db)


def translate_transcript(payload: dict[str, Any]) -> None:
    """The English view (10.29), only when a person asked for it."""
    from smriti_worker.scripts import translate_transcript as run

    try:
        run(_conversation_id(payload), get_sessionmaker(), get_gateway(),
            get_settings().summary_chunk_chars, get_job_queue())  # fmt: skip
    except (LLMConfigError, PromptError) as exc:
        raise PermanentError(str(exc)) from exc


HANDLERS: dict[str, Handler] = {
    "ping": ping,
    "llm_compare": llm_compare,
    "prompt_compare": prompt_compare,
    "transcribe": transcribe,
    "diarize": diarize,
    "screen": screen,
    "summarize": summarize,
    "evaluate_summary": evaluate_summary,
    "meeting_email": meeting_email,
    "index": index,
    "extract_actions": extract_actions,
    "follow_up": follow_up,
    "mark_overdue": mark_overdue,
    "voice_enrollment_digest": voice_enrollment_digest,
    "ingest_transcription": ingest_transcription,
    "measure_levels": measure_levels,
    "answer_question": answer_question,
    "assistant_reply": assistant_reply,
    "purge_files": purge_files,
    "identify_speakers": identify_speakers,
    "voice_eval": voice_eval,
    "voice_diag": voice_diag,
    "voice_score": voice_score,
    "diar_eval": diar_eval,
    "match_candidate": match_candidate,
    "separation_set": separation_set,
    "test_excerpt": test_excerpt,
    "key_eval": key_eval,
    "learn_from_key": learn_from_key,
    "voiceprint_check": voiceprint_check,
    "enroll_voice": enroll_voice,
    "learn_voice": learn_voice,
    "recalibrate_voice": recalibrate_voice,
    "romanize": romanize,
    "translate_transcript": translate_transcript,
}
