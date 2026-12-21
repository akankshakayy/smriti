"""Evaluation entry point.

python -m smriti_eval asr                         # score the transcription golden set (make eval)
python -m smriti_eval asr --include-drafts        # also uncorrected drafts (smoke test only)
python -m smriti_eval asr --sample seo-ai-agents  # just these samples
python -m smriti_eval asr --normalize             # + glossary/script normalized version
python -m smriti_eval asr-turns [--turns reference]  # whole-track pieces vs per-turn transcription
python -m smriti_eval asr-draft <conversation id> <sample name>   # draft a sample from Smriti
python -m smriti_eval qa                          # score search on the question golden set
python -m smriti_eval answers                     # score the Q&A agent's cited answers (real LLM)
python -m smriti_eval assistant                   # score the Smriti Assistant (real LLM, 11.11)
python -m smriti_eval actions                     # score action point extraction and follow-up
python -m smriti_eval golden-pack                 # draft packs for meetings in golden/selected.txt
python -m smriti_eval all                         # every suite (make eval)

Golden clips (plan 4.2.2; samples start "to_correct" and are scored once verified):
python -m smriti_eval golden-import-calls <stt_bench dir> <compare_share.html>
python -m smriti_eval golden-fetch <conversation id>... [--longest-in-room]  # asks for login
python -m smriti_eval golden-clips <conversation id>=<count>...   # from golden-fetch's copies
python -m smriti_eval golden-draft [--sample ...]  # on-prem recognizer drafts (ASR_PROVIDER)
python -m smriti_eval correct [--port 8765]       # correction page: you type the reference
python -m smriti_eval compare [--port 8766]       # every draft side by side (coverage only)

Open-source candidates (plan 4.13; on-prem only, extra packages in
scripts/stt_candidates/requirements.txt):
python -m smriti_eval candidate-drafts --asr-provider tara [--variant turns|pieces]
python -m smriti_eval diarizer-compare [--sample ...]   # Tiron vs sherpa-onnx (agreement)
python -m smriti_eval draft-coverage [--json]           # coverage, not accuracy

Sarvam as the reference (plan 10.27; make eval-sarvam):
python -m smriti_eval sarvam-reference [--sample ...]   # agreement with Sarvam, not accuracy;
    # also lists where Indic-Transcribe and Sarvam disagree most, for the correction page

--llm-provider ollama|vllm|claude_cli (answers, actions, golden-pack, all) runs the LLM
suites with that provider instead of LLM_PROVIDER, to compare them; results record it.
--asr-provider faster_whisper --asr-provider sarvam (asr, all) scores each recognizer on
the same samples and prints the totals side by side (WER, CER, missed speech, RTF);
the candidates tara, indic_transcribe_core and indic_transcribe_flex work the same way
(asr, asr-turns, all), and --diarizer tiron replaces sherpa-onnx.
claude_cli and sarvam are cloud services: development only, CLOUD_ALLOWED_RECORDINGS only
(sarvam scores only samples drafted from an allowed meeting).
"""

import argparse
import json
import logging
import os
import platform
import sys
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from smriti_backend.db import get_sessionmaker
from smriti_backend.settings import get_settings, set_env_before_settings
from smriti_backend.storage import get_storage
from smriti_eval import actions_eval, answer_eval, asr_eval, golden_pack, qa_eval
from smriti_eval.drafts import DraftError, write_draft
from smriti_eval.golden import GoldenError, load_all, scorable
from smriti_eval.golden_import import GoldenImportError

if TYPE_CHECKING:
    from smriti_worker.asr import Transcriber
    from smriti_worker.diarization import Diarizer

LLM_PROVIDERS = ("ollama", "vllm", "claude_cli")


def use_llm_provider(provider: str | None) -> None:
    """Run the LLM suites with `provider`: every component (gateway, agent tools,
    cloud scope) reads the same settings, so the override goes in the environment,
    before anything reads settings (refused after: plan 3.11)."""
    if not provider:
        return
    set_env_before_settings("LLM_PROVIDER", provider)
    print(f"LLM provider: {provider}")


ASR_PROVIDERS = ("faster_whisper", "sarvam")
DIARIZERS = ("sherpa_onnx", "tiron")


def all_asr_providers() -> tuple[str, ...]:
    from smriti_worker.candidates import CANDIDATE_ASR_PROVIDERS

    return ASR_PROVIDERS + CANDIDATE_ASR_PROVIDERS


def transcriber_for(provider: str, settings: object) -> "Transcriber":
    """The pipeline's recognizers by ASR_PROVIDER name, or an evaluation candidate."""
    from smriti_worker.asr import build_transcriber
    from smriti_worker.candidates import CANDIDATE_ASR_PROVIDERS, build_candidate_transcriber

    if provider in CANDIDATE_ASR_PROVIDERS:
        return build_candidate_transcriber(provider, settings)  # type: ignore[arg-type]
    return build_transcriber(settings.model_copy(update={"asr_provider": provider}))  # type: ignore[attr-defined]


def diarizer_for(name: str | None) -> "Diarizer":
    from smriti_worker.candidates import build_candidate_diarizer
    from smriti_worker.diarization import get_diarizer

    if not name or name == "sherpa_onnx":
        return get_diarizer()
    return build_candidate_diarizer(name, get_settings())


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
    diarizer_name: str | None = None,
) -> int:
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
        transcriber = transcriber_for(provider, base)
        scored = samples
        if getattr(transcriber, "is_cloud", False):
            scored, note = cloud_samples(samples, settings)
            if note:
                print(f"{provider}: skipping samples {note}")
            if not scored:
                print(f"{provider}: no sample may be sent to it; skipped")
                continue
        result, path = asr_eval.run(
            scored, transcriber, diarizer_for(diarizer_name), settings, normalizer=normalizer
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


def _asr_turns(
    sample_ids: list[str],
    include_drafts: bool,
    turn_source: str,
    provider: str | None = None,
    diarizer_name: str | None = None,
) -> int:
    from smriti_eval import turns_eval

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
    transcriber = transcriber_for(provider or settings.asr_provider, settings)
    if getattr(transcriber, "is_cloud", False):
        samples, note = cloud_samples(samples, settings)
        if note:
            print(f"skipping samples {note}")
    result, path = turns_eval.run(
        samples, transcriber, diarizer_for(diarizer_name), settings, turn_source=turn_source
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


def _assistant() -> int:
    from dataclasses import replace

    from smriti_backend.agent.harness import AgentLimits
    from smriti_backend.assistant.actor import AssistantAgent
    from smriti_backend.db import get_sessionmaker
    from smriti_backend.llm import get_gateway
    from smriti_eval import assistant_eval

    sessions, gateway = get_sessionmaker(), get_gateway()
    result, path = assistant_eval.run(
        assistant_eval.load(),
        sessions,
        # The per-person hourly rates are for people; the eval accounts ask 100+ at once.
        AssistantAgent(
            sessions,
            gateway,
            limits=replace(AgentLimits.from_settings(), runs_per_user_per_hour=10_000),
            actions_per_hour=10_000,
        ),
        model=gateway.model_name,
        provider=gateway.provider,
        actions=assistant_eval.load(assistant_eval.ACTIONS),
    )
    print(json.dumps(result["totals"], indent=2))
    print(f"saved {path}")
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


def _candidate_drafts(
    provider: str, variants: list[str] | None, sample_ids: list[str], timing_only: bool = False
) -> int:
    from smriti_eval import candidates
    from smriti_worker.candidates.base import peak_memory_mb

    settings = get_settings()
    transcriber = transcriber_for(provider, settings)
    diarizer = diarizer_for(None)
    calls = []
    dirs = candidates.call_dirs(sample_ids)
    t0 = time.monotonic()
    load = getattr(transcriber, "load", None)
    if load:
        load()
    load_s = time.monotonic() - t0
    load_mb = peak_memory_mb()
    for path in dirs:
        stats = candidates.draft_call(
            path,
            transcriber,
            diarizer,
            settings,
            variants or candidates.VARIANTS,
            write=not timing_only,
        )
        if stats is None:
            print(f"{path.name}: drafts already there; skipped", flush=True)
            continue
        calls.append(stats)
        print(f"{path.name}: {json.dumps(stats.to_json())}", flush=True)
    summary = {
        "provider": provider,
        "model": transcriber.model_name,
        "diarizer": diarizer.model_name,
        "host": {"node": platform.node(), "cpu_count": os.cpu_count()},
        "settings": {
            "device": settings.candidate_device,
            "dtype": settings.candidate_dtype,
            "threads": settings.candidate_threads,
            "quantization": settings.candidate_quantization,
            "language": settings.candidate_language,
            "max_window_s": settings.candidate_max_window_seconds,
        },
        "timing_only": timing_only,
        "load_s": round(load_s, 1),
        "memory_after_load_mb": round(load_mb),
        "peak_memory_mb": round(peak_memory_mb()),
        "totals": candidates.summarize_runs(calls),
        "calls": [c.to_json() for c in calls],
    }
    suffix = candidates.precision_suffix(provider, settings)
    kind = "timing" if timing_only else "drafts"
    name = "-".join(p for p in (kind, provider, suffix, f"t{settings.candidate_threads}") if p)
    path = candidates.write_results(name, summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "calls"}, indent=1))
    print(f"results: {path}")
    return 0


# Longest first: "_onnx_int8" also ends in "_int8".
SHRUNK_SUFFIXES = ("_onnx_int8", "_ff_int8", "_bf16", "_fp16", "_int8")


def shrunk_base(name: str) -> str | None:
    """The float32 draft a shrunk draft is compared with, or None."""
    for suffix in SHRUNK_SUFFIXES:
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return None


def _sarvam_reference(sample_ids: list[str]) -> int:
    from smriti_eval import sarvam_reference

    path = sarvam_reference.run(sample_ids)
    result = json.loads(path.read_text(encoding="utf-8"))
    sarvam_reference.print_table(result)
    d = result["disagreement_passages"]
    print(
        f"{d['listed']} passages where {d['system']} and Sarvam disagree most are on the"
        f" correction page (make golden-correct); marked so far: {d['verdicts']}"
    )
    _store(path)
    return 0


def _candidate_agreement(sample_ids: list[str]) -> int:
    """Every shrunk draft (…_bf16, …_int8, …_onnx_int8) against its float32 draft."""
    from smriti_eval import candidates

    dirs = candidates.call_dirs(sample_ids)
    names = {p.stem for d in dirs for p in (d / "drafts").glob("*.json")}
    pairs = sorted((base, n) for n in names if (base := shrunk_base(n)) and base in names)
    results = [candidates.agreement(dirs, base, other) for base, other in pairs]
    for r in results:
        print(
            f"{r['other']} vs {r['base']}: {r['calls']} calls, {r['identical_calls']} identical, "
            f"WER basic {r['wer_basic']}, romanized {r['wer_romanized']}, "
            f"repeats {r['repeats_base']} -> {r['repeats_other']}, "
            f"words {r['words_base']} -> {r['words_other']}"
        )
    print(f"results: {candidates.write_results('agreement', {'pairs': results})}")
    return 0


def _candidate_memory(provider: str, sample_ids: list[str]) -> int:
    """The sequential pipeline's peak memory: diarize all, unload, then transcribe."""
    from smriti_eval import candidates

    settings = get_settings()
    result = candidates.sequential_memory(
        candidates.call_dirs(sample_ids),
        lambda: diarizer_for(None),
        lambda: transcriber_for(provider, settings),
        settings,
    )
    result |= {
        "provider": provider,
        "host": {"node": platform.node(), "cpu_count": os.cpu_count()},
        "threads": settings.candidate_threads,
        "dtype": settings.candidate_dtype,
        "quantization": settings.candidate_quantization,
    }
    print(json.dumps(result, indent=1))
    suffix = candidates.precision_suffix(provider, settings)
    name = "-".join(p for p in ("memory", provider, suffix, f"t{settings.candidate_threads}") if p)
    print(f"results: {candidates.write_results(name, result)}")
    return 0


def _diarizer_compare(sample_ids: list[str]) -> int:
    from smriti_eval import candidates
    from smriti_worker.candidates.base import peak_memory_mb

    ours, tiron = diarizer_for(None), diarizer_for("tiron")
    rows = []
    for path in candidates.call_dirs(sample_ids):
        row = candidates.compare_call(path, ours, tiron)
        rows.append(row)
        brief = [{k: v for k, v in t.items() if k != "turns"} for t in row["tracks"]]
        print(f"{path.name}: {json.dumps(brief)}", flush=True)
    result = {
        "note": "agreement between diarizers, not accuracy (no verified reference turns yet)",
        "diarizers": {"sherpa_onnx": ours.model_name, "tiron": tiron.model_name},
        "host": {"node": platform.node(), "cpu_count": os.cpu_count()},
        "peak_memory_mb": round(peak_memory_mb()),
        "calls": rows,
    }
    print(f"results: {candidates.write_results('diarizer-compare', result)}")
    return 0


def _draft_coverage(sample_ids: list[str], as_json: bool) -> int:
    from smriti_eval import draft_coverage

    result = draft_coverage.coverage(draft_coverage.sahayak_dirs(sample_ids))
    print(json.dumps(result, indent=1) if as_json else draft_coverage.format_tables(result))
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
        choices=all_asr_providers(),
        help="score with this recognizer (repeat to compare; default ASR_PROVIDER)",
    )
    asr.add_argument("--diarizer", choices=DIARIZERS, help="default: sherpa-onnx")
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
    turns.add_argument("--asr-provider", choices=all_asr_providers())
    turns.add_argument("--diarizer", choices=DIARIZERS, help="default: sherpa-onnx")
    qa = commands.add_parser("qa", help="score search on the question golden set (recall@k, MRR)")
    qa.add_argument("--include-drafts", action="store_true", help="also score unchecked drafts")
    answers = commands.add_parser("answers", help="score the Q&A agent's cited answers")
    answers.add_argument("--include-drafts", action="store_true", help="also score drafts")
    acts = commands.add_parser("actions", help="score action point extraction and follow-up")
    assist = commands.add_parser("assistant", help="score the Smriti Assistant (real LLM)")
    acts.add_argument("--include-drafts", action="store_true", help="also score drafts")
    pack = commands.add_parser(
        "golden-pack", help="draft golden packs for meetings in selected.txt"
    )
    enhance = commands.add_parser(
        "enhance-eval", help="speech enhancement trial on the golden calls (10.21, host)"
    )
    enhance.add_argument("--limit", type=int, default=None)
    every = commands.add_parser("all", help="every suite (make eval)")
    every.add_argument("--include-drafts", action="store_true")
    every.add_argument("--asr-provider", action="append", choices=all_asr_providers())
    every.add_argument("--diarizer", choices=DIARIZERS, help="default: sherpa-onnx")
    for sub in (answers, acts, assist, pack, every):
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
    bfetch = commands.add_parser("bakeoff-fetch", help="0.2.4: copy one meeting you own (login)")
    bfetch.add_argument("conversation_id", nargs="?", help="default: your newest suitable one")
    bfetch.add_argument("--user", default="akanksha", help="your Smriti username")
    bfetch.add_argument("--api", default="https://indev.eko.in/smriti/api")
    bfetch.add_argument(
        "--session", action="store_true", help="sign in with your browser session, not a password"
    )
    brun = commands.add_parser("bakeoff-run", help="0.2.4: production stages with an open model")
    brun.add_argument("conversation_id")
    brun.add_argument("--model", required=True, choices=["gpt-oss-20b", "sarvam-30b"])
    brun.add_argument("--import-only", action="store_true", help="only build the scratch copy")
    brun.add_argument("--fresh", action="store_true", help="start over instead of resuming")
    report = commands.add_parser("bakeoff-report", help="bake-off numbers and blind review page")
    report.add_argument("conversation_id")
    clips = commands.add_parser("golden-clips", help="cut 2-5 minute clips from fetched meetings")
    clips.add_argument("spec", nargs="+", help="<conversation id>=<number of clips>")
    gdraft = commands.add_parser("golden-draft", help="add on-prem recognizer drafts to samples")
    gdraft.add_argument("--sample", action="append", default=[])
    cand = commands.add_parser(
        "candidate-drafts", help="open-source candidates' drafts of the golden calls (on-prem)"
    )
    cand.add_argument("--asr-provider", required=True, choices=all_asr_providers())
    cand.add_argument("--variant", action="append", choices=("pieces", "turns"))
    cand.add_argument("--sample", action="append", default=[])
    cand.add_argument(
        "--timing-only", action="store_true", help="time every variant, write no drafts"
    )
    agree = commands.add_parser(
        "candidate-agreement", help="shrunk drafts vs float32 (WER, quality-loss proxy)"
    )
    agree.add_argument("--sample", action="append", default=[])
    mem = commands.add_parser(
        "candidate-memory", help="sequential pipeline peak memory (diarize, unload, transcribe)"
    )
    mem.add_argument("--asr-provider", required=True)
    mem.add_argument("--sample", action="append", default=[])
    dcmp = commands.add_parser("diarizer-compare", help="Tiron vs sherpa-onnx on the golden calls")
    dcmp.add_argument("--sample", action="append", default=[])
    dcov = commands.add_parser("draft-coverage", help="words, lines, speech s per draft")
    dcov.add_argument("--sample", action="append", default=[])
    dcov.add_argument("--json", action="store_true", help="print JSON instead of tables")
    sref = commands.add_parser(
        "sarvam-reference",
        help="every system scored against Sarvam's drafts (agreement, not accuracy)",
    )
    sref.add_argument("--sample", action="append", default=[])
    correct = commands.add_parser("correct", help="correction page (127.0.0.1)")
    correct.add_argument("--port", type=int, default=8765)
    compare = commands.add_parser("compare", help="golden calls, every draft side by side")
    compare.add_argument("--port", type=int, default=8766)
    compare.add_argument("--root", type=Path, default=None, help="golden asr folder")
    draft = commands.add_parser("asr-draft", help="draft a golden sample from a stored recording")
    draft.add_argument("conversation_id", type=uuid.UUID)
    draft.add_argument("sample_name")
    args = parser.parse_args()
    use_llm_provider(getattr(args, "llm_provider", None))  # before settings are read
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
        if args.command == "asr":
            return _asr(
                args.sample, args.include_drafts, args.asr_provider, args.normalize, args.diarizer
            )
        if args.command == "asr-turns":
            return _asr_turns(
                args.sample, args.include_drafts, args.turns, args.asr_provider, args.diarizer
            )
        if args.command == "qa":
            return _qa(args.include_drafts)
        if args.command == "answers":
            return _answers(args.include_drafts)
        if args.command == "actions":
            return _actions(args.include_drafts)
        if args.command == "assistant":
            return _assistant()
        if args.command == "enhance-eval":
            from smriti_eval.enhance_eval import run as run_enhance

            run_enhance(args.limit)
            return 0
        if args.command == "golden-pack":
            return _golden_pack()
        if args.command == "golden-import-calls":
            return _golden_import_calls(args.bench_dir, args.html)
        if args.command == "bakeoff-fetch":
            from smriti_eval.bakeoff import main_fetch

            return main_fetch(args.conversation_id, args.user, args.api, args.session)
        if args.command == "bakeoff-run":
            from smriti_eval import bakeoff_run

            if args.import_only:
                folder = bakeoff_run.BAKEOFF_DIR / args.conversation_id
                settings = bakeoff_run.bakeoff_settings(
                    args.conversation_id, args.model, folder / "scratch-test"
                )
                scratch = bakeoff_run.prepare(settings)  # the scratch database only
                print("imported", bakeoff_run.import_meeting(folder, scratch))
                return 0
            return bakeoff_run.main_run(args.conversation_id, args.model, args.fresh)
        if args.command == "bakeoff-report":
            from smriti_eval.bakeoff_report import main as report_main

            return report_main(args.conversation_id)
        if args.command == "golden-fetch":
            from smriti_eval.golden_meetings import fetch as fetch_meetings

            fetch_meetings(args.api, args.conversation_id, args.longest_in_room)
            return 0
        if args.command == "golden-clips":
            return _golden_clips(args.spec)
        if args.command == "golden-draft":
            return _golden_draft(args.sample)
        if args.command == "candidate-drafts":
            return _candidate_drafts(args.asr_provider, args.variant, args.sample, args.timing_only)
        if args.command == "candidate-agreement":
            return _candidate_agreement(args.sample)
        if args.command == "sarvam-reference":
            return _sarvam_reference(args.sample)
        if args.command == "candidate-memory":
            return _candidate_memory(args.asr_provider, args.sample)
        if args.command == "diarizer-compare":
            return _diarizer_compare(args.sample)
        if args.command == "draft-coverage":
            return _draft_coverage(args.sample, args.json)
        if args.command == "correct":
            from smriti_eval.correct import serve

            serve(port=args.port)
            return 0
        if args.command == "compare":
            from smriti_eval.compare import serve as serve_compare
            from smriti_eval.golden import GOLDEN_DIR

            serve_compare(args.root or GOLDEN_DIR, port=args.port)
            return 0
        if args.command == "all":
            return (
                _asr([], args.include_drafts, args.asr_provider, diarizer_name=args.diarizer)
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
