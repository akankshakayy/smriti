"""The process that holds the speaker separation library (10.78, `IsolatedDiarizer`):
the library may end its own process, so it gets one that may end. Audio and answers go
through stdin and stdout only; nothing is stored or logged."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace


def main() -> None:
    import numpy as np

    from smriti_worker.diarization import DiarizationModelMissingError, SherpaOnnxDiarizer

    answers = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # whatever the library prints must not mix with the answers
    asked = sys.stdin.buffer
    settings = json.loads(asked.readline())
    for name in ("diarization_segmentation_model", "diarization_embedding_model"):
        settings[name] = Path(settings[name])
    diarizer = SherpaOnnxDiarizer(SimpleNamespace(**settings))  # type: ignore[arg-type]
    while line := asked.readline():
        head = json.loads(line)
        samples = np.frombuffer(asked.read(4 * head["samples"]), dtype=np.float32)
        try:
            got = diarizer.turns(samples, head["num_speakers"])
            reply = {"turns": [[t.start_ms, t.end_ms, t.speaker] for t in got]}
        except Exception as exc:  # noqa: BLE001 - told to the caller
            reply = {
                "error": f"{type(exc).__name__}: {exc}",
                "missing": isinstance(exc, DiarizationModelMissingError),
            }
        answers.write(json.dumps(reply).encode() + b"\n")
        answers.flush()


if __name__ == "__main__":
    main()
