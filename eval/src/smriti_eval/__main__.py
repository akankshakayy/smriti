"""Evaluation entry point.

python -m smriti_eval asr                         # score the transcription golden set (make eval)
python -m smriti_eval asr --include-drafts        # also uncorrected drafts (smoke test only)
python -m smriti_eval asr --sample seo-ai-agents  # just these samples
python -m smriti_eval asr-draft <conversation id> <sample name>   # draft a sample from Smriti
"""

import argparse
import logging
import sys
import uuid

from smriti_backend.db import get_sessionmaker
from smriti_backend.settings import get_settings
from smriti_backend.storage import get_storage
from smriti_eval import asr_eval
from smriti_eval.drafts import DraftError, write_draft
from smriti_eval.golden import GoldenError, load_all


def _asr(sample_ids: list[str], include_drafts: bool) -> int:
    from smriti_worker.asr import get_transcriber
    from smriti_worker.diarization import get_diarizer

    samples = load_all()
    if sample_ids:
        unknown = set(sample_ids) - {s.id for s in samples}
        if unknown:
            raise GoldenError(f"no such sample: {', '.join(sorted(unknown))}")
        samples = [s for s in samples if s.id in sample_ids]
    drafts = [s.id for s in samples if s.status == "draft"]
    if not include_drafts:
        samples = [s for s in samples if s.status != "draft"]
    if drafts and not include_drafts:
        print(f"skipping {len(drafts)} draft sample(s) not yet corrected: {', '.join(drafts)}")
    if not samples:
        print("no verified samples to score (correct a draft and set reference_status: verified)")
        return 1
    if include_drafts and drafts:
        print("WARNING: drafts are the pipeline's own output; their scores mean nothing yet.")
    result, path = asr_eval.run(samples, get_transcriber(), get_diarizer(), get_settings())
    print(asr_eval.format_table(result))
    print(f"\nresults: {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="smriti_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    asr = commands.add_parser("asr", help="score transcription and diarization on the golden set")
    asr.add_argument("--sample", action="append", default=[], help="only this sample (repeatable)")
    asr.add_argument("--include-drafts", action="store_true", help="also score uncorrected drafts")
    draft = commands.add_parser("asr-draft", help="draft a golden sample from a stored recording")
    draft.add_argument("conversation_id", type=uuid.UUID)
    draft.add_argument("sample_name")
    args = parser.parse_args()
    logging.basicConfig(
        level=get_settings().log_level, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        if args.command == "asr":
            return _asr(args.sample, args.include_drafts)
        path = write_draft(
            args.conversation_id, args.sample_name, get_sessionmaker(), get_storage()
        )
        print(f"draft written to {path}")
        return 0
    except (GoldenError, DraftError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
