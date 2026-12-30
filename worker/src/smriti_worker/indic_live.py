"""The Indic worker's live jobs (plan 10.23); the model-free logic is in `live`.

A live job is claimed when a recording starts (its first chunk). The worker keeps it
for the whole meeting: each track's chunks are fetched as they arrive (only while it
holds the lease, into a temporary folder), and every LIVE_WINDOW_SECONDS of new audio
is transcribed up to the last pause. When the recording is completed, the finished
track is fetched, the rest is transcribed, the speakers are clustered and the result
goes back like a whole-track job's. Nothing is sent before that (partial results are
hidden), and the audio is deleted when the job ends.
"""

import io
import logging
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from smriti_backend.settings import Settings
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.live import LiveTrack, Piece, assemble, safe_end
from smriti_worker.loudness import normalize
from smriti_worker.turn_cuts import Cut, plan_cuts

logger = logging.getLogger(__name__)
MIN_CUT_MS = 300


def wav_bytes(pcm: Any) -> io.BytesIO:  # noqa: ANN401 - int16 samples
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    out.seek(0)
    return out


def transcribe_pieces(
    engines: Any,  # noqa: ANN401 - indic_worker.Engines
    pcm: Any,  # noqa: ANN401
    cuts: list[Cut],
    *,
    offset_ms: int,
    embed: bool,
    check: Any,  # noqa: ANN401 - called between cuts (raises when stopped)
) -> tuple[list[Piece], int, int]:
    """Each cut transcribed (WORKER_PARALLEL at once) and, with `embed`, its voice
    embedding. Times are absolute (`offset_ms` added). Returns the pieces, the
    recognition milliseconds and how many cuts were made louder."""
    s: Settings = engines.settings
    per_ms = SAMPLE_RATE // 1000
    boosted: list[bool] = []

    def one(cut: Cut) -> Piece:
        check()
        audio = pcm[cut.start_ms * per_ms : cut.end_ms * per_ms]
        heard = audio
        if s.indic_worker_loudness_target_dbfs is not None:
            heard = normalize(
                audio, s.indic_worker_loudness_target_dbfs, s.indic_worker_max_gain_db
            )
            boosted.append(heard is not audio)
        segments = [
            {
                "start_ms": seg.start_ms + offset_ms,
                "end_ms": seg.end_ms + offset_ms,
                "text": seg.text,
                "window_token_limit_reached": seg.window_token_limit_reached,
                "replacement_chars_removed": seg.replacement_chars_removed,
                # 10.37: the tokens' mean log-probability (the line's confidence)
                "avg_logprob": seg.avg_logprob,
            }
            for seg in engines.asr._decode_piece(heard, cut.start_ms * per_ms, 0)
        ]
        seconds = (cut.turn_end_ms - cut.turn_start_ms) / 1000
        vector = engines.voices.embed(audio) if embed and seconds >= 1.0 else None
        apart = engines.separation.embed(audio) if vector and engines.separation else None
        return Piece(
            cut.start_ms + offset_ms, cut.end_ms + offset_ms, segments, vector, seconds, apart
        )

    started = time.monotonic()
    with ThreadPoolExecutor(max(1, s.worker_parallel)) as pool:
        pieces = list(pool.map(one, cuts))
    return pieces, round((time.monotonic() - started) * 1000), sum(boosted)


def handled_at(diarizer: Any, start_ms: int, length_ms: int) -> list[dict]:  # noqa: ANN401
    """Where the separation library just stopped (10.78), in the track's time. What
    lies past `length_ms` is separated again with the next window."""
    take = getattr(diarizer, "take_handled", None)
    return [
        {
            "start_ms": start_ms + h["start_ms"],
            "end_ms": start_ms + min(h["end_ms"], length_ms),
            "how": h["how"],
        }
        for h in (take() if take else [])
        if h["start_ms"] < length_ms
    ]


def process_window(
    engines: Any,  # noqa: ANN401
    track: LiveTrack,
    pcm: Any,  # noqa: ANN401 - the whole track so far
    data: dict[str, Any],
    *,
    final: bool,
    embed: bool,
    check: Any,  # noqa: ANN401
) -> bool:
    """Transcribe from `track.processed_ms` up to the last pause (everything when
    `final`). False when there is no pause to stop at yet."""
    s: Settings = engines.settings
    per_ms = SAMPLE_RATE // 1000
    start = track.processed_ms
    window = pcm[start * per_ms :]
    length_ms = len(window) // per_ms
    if length_ms <= 0:
        return False
    turns = engines.diarizer.diarize(wav_bytes(window))
    if final:
        end = length_ms
    else:
        end = safe_end(turns, length_ms, int(s.live_margin_seconds * 1000))
        if end is None:
            if length_ms < 3 * s.live_window_seconds * 1000:
                return False
            end = length_ms - int(s.live_margin_seconds * 1000)  # no pause for minutes
    track.handled += handled_at(engines.diarizer, start, end)
    pad = int(data["pad_ms"])
    max_ms = int(data["max_cut_seconds"] * 1000) - 2 * pad
    kept = [t for t in turns if t.start_ms < end]
    cuts = [
        Cut(c.start_ms, min(c.end_ms, end), c.speaker, c.turn_start_ms, min(c.turn_end_ms, end))
        for c in plan_cuts(
            kept,
            window[: end * per_ms],
            pad_ms=pad,
            gap_ms=int(data["merge_gap_ms"]),
            max_ms=max_ms,
        )  # fmt: skip
    ]
    cuts = [c for c in cuts if c.end_ms - c.start_ms >= MIN_CUT_MS]
    pieces, recognition_ms, _ = transcribe_pieces(
        engines, window, cuts, offset_ms=start, embed=embed, check=check
    )
    track.pieces += pieces
    track.recognition_ms += recognition_ms
    track.processed_ms = start + end
    return True


def run_live(job: Any, client: Any, engines: Any, beat: Any, folder: Path) -> dict:  # noqa: ANN401
    """The whole live job; returns the result body (as `indic_worker.process`)."""
    from smriti_worker.candidates.base import decode_pcm

    s: Settings = engines.settings
    d = job.data
    online = d["meeting_type"] == "online"
    hint = d.get("num_speakers_hint")
    tracks: dict[str, LiveTrack] = {}
    fetched: dict[str, int] = {}
    windows = 0
    while True:
        beat.check()
        state = client.live_state(job)
        for source, info in state["sources"].items():
            track = tracks.setdefault(source, LiveTrack(source))
            path = folder / f"{source}.live"
            if info["chunks"] > fetched.get(source, 0):
                client.live_chunks(job, source, fetched.get(source, 0), info["chunks"], path)
                fetched[source] = info["chunks"]
                with path.open("rb") as f:
                    pcm = decode_pcm(f)
                new_ms = len(pcm) * 1000 // SAMPLE_RATE - track.processed_ms
                if new_ms >= s.live_window_seconds * 1000:
                    embed = not (online and source == "mic")
                    windows += process_window(engines, track, pcm, d, final=False, embed=embed,
                                              check=beat.check)  # fmt: skip
        if state["complete"]:
            break
        time.sleep(s.live_poll_seconds)
    # Attendees and the speaker count are often added during the meeting: the newest
    # answer counts, the claim's only for an app that does not send one (10.70).
    hint = state.get("num_speakers_hint", hint)
    ended = time.monotonic()
    out_tracks = []
    audio_seconds = 0.0
    tail_ms = 0
    for t in state["tracks"]:
        beat.check()
        path = folder / f"{t['track_id']}.audio"
        client.download(job, str(t["track_id"]), path)
        with path.open("rb") as f:
            pcm = decode_pcm(f)
        path.unlink(missing_ok=True)
        duration_ms = len(pcm) * 1000 // SAMPLE_RATE
        audio_seconds += duration_ms / 1000
        track = tracks.setdefault(t["source"], LiveTrack(t["source"]))
        if track.processed_ms > duration_ms:  # chunks and track disagree: start again
            track = tracks[t["source"]] = LiveTrack(t["source"])
        tail_ms += duration_ms - track.processed_ms
        me = online and t["source"] == "mic"
        process_window(engines, track, pcm, d, final=True, embed=not me, check=beat.check)
        target = (max(1, hint - 1) if online else hint) if hint else None
        out_tracks.append(
            assemble(
                track,
                duration_ms=duration_ms,
                threshold=s.live_cluster_threshold,
                target=target,
                diarize=not me,
                language=s.candidate_language,
                track_id=str(t["track_id"]),
            )  # fmt: skip
        )
    recognition = sum(t["recognition_ms"] for t in out_tracks) / 1000
    return {
        "model": engines.asr.model_name,
        "diarization_model": engines.diarizer.model_name,
        "embedding_model": engines.voices.model_name,
        "tracks": out_tracks,
        "metrics": {
            "live": 1,
            "live_windows": windows,
            # After the recording ended: the audio still to do, and how long it took.
            "tail_seconds": round(tail_ms / 1000, 1),
            "after_end_seconds": round(time.monotonic() - ended, 2),
            "audio_seconds": round(audio_seconds, 2),
            "recognition_seconds": round(recognition, 2),
            "cuts": sum(len(t["segments"]) for t in out_tracks),
            "worker_parallel": s.worker_parallel,
            "speakers_target": hint or 0,
            "speakers_found": sum(len({x["speaker"] for x in t["turns"]}) for t in out_tracks),
        },
    }
