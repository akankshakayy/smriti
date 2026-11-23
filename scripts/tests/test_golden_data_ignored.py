"""Golden data holds meeting content: git must ignore all of it except the
READMEs and format schemas (regression test for .gitignore)."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def ignored(path: str) -> bool:
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False)
    return result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "eval/golden/asr/any-sample/audio/mic.wav",
        "eval/golden/asr/any-sample/audio/system.webm",
        "eval/golden/asr/any-sample/reference_transcript.txt",
        "eval/golden/asr/any-sample/reference_turns.tsv",
        "eval/golden/asr/any-sample/meta.json",
        "eval/golden/qa/any-question.json",
        "eval/golden/anything/else.txt",
        "eval/golden/actions/meetings/any-meeting.json",
        "eval/golden/actions/followups/any-case.json",
        "eval/golden/selected.txt",
        "eval/golden/pack/any-id/summary.json",
        "eval/results/actions/20261123T000000Z-abc.json",
        "eval/results/asr/20261104T000000Z-abc.json",
    ],
)
def test_meeting_content_is_ignored(path: str) -> None:
    assert ignored(path)


@pytest.mark.parametrize(
    "path",
    [
        "eval/golden/README.md",
        "eval/golden/asr/meta.schema.json",
        "eval/golden/qa/question.schema.json",
        "eval/golden/actions/README.md",
        "eval/golden/actions/meeting.schema.json",
        "eval/golden/actions/followup.schema.json",
    ],
)
def test_formats_stay_tracked(path: str) -> None:
    assert not ignored(path)
