"""Worker entry point.

python -m smriti_worker run                       # start the worker (make worker)
python -m smriti_worker enqueue ping '{"x": 1}'   # add a job, e.g. to test
python -m smriti_worker backfill-diarize          # diarize transcripts made before that stage
python -m smriti_worker backfill-summarize        # summarize current transcripts that have none
python -m smriti_worker backfill-index            # build search chunks where they are missing
python -m smriti_worker backfill-screen           # PII-screen current transcripts not yet screened
python -m smriti_worker backfill-actions          # extract action points where not yet extracted
python -m smriti_worker backfill-follow-up        # follow up open action points in meetings
python -m smriti_worker backfill-evaluate         # check summaries not evaluated yet
python -m smriti_worker backfill-word-confidence  # per-word confidence from raw ASR output
python -m smriti_worker backfill-metrics          # transcription numbers from raw ASR output
python -m smriti_worker mark-overdue              # store overdue statuses now (also daily)
python -m smriti_worker retranscribe <conversation>  # new raw version (e.g. after an ASR fix)
"""

import argparse
import json
import logging
import signal
import threading
import time
import uuid
from pathlib import Path
from types import FrameType, SimpleNamespace

from smriti_backend.actions.overdue import ensure_daily_job, mark_overdue
from smriti_backend.actions.status import local_today
from smriti_backend.db import get_sessionmaker
from smriti_backend.jobs import get_job_queue
from smriti_backend.killswitch.service import AI_STAGES, ai_enabled
from smriti_backend.meeting_email.service import ensure_evening_job, ensure_ready_sends
from smriti_backend.remote_asr.health import check_workers
from smriti_backend.remote_asr.service import REMOTE_STAGES, hand_over_stale
from smriti_backend.settings import get_settings
from smriti_backend.speaker_id.calibration import ensure_weekly_job as ensure_weekly_calibration
from smriti_backend.speaker_id.enrollment_admin import ensure_daily_digest
from smriti_backend.storage import get_storage
from smriti_backend.telemetry.direct import DirectTelemetry
from smriti_backend.test_excerpts.service import purge as purge_excerpts
from smriti_backend.voice_host.service import STAGE as VOICE_EMBED_STAGE
from smriti_backend.voice_host.service import on_startup, purge_stale
from smriti_worker import actions, diarize, index, screen, summarize
from smriti_worker.runner import RunnerConfig, run_forever
from smriti_worker.stages import HANDLERS
from smriti_worker.transcribe import latest_raw_transcript_id


def _run() -> None:
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        logging.getLogger(__name__).info(
            "stopping after the current job (press Ctrl+C again to force)"
        )
        stop.set()
        signal.signal(signum, signal.SIG_DFL)

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    settings = get_settings()
    sessions = get_sessionmaker()
    # 10.60: no temporary voice embeddings survive a restart.
    with sessions.begin() as db:
        on_startup(db, get_storage())

    def paused_stages() -> frozenset[str]:
        # The global AI kill switch: AI stages wait (not fail) while it is off.
        with sessions() as db:
            # The Indic worker's jobs are never run here (10.17).
            # Nor the R730 voice runner's (10.60).
            return (
                frozenset(REMOTE_STAGES)
                | {VOICE_EMBED_STAGE}
                | (frozenset() if ai_enabled(db) else AI_STAGES)
            )

    last_day: list[str] = []
    last_handover = [0.0]

    def daily() -> None:
        # Every minute: remote transcription waiting while the Indic worker is down
        # goes to the fallback providers (10.17).
        now = time.monotonic()
        if now - last_handover[0] >= 60:
            last_handover[0] = now
            with sessions.begin() as db:
                hand_over_stale(db, get_job_queue(), settings)
            # 10.61: an Indic worker that stopped calling in (or came back) is an
            # outage: admins are alerted, the app shows a banner.
            with sessions.begin() as db:
                check_workers(db, settings)
            # 10.60: temporary voice embeddings past their use or 24 hours go.
            with sessions.begin() as db:
                purge_stale(db, get_storage(), settings)
            # 10.80: test excerpts past their meeting's retention, or off the list, go.
            with sessions.begin() as db:
                purge_excerpts(db, get_storage(), settings)
            # 18.6: the evening e-mail of approved meetings, once a day.
            with sessions.begin() as db:
                ensure_evening_job(db, get_job_queue(), settings)
                ensure_ready_sends(db, get_job_queue(), settings)
        # Once per IST day: queue the overdue check (plan 10.7), the voice
        # enrollment summary for admins (10.12 follow-up) and, once per ISO week, the
        # voice matching recalibration (10.38).
        today = local_today().isoformat()
        if last_day[-1:] != [today]:
            with sessions.begin() as db:
                ensure_daily_job(db, get_job_queue())
                ensure_daily_digest(db, get_job_queue(), local_today())
                ensure_weekly_calibration(db, get_job_queue(), local_today())
            last_day.append(today)

    run_forever(
        get_job_queue(),
        HANDLERS,
        settings.worker_poll_interval_seconds,
        stop,
        RunnerConfig.from_settings(settings),
        DirectTelemetry(sessions),
        paused_stages,
        daily,
        settings.worker_slots,
    )


def _enqueue(stage: str, payload: str) -> None:
    job_id = get_job_queue().enqueue(stage, json.loads(payload))
    print(job_id)


def _backfill(stage: str) -> None:
    module = {
        "diarize": diarize,
        "screen": screen,
        "summarize": summarize,
        "index": index,
        "actions": actions,
        "follow-up": SimpleNamespace(enqueue_missing=actions.enqueue_missing_follow_ups),
        "evaluate": SimpleNamespace(enqueue_missing=actions.enqueue_missing_evaluations),
    }[stage]
    ids = module.enqueue_missing(get_sessionmaker(), get_job_queue())
    print(f"enqueued {stage} for {len(ids)} conversation(s)")
    for conversation_id in ids:
        print(conversation_id)


def _retranscribe(conversation_id: str) -> None:
    """Queue a new raw ASR version next to the newest one; diarize and summarize
    follow it. Nothing existing is modified (CLAUDE.md rule 2)."""
    conversation = uuid.UUID(conversation_id)
    with get_sessionmaker()() as session:
        latest = latest_raw_transcript_id(session, conversation)
    if latest is None:
        raise SystemExit(
            f"{conversation} has no raw transcript yet; it is transcribed on completion"
        )
    payload = {"conversation_id": str(conversation), "replaces": str(latest)}
    print(get_job_queue().enqueue("transcribe", payload))


def main() -> None:
    parser = argparse.ArgumentParser(prog="smriti_worker")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="poll the jobs table and run pending stages")
    indic = commands.add_parser(
        "indic-worker", help="the Indic worker on the host: transcribe remote jobs over HTTPS"
    )
    indic.add_argument("--once", action="store_true", help="at most one job, then exit")
    indic.add_argument(
        "--evaluate-enhancement",
        action="store_true",
        help="take only speech-enhancement trial jobs (needs DeepFilterNet)",
    )
    check = commands.add_parser(
        "release-check", help="on the host: real recordings end to end before a release (10.79)"
    )
    check.add_argument("passed", type=Path, help="where to write what code passed")
    check.add_argument("--folder", type=Path, help="recordings here, instead of the app's")
    separation = commands.add_parser(
        "separation-host",
        help="on the host: separate past meetings as live ones are today (10.72)",
    )
    separation.add_argument("--once", action="store_true", help="at most one job, then exit")
    separation.add_argument("--wait-minutes", type=float, default=0, help="wait for work")
    voice = commands.add_parser(
        "voice-host", help="the voice-model runner on the R730 host: voice eval embeddings (10.60)"
    )
    voice.add_argument("--once", action="store_true", help="at most one job, then exit")
    voice.add_argument("--progress", help="also append progress lines (numbers only) here")
    commands.add_parser(
        "voice-commands",
        help="the voice-command recognizer on the host: short spoken commands (18.9)",
    )
    relay = commands.add_parser(
        "llm-relay", help="the on-prem LLM relay on the host: the app's LLM calls on Ollama (10.24)"
    )
    relay.add_argument("--once", action="store_true", help="at most one call, then exit")
    enqueue = commands.add_parser("enqueue", help="add a job to the queue")
    enqueue.add_argument("stage", choices=sorted(HANDLERS))
    enqueue.add_argument("payload", nargs="?", default="{}", help="JSON object")
    commands.add_parser(
        "backfill-diarize", help="enqueue diarize for transcribed, not yet diarized conversations"
    )
    commands.add_parser(
        "backfill-index", help="enqueue index for meetings whose current transcript has no chunks"
    )
    commands.add_parser(
        "backfill-evaluate", help="enqueue evaluate_summary for summaries not evaluated yet"
    )
    commands.add_parser(
        "backfill-word-confidence", help="store per-word confidence from existing raw ASR output"
    )
    commands.add_parser(
        "backfill-metrics", help="store transcription numbers (16.7) from existing raw ASR output"
    )
    commands.add_parser(
        "voice-eval", help="queue the open-set voice matching eval for the R730 host (10.43, 10.60)"
    )
    commands.add_parser("mark-overdue", help="store overdue statuses now (normally daily)")
    commands.add_parser(
        "backfill-follow-up", help="enqueue follow_up where the current version has none"
    )
    commands.add_parser(
        "backfill-actions", help="enqueue extract_actions where the current version has none"
    )
    commands.add_parser(
        "backfill-screen", help="enqueue screen for current transcripts not yet PII-screened"
    )
    commands.add_parser(
        "backfill-summarize",
        help="enqueue summarize for conversations whose current transcript has no summary",
    )
    retranscribe = commands.add_parser(
        "retranscribe", help="queue a new raw transcript version of a conversation"
    )
    retranscribe.add_argument("conversation_id")
    args = parser.parse_args()

    logging.basicConfig(
        level=get_settings().log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command == "llm-relay":
        from smriti_backend.llm.relay import serve

        return serve(get_settings(), once=args.once)
    if args.command == "release-check":
        from smriti_worker.release_check import main as release_check

        return release_check(args.passed, args.folder)
    if args.command == "separation-host":
        from smriti_worker.separation_host import main as separation_main

        return separation_main(once=args.once, wait_minutes=args.wait_minutes)
    if args.command == "voice-host":
        from smriti_worker.voice_host import main as voice_main

        return voice_main(once=args.once, progress_path=args.progress)
    if args.command == "voice-commands":
        from smriti_worker.voice_commands import main as voice_commands_main

        return voice_commands_main()
    if args.command == "indic-worker":
        from smriti_worker.indic_worker import main as indic_main

        return indic_main(once=args.once, evaluate=args.evaluate_enhancement)
    if args.command == "run":
        _run()
    elif args.command == "retranscribe":
        _retranscribe(args.conversation_id)
    elif args.command == "backfill-metrics":
        from smriti_backend.metrics.collect import backfill_runs
        from smriti_backend.storage import get_storage

        filled = backfill_runs(get_sessionmaker(), get_storage())
        print(f"transcription numbers stored for {filled} version(s)")
    elif args.command == "backfill-word-confidence":
        from smriti_backend.conversations.confidence import backfill_words
        from smriti_backend.storage import get_storage

        filled = backfill_words(get_sessionmaker(), get_storage())
        print(f"word confidences stored for {filled} segment(s)")
    elif args.command == "voice-eval":
        from smriti_worker.voice_eval import plan as plan_voice_eval

        print(plan_voice_eval(get_sessionmaker(), get_storage(), get_settings()))
    elif args.command == "mark-overdue":
        with get_sessionmaker().begin() as db:
            changed = mark_overdue(db)
        print(f"{len(changed)} action point(s) changed status")
    elif args.command in (
        "backfill-diarize",
        "backfill-screen",
        "backfill-summarize",
        "backfill-index",
        "backfill-actions",
        "backfill-follow-up",
        "backfill-evaluate",
    ):
        _backfill(args.command.removeprefix("backfill-"))
    else:
        _enqueue(args.stage, args.payload)


if __name__ == "__main__":
    main()
