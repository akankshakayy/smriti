"""Speaker diarization (who spoke when) behind a small interface, like asr.py.

Today: sherpa-onnx running pyannote segmentation-3.0 and a WeSpeaker embedding
model as local ONNX files, configured entirely from settings (CLAUDE.md rule 7).
Speakers come out as anonymous numbers; nothing here guesses who anyone is.
"""

import logging
import threading
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from smriti_backend.settings import Settings, get_settings
from smriti_worker.asr import UnreadableAudioError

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

    def diarize(
        self, audio: BinaryIO, num_speakers: int | None = None, exact: bool = False
    ) -> list[SpeakerTurn]:
        """Speaker turns of one track, ordered by start time; `num_speakers` a target
        (exact with `exact`)."""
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

    def diarize(
        self, audio: BinaryIO, num_speakers: int | None = None, exact: bool = False
    ) -> list[SpeakerTurn]:
        """Speaker turns. `num_speakers` (plan 10.20) is a target, not a cap: the
        track is clustered by similarity first, and only if that finds fewer voices
        is it clustered again into `num_speakers`; more voices than the target are
        kept. `exact` (Re-identify speakers): exactly that many."""
        import av
        from faster_whisper.audio import decode_audio

        engine = self._load()
        try:
            samples = decode_audio(audio, sampling_rate=engine.sample_rate)
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        with self._lock:
            if num_speakers and exact:
                self._clusters(engine, num_speakers)
                result = engine.process(samples)
            else:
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


@lru_cache
def get_diarizer() -> Diarizer:
    return SherpaOnnxDiarizer(get_settings())
