"""Worker entry point.

python -m smriti_worker run                       # start the worker (make worker)
python -m smriti_worker enqueue ping '{"x": 1}'   # add a job, e.g. to test
python -m smriti_worker backfill-diarize          # diarize transcripts made before that stage
python -m smriti_worker backfill-summarize        # summarize current transcripts that have none
"""

import argparse
import json
import logging
import signal
import threading
from types import FrameType

from smriti_backend.db import get_sessionmaker
from smriti_backend.jobs import get_job_queue
from smriti_backend.settings import get_settings
from smriti_worker import diarize, summarize
from smriti_worker.runner import run_forever
from smriti_worker.stages import HANDLERS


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
    run_forever(get_job_queue(), HANDLERS, get_settings().worker_poll_interval_seconds, stop)


def _enqueue(stage: str, payload: str) -> None:
    job_id = get_job_queue().enqueue(stage, json.loads(payload))
    print(job_id)


def _backfill(stage: str) -> None:
    module = {"diarize": diarize, "summarize": summarize}[stage]
    ids = module.enqueue_missing(get_sessionmaker(), get_job_queue())
    print(f"enqueued {stage} for {len(ids)} conversation(s)")
    for conversation_id in ids:
        print(conversation_id)


def main() -> None:
    parser = argparse.ArgumentParser(prog="smriti_worker")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="poll the jobs table and run pending stages")
    enqueue = commands.add_parser("enqueue", help="add a job to the queue")
    enqueue.add_argument("stage", choices=sorted(HANDLERS))
    enqueue.add_argument("payload", nargs="?", default="{}", help="JSON object")
    commands.add_parser(
        "backfill-diarize", help="enqueue diarize for transcribed, not yet diarized conversations"
    )
    commands.add_parser(
        "backfill-summarize",
        help="enqueue summarize for conversations whose current transcript has no summary",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=get_settings().log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command == "run":
        _run()
    elif args.command in ("backfill-diarize", "backfill-summarize"):
        _backfill(args.command.removeprefix("backfill-"))
    else:
        _enqueue(args.stage, args.payload)


if __name__ == "__main__":
    main()
