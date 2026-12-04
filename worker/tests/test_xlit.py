"""The IndicXlit child protocol (plan 10.29), with a stand-in child: no model, no
Python 3.9. Synthetic words only."""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from smriti_worker import xlit

FAKE = """
import json, sys
print("Initializing Multilingual model for transliteration")  # the library's own line
print(json.dumps({"ready": True, "model": "fake-xlit"}), flush=True)
for line in sys.stdin:
    words = json.loads(line)["words"]
    print("library noise", flush=True)
    print(json.dumps({"candidates": {w: [w + "-a", w + "-b"] for w in words}}), flush=True)
"""


@pytest.fixture
def child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> xlit.XlitChild:
    script = tmp_path / "child.py"
    script.write_text(FAKE)
    monkeypatch.setattr(xlit, "CHILD", script)
    c = xlit.XlitChild(sys.executable)
    yield c
    c.close()


def test_the_child_skips_library_lines_and_answers_in_batches(
    child: xlit.XlitChild, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert child.model == "fake-xlit"
    monkeypatch.setattr(xlit, "BATCH", 2)
    sent: dict[str, Any] = {}
    beats: list[int] = []
    client = SimpleNamespace(
        words=lambda job: ["क", "ख", "ग"],
        heartbeat=lambda job: beats.append(1) or True,
        transliteration=lambda job, model, found: sent.update(model=model, found=found),
    )
    assert xlit.run_transliteration(object(), client, None, child) == "3 word(s)"  # type: ignore[arg-type]
    assert len(beats) == 2
    assert sent["model"] == "fake-xlit"
    assert sent["found"]["ख"] == ["ख-a", "ख-b"]


def test_a_stop_from_the_app_ends_the_job(child: xlit.XlitChild) -> None:
    client = SimpleNamespace(words=lambda job: ["क"], heartbeat=lambda job: False)
    assert xlit.run_transliteration(object(), client, None, child) == "stopped"  # type: ignore[arg-type]
