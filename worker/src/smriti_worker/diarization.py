"""Speaker diarization (who spoke when) behind a small interface, like asr.py.

Today: sherpa-onnx running pyannote segmentation-3.0 and a WeSpeaker embedding
model as local ONNX files, configured entirely from settings (CLAUDE.md rule 7).
Speakers come out as anonymous numbers; nothing here guesses who anyone is.
"""

import json
import logging
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from smriti_backend.settings import Settings, get_settings
from smriti_worker.asr import SAMPLE_RATE, UnreadableAudioError

if TYPE_CHECKING:
    import sherpa_onnx

logger = logging.getLogger(__name__)


class DiarizationModelMissingError(FileNotFoundError):
    """A configured model file does not exist; retrying will not help."""


@dataclass(frozen=True)
class SpeakerTurn:
    start_ms: int
    end_ms: int
    # Index of the voice within one audio track; the same number on two tracks is
    # not the same person.
    speaker: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Diarizer(Protocol):
    @property
    def model_name(self) -> str:
        """Identifies the engine and models, e.g. "sherpa-onnx:<segmentation>+<embedding>"."""
        ...

    def diarize(self, audio: BinaryIO, num_speakers: int | None = None) -> list[SpeakerTurn]:
        """Speaker turns of one track, ordered by start time; `num_speakers` a target,
        never a cap (more voices than it are kept)."""
        ...


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


class SherpaOnnxDiarizer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: sherpa_onnx.OfflineSpeakerDiarization | None = None
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        s = self._settings
        segmentation = s.diarization_segmentation_model.parent.name
        return f"sherpa-onnx:{segmentation}+{s.diarization_embedding_model.stem}"

    def _load(self) -> "sherpa_onnx.OfflineSpeakerDiarization":
        with self._lock:
            if self._engine is None:
                import sherpa_onnx

                s = self._settings
                for path in (s.diarization_segmentation_model, s.diarization_embedding_model):
                    if not path.is_file():
                        raise DiarizationModelMissingError(
                            f"diarization model {path} not found; run `make diarization-models`"
                        )
                logger.info("loading diarization models on %s", s.diarization_device)
                config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
                    segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                        pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                            model=str(s.diarization_segmentation_model)
                        ),
                        num_threads=s.diarization_num_threads,
                        provider=s.diarization_device,
                    ),
                    embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                        model=str(s.diarization_embedding_model),
                        num_threads=s.diarization_num_threads,
                        provider=s.diarization_device,
                    ),
                    clustering=sherpa_onnx.FastClusteringConfig(
                        threshold=s.diarization_cluster_threshold
                    ),
                )
                if not config.validate():
                    raise DiarizationModelMissingError("invalid diarization configuration")
                self._config = config
                self._engine = sherpa_onnx.OfflineSpeakerDiarization(config)
            return self._engine

    def _clusters(self, engine: "sherpa_onnx.OfflineSpeakerDiarization", count: int | None) -> None:
        """Cluster into `count` speakers, or (None) by the similarity threshold."""
        import sherpa_onnx

        s = self._settings
        self._config.clustering = (
            sherpa_onnx.FastClusteringConfig(num_clusters=count)
            if count
            else sherpa_onnx.FastClusteringConfig(threshold=s.diarization_cluster_threshold)
        )
        engine.set_config(self._config)

    def diarize(self, audio: BinaryIO, num_speakers: int | None = None) -> list[SpeakerTurn]:
        """Speaker turns. `num_speakers` (plan 10.20; Re-identify speakers too, 10.42)
        is a target, never a cap: the track is clustered by similarity first, and only
        if that finds fewer voices is it clustered again into `num_speakers`; more
        voices than the target are kept."""
        import av
        from faster_whisper.audio import decode_audio

        engine = self._load()
        try:
            samples = decode_audio(audio, sampling_rate=engine.sample_rate)
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        return self.turns(samples, num_speakers)

    def turns(self, samples: Any, num_speakers: int | None = None) -> list[SpeakerTurn]:  # noqa: ANN401
        """The same from decoded samples (float32, 16 kHz)."""
        engine = self._load()
        with self._lock:
            self._clusters(engine, None)
            result = engine.process(samples)
            found = result.num_speakers if num_speakers else 0
            if num_speakers and found < num_speakers:
                logger.info(
                    "diarization found %d voice(s), fewer than the %d expected: clustering "
                    "again into %d", found, num_speakers, num_speakers,
                )  # fmt: skip
                self._clusters(engine, num_speakers)
                result = engine.process(samples)
            self._clusters(engine, None)
        result = result.sort_by_start_time()
        return [SpeakerTurn(_ms(t.start), _ms(t.end), t.speaker) for t in result]


class DiarizationCrashedError(RuntimeError):
    """The separation library ended its process on this audio, and the ways around it
    (`IsolatedDiarizer`) did not help."""


# What the engine reads of the settings.
_ENGINE_SETTINGS = (
    "diarization_segmentation_model",
    "diarization_embedding_model",
    "diarization_num_threads",
    "diarization_device",
    "diarization_cluster_threshold",
)


class IsolatedDiarizer(SherpaOnnxDiarizer):
    """The engine in a process of its own (10.78). sherpa-onnx calls `exit()` on some
    audio ("This segment is too short, which should not happen"), which no Python code
    can catch: on 29-Dec it ended the whole transcription worker, four times on the same
    meeting. Here only the small process ends, and the audio is tried again: with silence
    after it, then in halves, and the last few seconds as plain speech of one voice (in
    windowed separation each stretch's own voice embedding still tells people apart).
    Halves have separate speaker numbers, so audio longer than a window is never halved."""

    HALVES_UP_TO_S = 600
    SMALLEST_S = 15
    PAD_S = 11  # longer than the engine's own 10 s chunk
    # No answer in this long (or 10 times the audio) counts as a crash too.
    PATIENCE_S = 900.0

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._child: Any = None
        self._command = [sys.executable, "-m", "smriti_worker.diar_child"]
        self.crashes = 0
        # Where the library stopped and what was done instead, since `take_handled`:
        # {start_ms, end_ms, how: "retried" (separated after all) | "simple"}.
        self._handled: list[dict[str, Any]] = []

    def take_handled(self) -> list[dict[str, Any]]:
        found, self._handled = self._handled, []
        return found

    def diarize(self, audio: BinaryIO, num_speakers: int | None = None) -> list[SpeakerTurn]:
        import av
        from faster_whisper.audio import decode_audio

        try:
            samples = decode_audio(audio, sampling_rate=SAMPLE_RATE)
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        return self.turns(samples, num_speakers)

    def turns(
        self,
        samples: Any,  # noqa: ANN401
        num_speakers: int | None = None,
        at_ms: int = 0,
    ) -> list[SpeakerTurn]:
        """`at_ms`: where `samples` start in the audio first asked about."""
        import numpy as np

        got = self._ask(samples, num_speakers)
        if got is not None:
            return got
        length = len(samples) * 1000 // SAMPLE_RATE
        span = {"start_ms": at_ms, "end_ms": at_ms + length}
        silence = np.zeros(self.PAD_S * SAMPLE_RATE, dtype=np.float32)
        got = self._ask(np.concatenate([samples, silence]), num_speakers)
        if got is not None:
            self._handled.append({**span, "how": "retried"})
            return [
                SpeakerTurn(t.start_ms, min(t.end_ms, length), t.speaker)
                for t in got
                if t.start_ms < length
            ]
        if len(samples) > self.HALVES_UP_TO_S * SAMPLE_RATE:
            raise DiarizationCrashedError(
                f"the speaker separation library stopped on {length // 1000} s of audio"
            )
        if len(samples) <= self.SMALLEST_S * SAMPLE_RATE:
            from smriti_worker.voiceprint import speech_spans

            self._handled.append({**span, "how": "simple"})
            per_ms = SAMPLE_RATE // 1000
            spans = speech_spans((np.clip(samples, -1, 1) * 32767).astype(np.int16))
            return [SpeakerTurn(a // per_ms, b // per_ms, 0) for a, b in spans]
        half = len(samples) // 2
        first = self.turns(samples[:half], num_speakers, at_ms)
        after = max((t.speaker for t in first), default=-1) + 1
        shift = half * 1000 // SAMPLE_RATE
        return first + [
            SpeakerTurn(t.start_ms + shift, t.end_ms + shift, t.speaker + after)
            for t in self.turns(samples[half:], num_speakers, at_ms + shift)
        ]

    def _ask(self, samples: Any, num_speakers: int | None) -> list[SpeakerTurn] | None:  # noqa: ANN401
        """The engine's turns; None when it ended its process on this audio."""
        import numpy as np

        for path in (
            self._settings.diarization_segmentation_model,
            self._settings.diarization_embedding_model,
        ):
            if not path.is_file():
                raise DiarizationModelMissingError(
                    f"diarization model {path} not found; run `make diarization-models`"
                )
        data = np.asarray(samples, dtype=np.float32)
        with self._lock:
            watchdog: threading.Timer | None = None
            try:
                child = self._running()
                patience = max(self.PATIENCE_S, 10 * len(data) / SAMPLE_RATE)
                watchdog = threading.Timer(patience, child.kill)
                watchdog.daemon = True
                watchdog.start()
                head = {"samples": len(data), "num_speakers": num_speakers}
                child.stdin.write(json.dumps(head).encode() + b"\n")
                child.stdin.write(data.tobytes())
                child.stdin.flush()
                line = child.stdout.readline()
            except BrokenPipeError:
                line = b""
            finally:
                if watchdog is not None:
                    watchdog.cancel()
            if not line:
                code = self._child.wait()
                self._child = None
                self.crashes += 1
                logger.warning(
                    "the speaker separation library ended its process (code %s) on %.1f s of "
                    "audio; trying another way", code, len(data) / SAMPLE_RATE,
                )  # fmt: skip
                return None
        reply = json.loads(line)
        if "error" in reply:
            kind = DiarizationModelMissingError if reply.get("missing") else RuntimeError
            raise kind(reply["error"])
        return [SpeakerTurn(*t) for t in reply["turns"]]

    def _running(self) -> Any:  # noqa: ANN401
        if self._child is None or self._child.poll() is not None:
            # It ends by itself when this process does: its input closes.
            self._child = subprocess.Popen(  # noqa: S603 - our own module
                self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
            )
            wanted = {
                k: str(v) if isinstance(v := getattr(self._settings, k), Path) else v
                for k in _ENGINE_SETTINGS
            }
            self._child.stdin.write(json.dumps(wanted).encode() + b"\n")
        return self._child


@lru_cache
def get_diarizer() -> Diarizer:
    from smriti_worker.windowed import build_diarizer

    return build_diarizer(get_settings())
