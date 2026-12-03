"""The Indic worker's transliteration jobs (plan 10.29).

IndicXlit needs Python 3.9 and fairseq, so it runs as a child process in its own
environment (`XLIT_PYTHON`, set up by `scripts/indic_worker_host.py xlit`). The job
gets the meeting's distinct Devanagari words (no lines), asks the child for the top
candidates in batches (heartbeats between them) and sends them back; the app makes the
Roman view from them.
"""

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

from smriti_backend.settings import Settings

logger = logging.getLogger(__name__)
CHILD = Path(__file__).with_name("xlit_child.py")
BATCH = 200
TOPK = 4


class XlitChild:
    def __init__(self, python: str) -> None:
        self.proc = subprocess.Popen(  # noqa: S603 - our own script, our own interpreter
            [python, str(CHILD)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        hello = json.loads(self._read())
        self.model = str(hello.get("model", "indicxlit"))

    def _read(self) -> str:
        assert self.proc.stdout is not None
        while True:  # the library prints its own lines: only ours are JSON objects
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"IndicXlit stopped (exit {self.proc.poll()})")
            if line.startswith("{"):
                return line

    def candidates(self, words: list[str]) -> dict[str, list[str]]:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"words": words, "topk": TOPK}, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        return dict(json.loads(self._read())["candidates"])

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()


def run_transliteration(job: Any, client: Any, settings: Settings, child: XlitChild) -> str:  # noqa: ANN401
    words = client.words(job)
    found: dict[str, list[str]] = {}
    for start in range(0, len(words), BATCH):
        if not client.heartbeat(job):
            return "stopped"
        found.update(child.candidates(words[start : start + BATCH]))
    client.transliteration(job, child.model, found)
    return f"{len(found)} word(s)"
