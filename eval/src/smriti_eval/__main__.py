"""Evaluation entry point.

python -m smriti_eval asr                         # score the transcription golden set (make eval)
python -m smriti_eval asr --include-drafts        # also uncorrected drafts (smoke test only)
python -m smriti_eval asr --sample seo-ai-agents  # just these samples
python -m smriti_eval asr-draft <conversation id> <sample name>   # draft a sample from Smriti
python -m smriti_eval qa                          # score search on the question golden set
python -m smriti_eval answers                     # score the Q&A agent's cited answers (real LLM)
python -m smriti_eval all                         # every suite (make eval)
"""

import argparse
import logging
import sys
import uuid

from smriti_backend.db import get_sessionmaker
from smriti_backend.settings import get_settings
from smriti_backend.storage import get_storage
from smriti_eval import answer_eval, asr_eval, qa_eval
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
        print("asr: no verified samples to score; skipped (correct a draft, then set it verified)")
        return 0
    if include_drafts and drafts:
        print("WARNING: drafts are the pipeline's own output; their scores mean nothing yet.")
    result, path = asr_eval.run(samples, get_transcriber(), get_diarizer(), get_settings())
    print(asr_eval.format_table(result))
    print(f"\nresults: {path}")
    return 0


def _qa(include_drafts: bool) -> int:
    from smriti_backend.db import get_sessionmaker
    from smriti_backend.llm.embeddings import get_embedding_gateway

    questions = qa_eval.load_all()
    drafts = [q.id for q in questions if q.status == "draft"]
    if not include_drafts:
        questions = [q for q in questions if q.status != "draft"]
        if drafts:
            print(f"skipping {len(drafts)} draft question(s) not yet checked: {', '.join(drafts)}")
    if not questions:
        print("qa: no verified questions to score; skipped (check a draft, then set it verified)")
        return 0
    with get_sessionmaker()() as db:
        result, path = qa_eval.run(questions, db, get_embedding_gateway(), get_settings())
    print(qa_eval.format_table(result))
    print(f"\nresults: {path}")
    return 0


def _answers(include_drafts: bool) -> int:
    from smriti_backend.db import get_sessionmaker
    from smriti_backend.llm import get_gateway
    from smriti_backend.qa.agent import QAAgent

    questions = qa_eval.load_all()
    drafts = [q.id for q in questions if q.status == "draft"]
    if not include_drafts:
        questions = [q for q in questions if q.status != "draft"]
        if drafts:
            print(f"skipping {len(drafts)} draft question(s) not yet checked: {', '.join(drafts)}")
    if not questions:
        print("answers: no verified questions to score; skipped")
        return 0
    settings, sessions, gateway = get_settings(), get_sessionmaker(), get_gateway()
    result, path = answer_eval.run(
        questions,
        sessions,
        QAAgent.from_settings(sessions, gateway, settings),
        settings,
        model=gateway.model_name,
    )
    print(answer_eval.format_table(result))
    print(f"\nresults: {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="smriti_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    asr = commands.add_parser("asr", help="score transcription and diarization on the golden set")
    asr.add_argument("--sample", action="append", default=[], help="only this sample (repeatable)")
    asr.add_argument("--include-drafts", action="store_true", help="also score uncorrected drafts")
    qa = commands.add_parser("qa", help="score search on the question golden set (recall@k, MRR)")
    qa.add_argument("--include-drafts", action="store_true", help="also score unchecked drafts")
    answers = commands.add_parser("answers", help="score the Q&A agent's cited answers")
    answers.add_argument("--include-drafts", action="store_true", help="also score drafts")
    every = commands.add_parser("all", help="every suite (make eval)")
    every.add_argument("--include-drafts", action="store_true")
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
        if args.command == "qa":
            return _qa(args.include_drafts)
        if args.command == "answers":
            return _answers(args.include_drafts)
        if args.command == "all":
            return (
                _asr([], args.include_drafts)
                or _qa(args.include_drafts)
                or _answers(args.include_drafts)
            )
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
