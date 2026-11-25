"""The golden-set coverage line shown in every eval report (synthetic samples)."""

import json
from pathlib import Path

from smriti_eval.coverage import banner, coverage

PHONE_ONLY = (
    "Golden set covers phone calls only (20 Sahayak calls). No meeting audio yet — "
    "results don't yet apply to online or in-room meetings."
)


def _sample(root: Path, name: str, meeting_type: str, status: str, source: str) -> None:
    (root / name).mkdir(parents=True)
    meta = {"reference_status": status, "meeting_type": meeting_type, "source": source}
    (root / name / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def test_phone_calls_only_gives_the_exact_line(tmp_path: Path) -> None:
    for n in range(20):
        _sample(tmp_path, f"call-{n}", "phone", "to_correct", "sahayak_call")
    # Drafts are the pipeline's own output: they are not coverage.
    _sample(tmp_path, "old-meeting", "online", "draft", "smriti_meeting")
    result = coverage(tmp_path)
    assert result["note"] == PHONE_ONLY
    assert result["by_meeting_type"] == {"phone": 20}
    assert banner(tmp_path) == f"NOTE: {PHONE_ONLY}"


def test_line_goes_once_a_meeting_clip_is_in_the_set(tmp_path: Path) -> None:
    _sample(tmp_path, "call-1", "phone", "verified", "sahayak_call")
    _sample(tmp_path, "clip-1", "in_room", "to_correct", "smriti_meeting")
    assert coverage(tmp_path)["note"] is None
    assert banner(tmp_path) is None


def test_other_calls_are_not_called_sahayak(tmp_path: Path) -> None:
    _sample(tmp_path, "call-1", "phone", "to_correct", "sahayak_call")
    _sample(tmp_path, "call-2", "phone", "to_correct", "other_calls")
    assert "(2 calls)" in str(coverage(tmp_path)["note"])


def test_empty_set_says_so(tmp_path: Path) -> None:
    assert "no samples yet" in str(coverage(tmp_path / "missing")["note"])
