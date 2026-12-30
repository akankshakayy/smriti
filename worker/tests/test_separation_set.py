"""10.76: the fixed test set, end to end on synthetic tones: every method scored on the
labelled stretch, numbers only, and the rule for replacing the current one."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.metrics.models import EvalRun
from smriti_backend.settings import Settings
from smriti_backend.storage import LocalFileStorage
from smriti_worker import separation_set, voiceprint, windowed
from smriti_worker import voice_windows as vw
from smriti_worker.live import LiveTrack, Piece

from .test_key_eval_flow import BLOCK, ToneEmbedder, build, setup  # noqa: F401

pytestmark = pytest.mark.integration


class Model(ToneEmbedder):
    def __init__(self, settings: Settings) -> None:
        self.model_name = f"sherpa-onnx:{settings.diarization_embedding_model.stem}"


def test_every_method_is_scored_on_the_labelled_blocks(
    sessions: sessionmaker[Session],
    setup: Settings,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = LocalFileStorage(tmp_path / "s")
    cid, _ = build(sessions, storage, setup, [200, 400, 200, 400], ["A", "g1", "A", "g1"])
    model = Model(setup)

    def one_voice(eng: object, pcm: object, source: str, *_: object) -> LiveTrack:
        # The current method hears one person, whoever talks.
        n = len(pcm) // 16 // BLOCK  # type: ignore[arg-type]
        return LiveTrack(
            source,
            pieces=[Piece(i * BLOCK, (i + 1) * BLOCK, [], [1.0, 0.0], 10.0) for i in range(n)],
        )

    monkeypatch.setattr(windowed, "stretches", one_voice)
    monkeypatch.setattr(voiceprint, "speech_spans", lambda pcm: [(0, len(pcm))])
    monkeypatch.setattr(
        separation_set,
        "VOICE_METHODS",
        (("voiceprints", False, vw.Options(window_ms=1500, threshold=0.9)),),
    )
    from types import SimpleNamespace

    eng = SimpleNamespace(settings=setup, voices=model)
    caplog.set_level("INFO")
    result = separation_set.run(sessions, storage, setup, eng=eng, extractor=model)
    assert result is not None
    current, new = result["methods"]["current"], result["methods"]["voiceprints"]
    assert current["speakers"] == 1 and current["wrong"] == pytest.approx(0.5, abs=0.01)
    assert new["speakers"] == 2 and new["wrong"] < 0.1
    assert new["wrong_names"] < 0.02 and new["right_names"] > 0.9
    assert new["held_out"]["seconds"] == pytest.approx(20, abs=0.5)
    assert separation_set.beats(new, current) and not separation_set.beats(current, new)
    assert not separation_set.beats({**new, "wrong_names": 0.03}, current)

    lines = [r.getMessage() for r in caplog.records if "SEPARATION TEST SET {" in r.getMessage()]
    by = {x["method"]: x for x in (json.loads(line.split("SET ", 1)[1]) for line in lines)}
    assert by["voiceprints"]["beats_current"] and by["voiceprints"]["meets_targets"]
    assert not by["current"]["meets_targets"]
    with sessions() as db:
        row = db.scalars(select(EvalRun).where(EvalRun.suite == separation_set.SUITE)).one()
        assert row.sample_count == 1 and row.totals["voiceprints.wrong"] < 0.1
        assert {s["meeting"] for s in row.samples} == {str(cid)}
        # Readable again after the log of the run is gone.
        from smriti_backend.ops.voice_check import last_test_set

        last = {x["method"]: x for x in last_test_set(db)}
        assert last["voiceprints"]["wrong"] < 0.1 < last["current"]["wrong"]
        assert [b["held_out"] for b in last["voiceprints"]["blocks"]] == [False, True] * 2


def test_nothing_labelled_is_not_an_error(
    sessions: sessionmaker[Session],
    setup: Settings,  # noqa: F811
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    model = Model(setup)
    eng = SimpleNamespace(settings=setup, voices=model)
    storage = LocalFileStorage(tmp_path / "s")
    assert separation_set.run(sessions, storage, setup, eng=eng, extractor=model, only=[]) is None
