"""Comparing recognizers: a cloud one scores only samples drafted from an approved
meeting, in development; the comparison prints one row of totals per provider."""

import uuid
from pathlib import Path

from smriti_backend.settings import get_settings
from smriti_eval.__main__ import cloud_samples
from smriti_eval.asr_eval import COMPARE, format_comparison
from smriti_eval.golden import Sample

ALLOWED = uuid.uuid4()


def sample(name: str, conversation_id: object) -> Sample:
    cid = str(conversation_id) if conversation_id else None
    return Sample(name, Path(name), name, "hinglish", "verified", [], [], [], cid)


def test_cloud_samples_follow_the_allow_list() -> None:
    samples = [sample("a", ALLOWED), sample("b", uuid.uuid4()), sample("c", None)]
    dev = get_settings().model_copy(
        update={"environment": "development", "cloud_allowed_recordings": frozenset({ALLOWED})}
    )
    kept, note = cloud_samples(samples, dev)
    assert [s.id for s in kept] == ["a"]
    assert note is not None and "b, c" in note
    prod = dev.model_copy(update={"environment": "production"})
    assert cloud_samples(samples, prod) == ([], "cloud providers need ENVIRONMENT=development")


def test_comparison_table() -> None:
    totals = {"wer": 0.21, "cer": 0.1, "wer_basic": 0.3, "missed_speech_s": 4.0}
    totals |= {"der": None, "asr_rtf": 0.4}
    table = format_comparison(
        {
            "faster_whisper": {"samples": [{}, {}], "totals": totals},
            "sarvam": {"samples": [{}], "totals": {**totals, "wer": 0.18, "asr_rtf": 0.05}},
        }
    )
    lines = table.splitlines()
    assert lines[0].split() == ["provider", "samples", *COMPARE]
    assert lines[1].split()[:3] == ["faster_whisper", "2", "0.210"]
    assert lines[2].split()[:3] == ["sarvam", "1", "0.180"]
