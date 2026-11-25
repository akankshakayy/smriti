"""Evaluation entry point.

python -m smriti_eval asr                         # score the transcription golden set (make eval)
python -m smriti_eval asr --include-drafts        # also uncorrected drafts (smoke test only)
python -m smriti_eval asr --sample seo-ai-agents  # just these samples
python -m smriti_eval asr --normalize             # + glossary/script normalized version
python -m smriti_eval asr-turns [--turns reference]  # whole-track pieces vs per-turn transcription
python -m smriti_eval asr-draft <conversation id> <sample name>   # draft a sample from Smriti
python -m smriti_eval qa                          # score search on the question golden set
python -m smriti_eval answers                     # score the Q&A agent's cited answers (real LLM)
python -m smriti_eval actions                     # score action point extraction and follow-up
python -m smriti_eval golden-pack                 # draft packs for meetings in golden/selected.txt
python -m smriti_eval all                         # every suite (make eval)

Golden clips (plan 4.2.2; samples start "to_correct" and are scored once verified):
python -m smriti_eval golden-import-calls <stt_bench dir> <compare_share.html>
python -m smriti_eval golden-fetch <conversation id>... [--longest-in-room]  # asks for login
python -m smriti_eval golden-clips <conversation id>=<count>...   # from golden-fetch's copies
python -m smriti_eval golden-draft [--sample ...]  # on-prem recognizer drafts (ASR_PROVIDER)
python -m smriti_eval correct [--port 8765]       # correction page: you type the reference

--llm-provider ollama|vllm|claude_cli (answers, actions, golden-pack, all) runs the LLM
suites with that provider instead of LLM_PROVIDER, to compare them; results record it.
--asr-provider faster_whisper --asr-provider sarvam (asr, all) scores each recognizer on
the same samples and prints the totals side by side (WER, CER, missed speech, RTF).
claude_cli and sarvam are cloud services: development only, CLOUD_ALLOWED_RECORDINGS only
(sarvam scores only samples drafted from an allowed meeting).
"""

import argparse
import json
import logging
import os
import sys
import uuid
from pathlib import Path

from smriti_backend.db import get_sessionmaker
from smriti_backend.settings import get_settings
from smriti_backend.storage import get_storage
from smriti_eval import actions_eval, answer_eval, asr_eval, golden_pack, qa_eval
from smriti_eval.drafts import DraftError, write_draft
from smriti_eval.golden import GoldenError, load_all, scorable
from smriti_eval.golden_import import GoldenImportError

LLM_PROVIDERS = ("ollama", "vllm", "claude_cli")


def use_llm_provider(provider: str | None) -> None:
    """Run the LLM suites with `provider`: every component (gateway, agent tools,
    cloud scope) reads the same settings, so the override goes in the environment."""
    if not provider:
        return
    from smriti_backend.llm import get_gateway

    os.environ["LLM_PROVIDER"] = provider
    get_settings.cache_clear()
    get_gateway.cache_clear()
    print(f"LLM provider: {provider}")


ASR_PROVIDERS = ("faster_whisper", "sarvam")


def cloud_samples(samples: list, settings: object) -> tuple[list, str | None]:  # type: ignore[type-arg]
    """The samples a cloud recognizer may hear (rule 1): development only, and only
    samples drafted from a meeting in CLOUD_ALLOWED_RECORDINGS."""
    from smriti_backend import cloud

    if not cloud.is_development(settings):  # type: ignore[arg-type]
        return [], "cloud providers need ENVIRONMENT=development"
    allowed = {str(c) for c in settings.cloud_allowed_recordings}  # type: ignore[attr-defined]
    kept = [s for s in samples if s.conversation_id in allowed]
    left_out = [s.id for s in samples if s.conversation_id not in allowed]
    note = (
        f"not in CLOUD_ALLOWED_RECORDINGS (or no drafted_from meeting): {', '.join(left_out)}"
        if left_out
        else None
    )
    return kept, note


def _asr(
    sample_ids: list[str],
    include_drafts: bool,
    providers: list[str] | None = None,
    normalize: bool = False,
) -> int:
    from smriti_worker.asr import build_transcriber
    from smriti_worker.diarization import get_diarizer

    samples = load_all()
    if sample_ids:
        unknown = set(sample_ids) - {s.id for s in samples}
        if unknown:
            raise GoldenError(f"no such sample: {', '.join(sorted(unknown))}")
        samples = [s for s in samples if s.id in sample_ids]
    drafts = [s.id for s in samples if s.status == "draft"]
    waiting = [s.id for s in samples if s.status == "to_correct"]
    if waiting:
        print(f"skipping {len(waiting)} sample(s) whose reference is not typed yet (to_correct)")
    if drafts and not include_drafts:
        print(f"skipping {len(drafts)} draft sample(s) not yet corrected: {', '.join(drafts)}")
    samples = scorable(samples, include_drafts)
    if not samples:
        print("asr: no verified samples to score; skipped (correct a draft, then set it verified)")
        return 0
    if include_drafts and drafts:
        print("WARNING: drafts are the pipeline's own output; their scores mean nothing yet.")
    base = get_settings()
    normalizer = None
    if normalize:
        from smriti_eval import normalized

        built, terms = normalized.build()
        normalizer = normalized.derived(built)
        print(f"normalization: {terms} glossary entries + the transliteration dictionary")
    results = {}
    for provider in providers or [base.asr_provider]:
        settings = base.model_copy(update={"asr_provider": provider})
        transcriber = build_transcriber(settings)
        scored = samples
        if getattr(transcriber, "is_cloud", False):
            scored, note = cloud_samples(samples, settings)
            if note:
                print(f"{provider}: skipping samples {note}")
            if not scored:
                print(f"{provider}: no sample may be sent to it; skipped")
                continue
        result, path = asr_eval.run(
            scored, transcriber, get_diarizer(), settings, normalizer=normalizer
        )
        print(f"\n== {provider} ({transcriber.model_name})")
        print(asr_eval.format_table(result))
        print(asr_eval.format_unclear(result["totals"]))
        print("\nby category:")
        print(asr_eval.format_breakdown(result["totals"]))
        if "normalized_totals" in result:
            print("\nafter glossary + script normalization (derived version):")
            print(asr_eval.format_breakdown(result["normalized_totals"]))
        _store(path)
        results[provider] = result
    if len(results) > 1:
        print("\n== comparison (totals)")
        print(asr_eval.format_comparison(results))
    return 0


def _asr_turns(sample_ids: list[str], include_drafts: bool, turn_source: str) -> int:
    from smriti_eval import turns_eval
    from smriti_worker.asr import build_transcriber
    from smriti_worker.diarization import get_diarizer

    samples = load_all()
    if sample_ids:
        samples = [s for s in samples if s.id in sample_ids]
    samples = scorable(samples, include_drafts)
    if not samples:
        print("asr-turns: no verified samples; skipped (or pass --include-drafts)")
        return 0
    if include_drafts:
        print("WARNING: drafts are a pipeline's own output; their scores mean nothing yet.")
    settings = get_settings()
    transcriber = build_transcriber(settings)
    if getattr(transcriber, "is_cloud", False):
        samples, note = cloud_samples(samples, settings)
        if note:
            print(f"skipping samples {note}")
    result, path = turns_eval.run(
        samples, transcriber, get_diarizer(), settings, turn_source=turn_source
    )
    print(turns_eval.format_comparison(result))
    print(f"cuts: {result['cuts']}")
    _store(path)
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
    print()
    _store(path)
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
        provider=gateway.provider,
    )
    print(answer_eval.format_table(result))
    print()
    _store(path)
    return 0


def _actions(include_drafts: bool) -> int:
    from smriti_backend.llm import get_gateway

    meetings, followups = actions_eval.load_meetings(), actions_eval.load_followups()
    drafts = [m.id for m in meetings if m.status == "draft"] + [
        c.id for c in followups if c.status == "draft"
    ]
    if not include_drafts:
        meetings = [m for m in meetings if m.status == "verified"]
        followups = [c for c in followups if c.status == "verified"]
        if drafts:
            print(f"skipping {len(drafts)} draft file(s) not yet checked: {', '.join(drafts)}")
    if not meetings and not followups:
        print("actions: no verified meetings or follow-up cases to score; skipped")
        return 0
    settings, sessions, gateway = get_settings(), get_sessionmaker(), get_gateway()
    from smriti_backend.actions.extraction import PROMPT_VERSION

    result, path = actions_eval.run(
        meetings,
        followups,
        actions_eval.pipeline_extractor(sessions, gateway, settings),
        actions_eval.pipeline_follow_upper(sessions, gateway, settings),
        config={
            "provider": gateway.provider,
            "model": gateway.model_name,
            "prompts": PROMPT_VERSION,
        },
    )
    print(actions_eval.format_table(result))
    print()
    _store(path)
    return 0


def _golden_pack() -> int:
    from datetime import UTC, datetime

    from smriti_backend.llm import get_gateway

    ids = golden_pack.read_selected()
    if not ids:
        print(f"no meetings listed in {golden_pack.SELECTED} (one conversation id per line)")
        return 0
    report = golden_pack.build_pack(
        ids, get_sessionmaker(), get_storage(), get_gateway(),
        generated=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
    )  # fmt: skip
    for cid, what in report:
        print(f"{cid}: {what}")
    print(f"\npacks: {golden_pack.PACK} (open each README.md)")
    return 0


def _golden_import_calls(bench: str, html: str) -> int:
    from pathlib import Path

    from smriti_eval.golden_import import import_sahayak

    created = import_sahayak(Path(bench), Path(html))
    print(f"created {len(created)} sample(s): {', '.join(created) or 'none (all exist)'}")
    return 0


def _golden_clips(specs: list[str]) -> int:
    from smriti_eval import golden_meetings

    allowed = {str(c) for c in get_settings().cloud_allowed_recordings}
    for spec in specs:
        cid, _, count = spec.partition("=")
        meeting = golden_meetings.load_meeting(golden_meetings.SOURCES_DIR / cid)
        created = golden_meetings.make_clips(meeting, int(count or 3), allowed)
        print(f"{cid}: {', '.join(created) or 'no new clips'}")
    return 0


def _golden_draft(sample_ids: list[str]) -> int:
    import json

    from smriti_eval.golden import GOLDEN_DIR, META_FILE
    from smriti_eval.golden_import import onprem_draft
    from smriti_eval.golden_import import write_draft as write_golden_draft
    from smriti_worker.asr import build_transcriber
    from smriti_worker.diarization import get_diarizer

    settings = get_settings()
    transcriber = build_transcriber(settings)
    diarizer = get_diarizer()
    name = f"{getattr(transcriber, 'provider', 'faster_whisper')}_{settings.asr_model}".replace(
        "/", "_"
    ).replace(".", "_")
    for path in sorted(p for p in GOLDEN_DIR.iterdir() if (p / META_FILE).exists()):
        if sample_ids and path.name not in sample_ids:
            continue
        meta = json.loads((path / META_FILE).read_text(encoding="utf-8"))
        if any(d["name"] == name for d in meta.get("drafts", [])):
            continue
        draft = onprem_draft(path, transcriber, diarizer, name)
        write_golden_draft(path, draft)
        print(f"{path.name}: draft {name} ({len(draft.lines)} lines)", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="smriti_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    asr = commands.add_parser("asr", help="score transcription and diarization on the golden set")
    asr.add_argument("--sample", action="append", default=[], help="only this sample (repeatable)")
    asr.add_argument("--include-drafts", action="store_true", help="also score uncorrected drafts")
    asr.add_argument(
        "--asr-provider",
        action="append",
        choices=ASR_PROVIDERS,
        help="score with this recognizer (repeat to compare; default ASR_PROVIDER)",
    )
    asr.add_argument(
        "--normalize",
        action="store_true",
        help="also score the glossary + script normalized derived version (no LLM)",
    )
    turns = commands.add_parser(
        "asr-turns", help="experiment: whole-track pieces vs per-speaker-turn transcription"
    )
    turns.add_argument("--sample", action="append", default=[])
    turns.add_argument("--include-drafts", action="store_true")
    turns.add_argument(
        "--turns",
        choices=("diarizer", "reference"),
        default="diarizer",
        help="where turns come from (reference = perfect diarization, an upper bound)",
    )
    qa = commands.add_parser("qa", help="score search on the question golden set (recall@k, MRR)")
    qa.add_argument("--include-drafts", action="store_true", help="also score unchecked drafts")
    answers = commands.add_parser("answers", help="score the Q&A agent's cited answers")
    answers.add_argument("--include-drafts", action="store_true", help="also score drafts")
    acts = commands.add_parser("actions", help="score action point extraction and follow-up")
    acts.add_argument("--include-drafts", action="store_true", help="also score drafts")
    pack = commands.add_parser(
        "golden-pack", help="draft golden packs for meetings in selected.txt"
    )
    every = commands.add_parser("all", help="every suite (make eval)")
    every.add_argument("--include-drafts", action="store_true")
    every.add_argument("--asr-provider", action="append", choices=ASR_PROVIDERS)
    for sub in (answers, acts, pack, every):
        sub.add_argument(
            "--llm-provider", choices=LLM_PROVIDERS, help="instead of LLM_PROVIDER (compare)"
        )
    calls = commands.add_parser("golden-import-calls", help="Sahayak call recordings as samples")
    calls.add_argument("bench_dir")
    calls.add_argument("html")
    fetch = commands.add_parser("golden-fetch", help="copy meetings from a Smriti API (login)")
    fetch.add_argument("conversation_id", nargs="*")
    fetch.add_argument("--api", default="https://indev.eko.in/smriti/api")
    fetch.add_argument("--longest-in-room", action="store_true")
    clips = commands.add_parser("golden-clips", help="cut 2-5 minute clips from fetched meetings")
    clips.add_argument("spec", nargs="+", help="<conversation id>=<number of clips>")
    gdraft = commands.add_parser("golden-draft", help="add on-prem recognizer drafts to samples")
    gdraft.add_argument("--sample", action="append", default=[])
    correct = commands.add_parser("correct", help="correction page (127.0.0.1)")
    correct.add_argument("--port", type=int, default=8765)
    draft = commands.add_parser("asr-draft", help="draft a golden sample from a stored recording")
    draft.add_argument("conversation_id", type=uuid.UUID)
    draft.add_argument("sample_name")
    args = parser.parse_args()
    logging.basicConfig(
        level=get_settings().log_level, format="%(levelname)s %(name)s: %(message)s"
    )
    if args.command in SUITES:
        _print_coverage()
        try:
            return _dispatch(args)
        finally:
            _print_coverage()
    return _dispatch(args)


SUITES = ("asr", "asr-turns", "qa", "answers", "actions", "all")


def _store(path: Path) -> None:
    """Print the result file and keep its numbers in the database (eval_runs, for the
    performance dashboard, plan 16.3). Never fails the eval: without a database the
    file can be imported later (`smriti_backend.cli eval-import`, or the dashboard)."""
    print(f"results: {path}")
    try:
        from smriti_backend.db import get_sessionmaker
        from smriti_backend.metrics.evals import import_result

        with get_sessionmaker().begin() as db:
            import_result(db, json.loads(path.read_text(encoding="utf-8")), path.name)
        print("stored in the database for the performance dashboard")
    except Exception as exc:  # noqa: BLE001
        print(f"not stored in the database ({type(exc).__name__}); import it later")


def _print_coverage() -> None:
    """Every eval report states what the golden set covers (plan 4.2.2)."""
    from smriti_eval.coverage import banner

    line = banner()
    if line:
        print(f"\n{line}\n", flush=True)


def _dispatch(args: argparse.Namespace) -> int:
    try:
        use_llm_provider(getattr(args, "llm_provider", None))
        if args.command == "asr":
            return _asr(args.sample, args.include_drafts, args.asr_provider, args.normalize)
        if args.command == "asr-turns":
            return _asr_turns(args.sample, args.include_drafts, args.turns)
        if args.command == "qa":
            return _qa(args.include_drafts)
        if args.command == "answers":
            return _answers(args.include_drafts)
        if args.command == "actions":
            return _actions(args.include_drafts)
        if args.command == "golden-pack":
            return _golden_pack()
        if args.command == "golden-import-calls":
            return _golden_import_calls(args.bench_dir, args.html)
        if args.command == "golden-fetch":
            from smriti_eval.golden_meetings import fetch as fetch_meetings

            fetch_meetings(args.api, args.conversation_id, args.longest_in_room)
            return 0
        if args.command == "golden-clips":
            return _golden_clips(args.spec)
        if args.command == "golden-draft":
            return _golden_draft(args.sample)
        if args.command == "correct":
            from smriti_eval.correct import serve

            serve(port=args.port)
            return 0
        if args.command == "all":
            return (
                _asr([], args.include_drafts, args.asr_provider)
                or _qa(args.include_drafts)
                or _answers(args.include_drafts)
                or _actions(args.include_drafts)
            )
        path = write_draft(
            args.conversation_id, args.sample_name, get_sessionmaker(), get_storage()
        )
        print(f"draft written to {path}")
        return 0
    except (GoldenError, DraftError, GoldenImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
