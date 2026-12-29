"""Live transcription's model-free parts (plan 10.23): windows end at pauses, live
pieces are clustered into speakers (the hint is a target, not a cap), and the result
has the whole-track job's shape. Synthetic vectors only."""

from pathlib import Path

import numpy as np

from smriti_worker.diarization import SpeakerTurn
from smriti_worker.live import LiveTrack, Piece, assemble, cluster_pieces, safe_end

RNG = np.random.default_rng(7)
A, B, C = (RNG.normal(size=16) for _ in range(3))


def voice(base: np.ndarray) -> list[float]:
    return [float(x) for x in base + RNG.normal(scale=0.05, size=16)]


def piece(start: int, base: np.ndarray | None, seconds: float = 3.0) -> Piece:
    emb = voice(base) if base is not None else None
    seg = {"start_ms": start, "end_ms": start + int(seconds * 1000), "text": f"w{start}"}
    return Piece(start, start + int(seconds * 1000), [seg], emb, seconds)


def test_a_window_ends_at_a_pause_before_the_margin() -> None:
    turns = [SpeakerTurn(0, 4000, 0), SpeakerTurn(3500, 9000, 1), SpeakerTurn(9500, 14000, 0),
             SpeakerTurn(15000, 19500, 1)]  # fmt: skip
    # Audio to 20 s, 3 s margin: the turn ending at 19.5 s may still go on.
    assert safe_end(turns, 20_000, 3_000) == 14_000
    # Overlapping turns are not a pause: 4 s is inside speech.
    assert safe_end(turns[:2], 6_000, 1_000) is None
    assert safe_end([], 20_000, 3_000) is None


def test_pieces_cluster_by_voice_numbered_by_first_appearance() -> None:
    pieces = [piece(0, B), piece(4000, A), piece(8000, B), piece(12000, A), piece(16000, C)]
    assert cluster_pieces(pieces, threshold=0.7, target=None) == [0, 1, 0, 1, 2]


def test_the_hint_is_a_target_not_a_cap() -> None:
    two = [piece(0, A), piece(4000, B), piece(8000, A)]
    # Three expected but only two voices with enough pieces: not split further than
    # there are pieces, and a 2-voice meeting with hint 1 keeps both voices.
    assert cluster_pieces(two, threshold=0.7, target=1) == [0, 1, 0]
    # A threshold that merges everything is re-clustered into the target.
    assert cluster_pieces(two, threshold=1.1, target=None) == [0, 1, 2]
    assert len(set(cluster_pieces(two, threshold=-1.0, target=2))) == 2


def test_scraps_join_the_closest_voice_but_never_below_the_target() -> None:
    near_a = A + 0.9 * C  # someone's odd-sounding second: too unlike A to merge at 0.95
    pieces = [piece(i * 40_000, v, 30.0) for i, v in enumerate((A, B, A, B))]
    pieces.append(piece(160_000, near_a, 2.0))
    assert cluster_pieces(pieces, threshold=0.95, target=None) == [0, 1, 0, 1, 0]
    # Three people expected: the short one may be the third, so it is kept.
    assert cluster_pieces(pieces, threshold=0.95, target=3) == [0, 1, 0, 1, 2]


def test_the_separation_model_tells_people_apart_and_the_voiceprint_stays() -> None:
    """10.70: the voiceprint model hears one voice, the separation model two; the
    speakers sent for naming still carry the voiceprint model's embeddings."""
    pieces = [piece(0, A), piece(4000, A), piece(8000, A)]
    for p, v in zip(pieces, (B, C, B), strict=True):
        p.separation = voice(v)
    assert cluster_pieces(pieces, threshold=0.7, target=None) == [0, 1, 0]
    out = assemble(LiveTrack("mic", 12_000, pieces), duration_ms=12_000, threshold=0.7,
                   target=None, diarize=True, language="hi", track_id="t")  # fmt: skip
    for s in out["speakers"]:
        e = np.asarray(s["embedding"])
        assert e @ A / np.linalg.norm(e) / np.linalg.norm(A) > 0.95


def test_short_or_silent_pieces_take_the_nearest_speaker() -> None:
    pieces = [piece(0, A), piece(4000, None), piece(5000, B, seconds=0.5), piece(9000, B)]
    labels = cluster_pieces(pieces, threshold=0.7, target=None)
    assert labels[0] == labels[1] and labels[2] == labels[3] and labels[0] != labels[3]


def test_assemble_gives_the_whole_track_shape() -> None:
    pieces = [piece(0, A), piece(3500, A), piece(8000, B)]
    track = LiveTrack("mic", processed_ms=20_000, pieces=pieces, recognition_ms=900)
    out = assemble(track, duration_ms=20_000, threshold=0.7, target=None, diarize=True,
                   language="hi", track_id="t1")  # fmt: skip
    assert [s["speaker"] for s in out["segments"]] == [0, 0, 1]
    assert out["turns"] == [{"start_ms": 0, "end_ms": 6500, "speaker": 0},
                            {"start_ms": 8000, "end_ms": 11000, "speaker": 1}]  # fmt: skip
    assert [(s["speaker"], s["seconds"]) for s in out["speakers"]] == [(0, 6.0), (1, 3.0)]
    assert len(out["speakers"][0]["embedding"]) == 16
    me = assemble(track, duration_ms=20_000, threshold=0.7, target=None, diarize=False,
                  language="hi", track_id="t1")  # fmt: skip
    assert me["speakers"] == [] and {s["speaker"] for s in me["segments"]} == {0}


def test_the_speaker_count_known_at_the_end_is_used(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """10.70: the claim (first chunk) had no count; two people were added during the
    meeting. Voices the threshold merges are clustered again into that count."""
    import io
    import wave
    from types import SimpleNamespace

    from smriti_worker import indic_live

    def window(engines, track, pcm, data, **_) -> bool:  # noqa: ANN001, ANN003
        track.pieces = [piece(0, A), piece(4000, B), piece(8000, A), piece(12000, B)]
        return True

    monkeypatch.setattr(indic_live, "process_window", window)
    quiet = io.BytesIO()
    with wave.open(quiet, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000 * 16)

    def run(state_hint: dict) -> dict:
        client = SimpleNamespace(
            live_state=lambda job: {
                "sources": {},
                "complete": True,
                "tracks": [{"track_id": "t1", "source": "mic"}],
                **state_hint,
            },
            download=lambda job, track_id, path: path.write_bytes(quiet.getvalue()),
        )
        engines = SimpleNamespace(
            settings=SimpleNamespace(
                live_cluster_threshold=-1.0, candidate_language="hi", worker_parallel=1
            ),
            asr=SimpleNamespace(model_name="asr"),
            diarizer=SimpleNamespace(model_name="d"),
            voices=SimpleNamespace(model_name="v"),
        )
        job = SimpleNamespace(data={"meeting_type": "in_room", "num_speakers_hint": None})
        beat = SimpleNamespace(check=lambda: None)
        return indic_live.run_live(job, client, engines, beat, tmp_path)["metrics"]

    assert run({"num_speakers_hint": None})["speakers_found"] == 1
    late = run({"num_speakers_hint": 2})
    assert (late["speakers_target"], late["speakers_found"]) == (2, 2)
