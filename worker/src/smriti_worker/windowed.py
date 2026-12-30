"""Separating speakers window by window, as live meetings are (plans 10.23, 10.70), for a
whole recording at once: uploads, Re-identify and the comparisons of 10.72 / 10.73.

Clustering a whole recording's short frames in one go, as sherpa-onnx's own diarization
does, either puts everyone into one speaker or breaks people into dozens. Here each
window is only cut into single-speaker stretches; one voice embedding per stretch
(LIVE_CLUSTER_MODEL) is then clustered over the whole recording (`live.cluster_pieces`)."""

from types import SimpleNamespace
from typing import Any, BinaryIO

from smriti_backend.settings import Settings
from smriti_worker.asr import SAMPLE_RATE, UnreadableAudioError
from smriti_worker.diarization import Diarizer, IsolatedDiarizer, SpeakerTurn
from smriti_worker.live import LiveTrack, assemble


class NoSpeechRecognition:
    """Stands in for the recognizer: only speakers are separated here."""

    def _decode_piece(self, *_args: object) -> list[Any]:
        return []


def engines(settings: Settings) -> Any:  # noqa: ANN401
    from smriti_worker.voiceprint import VoiceprintExtractor

    if settings.live_cluster_model is None:
        raise ValueError("LIVE_CLUSTER_MODEL is not set")
    separation = VoiceprintExtractor(settings, settings.live_cluster_model)
    return SimpleNamespace(
        settings=settings.model_copy(update={"indic_worker_loudness_target_dbfs": None}),
        asr=NoSpeechRecognition(),
        diarizer=IsolatedDiarizer(settings),
        voices=separation,  # no voiceprints are made here: one model is enough
        separation=None,
    )


def process(
    eng: Any,  # noqa: ANN401
    track: LiveTrack,
    pcm: Any,  # noqa: ANN401
    data: dict[str, Any],
    final: bool,
    check: Any,  # noqa: ANN401
) -> None:
    from smriti_worker.indic_live import process_window

    process_window(eng, track, pcm, data, final=final, embed=True, check=check)


def cut_settings(s: Settings) -> dict[str, Any]:
    """What a transcription job carries (`remote_asr.api`)."""
    return {
        "pad_ms": s.indic_worker_pad_ms,
        "merge_gap_ms": s.indic_worker_merge_gap_ms,
        "max_cut_seconds": s.indic_worker_max_cut_seconds,
    }


def stretches(
    eng: Any,  # noqa: ANN401
    pcm: Any,  # noqa: ANN401 - int16 samples of the whole track
    source: str,
    data: dict[str, Any],
    check: Any,  # noqa: ANN401
) -> LiveTrack:
    """A track's single-speaker stretches (`pieces`), found in live windows."""
    s: Settings = eng.settings
    track = LiveTrack(source)
    step = int(s.live_window_seconds * SAMPLE_RATE)
    for end in range(step, len(pcm), step):
        if end * 1000 // SAMPLE_RATE - track.processed_ms >= s.live_window_seconds * 1000:
            process(eng, track, pcm[:end], data, False, check)
    process(eng, track, pcm, data, True, check)
    return track


def separate(
    eng: Any,  # noqa: ANN401
    pcm: Any,  # noqa: ANN401
    source: str,
    data: dict[str, Any],
    target: int | None,
    check: Any,  # noqa: ANN401
) -> list[list[int]]:
    """[[start_ms, end_ms, speaker]] of a track, in live windows."""
    return turns_of(eng.settings, stretches(eng, pcm, source, data, check), len(pcm), target)


def turns_of(s: Settings, track: LiveTrack, samples: int, target: int | None) -> list[list[int]]:
    """The stretches clustered over the whole recording."""
    out = assemble(
        track,
        duration_ms=samples * 1000 // SAMPLE_RATE,
        threshold=s.live_cluster_threshold,
        target=target,
        diarize=True,
        language="hi",
        track_id="",
    )
    return [[t["start_ms"], t["end_ms"], t["speaker"]] for t in out["turns"]]


class WindowedDiarizer:
    """DIARIZATION_METHOD=windowed. The target is never a cap, as before (10.42)."""

    def __init__(self, settings: Settings) -> None:
        self._engines = engines(settings)
        self._handled: list[dict[str, Any]] = []

    def take_handled(self) -> list[dict[str, Any]]:
        """As `IsolatedDiarizer.take_handled`, over the whole recording."""
        found, self._handled = self._handled, []
        return found

    @property
    def model_name(self) -> str:
        cluster = self._engines.voices.model_name.removeprefix("sherpa-onnx:")
        return f"{self._engines.diarizer.model_name}+windowed:{cluster}"

    def diarize(self, audio: BinaryIO, num_speakers: int | None = None) -> list[SpeakerTurn]:
        import av

        from smriti_worker.candidates.base import decode_pcm

        try:
            pcm = decode_pcm(audio)
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        data = cut_settings(self._engines.settings)
        track = stretches(self._engines, pcm, "", data, lambda: None)
        self._handled += track.handled
        turns = turns_of(self._engines.settings, track, len(pcm), num_speakers)
        return [SpeakerTurn(*t) for t in turns]


def build_diarizer(settings: Settings) -> Diarizer:
    """The diarizer of whole recordings (uploads, Re-identify)."""
    if settings.diarization_method == "windowed":
        return WindowedDiarizer(settings)
    return IsolatedDiarizer(settings)
