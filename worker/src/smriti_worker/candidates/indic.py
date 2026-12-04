"""Indic-Transcribe (Bodhan AI + AI4Bharat; Indic Open Model License v1.0, gated on
Hugging Face): Canary-1B-v2 fine-tunes. core writes the native script; flex also has
mixed-script output (INDIC_TRANSCRIBE_FLEX_MODE, default "mixed": Hindi in Devanagari,
English words and numerals in Latin).

The model code ships inside the repository: `IndicTranscribe.from_pretrained(dir)`,
then `asr(samples, lang=..., [mode=...])` (it takes a 16 kHz float array). That code runs
here, so the revision is pinned and the code is read before a new revision is used.
The model card says: single speaker, clips up to 30 s (it refuses > 45 s), and pass
the language (its language ID is weak for Hindi), so windows are capped as for every
candidate and CANDIDATE_LANGUAGE is always passed. Its own long-audio helper is not
used: it returns text without times. Only one variant can be loaded per process (both
ship a module named indic_transcribe).
"""

import inspect
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from smriti_backend.settings import Settings
from smriti_worker.candidates.base import WindowedTranscriber, snapshot, torch_setup

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

VARIANTS = ("core", "flex")


class IndicTranscribeTranscriber(WindowedTranscriber):
    def __init__(self, settings: Settings, variant: str) -> None:
        if variant not in VARIANTS:
            raise ValueError(f"Indic-Transcribe variant must be one of {VARIANTS}")
        super().__init__(settings)
        self.variant = variant
        self.provider = f"indic_transcribe_{variant}"
        self._asr: Any = None
        self._warned = False

    @property
    def repo(self) -> tuple[str, str]:
        s = self._settings
        if self.variant == "core":
            return s.indic_transcribe_core_model, s.indic_transcribe_core_revision
        return s.indic_transcribe_flex_model, s.indic_transcribe_flex_revision

    @property
    def mode(self) -> str | None:
        return self._settings.indic_transcribe_flex_mode if self.variant == "flex" else None

    @property
    def model_name(self) -> str:
        repo, revision = self.repo
        s = self._settings
        mode = f" {self.mode}" if self.mode else ""
        quantized = "" if s.candidate_quantization == "none" else f", {s.candidate_quantization}"
        return (
            f"indic-transcribe:{repo}@{revision[:12]}{mode} "
            f"({s.candidate_device}, {s.candidate_dtype}{quantized})"
        )

    def _load_model(self) -> None:
        loaded = sys.modules.get("indic_transcribe")
        if loaded is not None and getattr(loaded, "_smriti_variant", None) != self.variant:
            raise RuntimeError("another Indic-Transcribe variant is loaded in this process")
        s = self._settings
        _, dtype = torch_setup(s)
        repo, revision = self.repo
        path = snapshot(repo, revision, s)
        sys.path.insert(0, str(path))  # the model code ships inside the download
        import indic_transcribe

        indic_transcribe._smriti_variant = self.variant  # type: ignore[attr-defined]
        loader = indic_transcribe.IndicTranscribe.from_pretrained
        accepted = inspect.signature(loader).parameters
        options: dict[str, Any] = {}
        if "device" in accepted:
            options["device"] = s.candidate_device
        if "dtype" in accepted:
            options["dtype"] = dtype
        elif "torch_dtype" in accepted:
            options["torch_dtype"] = dtype
        if s.candidate_quantization == "int8_encoder_ff":
            folder = s.candidate_model_dir / "shrunk" / _slug(repo, revision)
            self._asr = encoder_ff_int8(indic_transcribe, path, folder, s)
            return
        logger.info("loading %s (%s)", self.model_name, ", ".join(options) or "defaults")
        self._asr = loader(str(path), **options)
        if s.candidate_quantization == "int8_dynamic":
            quantize_linear_int8(self._asr.model, s.candidate_dtype)
        elif s.candidate_quantization == "onnx_int8_encoder":
            onnx_int8_encoder(self._asr, s.candidate_model_dir / "onnx" / _slug(repo, revision), s)

    def _decode_window(self, samples: "np.ndarray") -> tuple[str, bool, float | None]:
        # The wrapper takes a 16 kHz float array as it is (read before use: rev pinned).
        try:
            return scored_transcribe(
                self._asr, samples, self._settings.candidate_language, self.mode or "native"
            )
        except Exception:  # noqa: BLE001 - the confidence is optional; the text is not
            if not self._warned:
                logger.warning("token probabilities unavailable; lines get no confidence",
                               exc_info=True)  # fmt: skip
                self._warned = True
        options: dict[str, Any] = {"lang": self._settings.candidate_language}
        if self.mode:
            options["mode"] = self.mode
        text = self._asr(samples, **options)
        return str(text), False, None


def scored_transcribe(
    asr: Any,  # noqa: ANN401 - indic_transcribe.IndicTranscribe
    samples: "np.ndarray",
    lang: str,
    mode: str,
    max_new_tokens: int = 512,
) -> tuple[str, bool, float | None]:
    """`IndicTranscribe.transcribe` (pinned revision, read before use) with the
    tokens' probabilities: the same features, prompt and greedy `generate` (the
    checkpoint's generation config: num_beams 1, no sampling), asked to return its
    scores; `compute_transition_scores` gives each generated token's log-probability.
    Returns (text, False, mean log-probability of the text's tokens)."""
    import torch

    module = sys.modules[type(asr).__module__]
    itn, romanized = module.MODES[mode]
    feats, mask = asr._features(asr._load(samples))
    prompt = asr.tokenizer.encode_prompt(lang, itn=itn, romanized=romanized)
    ids = torch.tensor([prompt], device=asr.device)
    with torch.inference_mode():
        out = asr.model.generate(
            input_features=feats,
            attention_mask=mask,
            decoder_input_ids=ids,
            max_new_tokens=max_new_tokens,
            output_scores=True,
            return_dict_in_generate=True,
        )
        steps = asr.model.compute_transition_scores(
            out.sequences, out.scores, normalize_logits=True
        )[0]
    text_ids = asr.tokenizer.strip_prompt_and_trim(out.sequences[0].tolist(), prompt)
    text = asr.tokenizer.decode(text_ids)
    # The generated tokens follow the prompt; the text is their first len(text_ids)
    # (trailing end-of-text / padding tokens are not part of it).
    logprobs = [float(x) for x in steps[: len(text_ids)].tolist()]
    finite = [x for x in logprobs if x > float("-inf")]
    return str(text), False, (sum(finite) / len(finite)) if finite else None


# --- shrinking (4.13): int8 linear layers, or an int8 ONNX encoder ------------------

# The longest audio the wrapper accepts (it refuses > 45 s); the ONNX export's
# positional table is built for it, so any shorter input only slices that table.
EXPORT_MAX_SECONDS = 45.0
# Exported vs torch float encoder on a second length: larger = the export baked in a
# shape, and the ONNX encoder is not used.
EXPORT_MAX_ABS_DIFF = 1e-2
# Linear layers left in float32 by int8_dynamic (see quantize_linear_int8).
KEEP_FLOAT = ("pre_encode.out",)


def _slug(repo: str, revision: str) -> str:
    return f"{repo.replace('/', '--')}@{revision[:12]}"


def quantize_linear_int8(model: Any, dtype: str) -> None:  # noqa: ANN401 - torch module
    """int8 weights for every nn.Linear (dynamic quantization: activations are
    quantized on the fly), in place. CPU and float32 only."""
    import torch

    if dtype != "float32":
        raise ValueError("int8_dynamic needs CANDIDATE_DTYPE=float32")
    # pre_encode.out stays float: the encoder reads its input dtype from that layer's
    # parameters (a quantized layer has none).
    spec = {
        name: torch.ao.quantization.default_dynamic_qconfig
        for name, module in model.named_modules()
        if isinstance(module, torch.nn.Linear) and not name.endswith(KEEP_FLOAT)
    }
    torch.ao.quantization.quantize_dynamic(model, spec, dtype=torch.qint8, inplace=True)


# The encoder's feed-forward blocks (conformer layers' feed_forward1/feed_forward2);
# the decoder's feed-forward is named dense_in/dense_out and is not touched.
ENCODER_FF = ".feed_forward"
SHRUNK_FILE = "encoder_ff_int8.pt"


def quantize_encoder_ff_int8(model: Any) -> int:  # noqa: ANN401 - torch module
    """int8 weights (dynamic quantization) for the encoder's feed-forward linear
    layers only; attention, convolution and the whole decoder stay float32. In place;
    returns how many layers were quantized (0 raises: the names did not match)."""
    import torch

    names = [
        name
        for name, module in model.named_modules()
        if isinstance(module, torch.nn.Linear)
        and ENCODER_FF in name
        and "decoder" not in name
        and not name.endswith(KEEP_FLOAT)
    ]
    if not names:
        raise ValueError("no encoder feed-forward layers found to quantize")
    spec = {name: torch.ao.quantization.default_dynamic_qconfig for name in names}
    torch.ao.quantization.quantize_dynamic(model, spec, dtype=torch.qint8, inplace=True)
    return len(names)


def encoder_ff_int8(module: Any, path: Path, folder: Path, settings: Settings) -> Any:  # noqa: ANN401
    """The wrapper with an encoder-feed-forward int8 model. The first run loads the
    float32 model, quantizes it and saves the whole shrunk module once
    (CANDIDATE_MODEL_DIR/shrunk/<model>/encoder_ff_int8.pt); later runs load that file
    directly, so the float32 feed-forward weights are never in memory. The file is
    written by this code on this host (a pickled module, hence weights_only=False);
    nothing downloaded is unpickled."""
    import torch

    if settings.candidate_dtype != "float32" or settings.candidate_device != "cpu":
        raise ValueError("int8_encoder_ff needs CANDIDATE_DTYPE=float32 on the CPU")
    shrunk = folder / SHRUNK_FILE
    if shrunk.exists():
        logger.info("loading the saved encoder-ff int8 model %s", shrunk)
        model = torch.load(shrunk, map_location="cpu", weights_only=False)
    else:
        asr = module.IndicTranscribe.from_pretrained(str(path), device="cpu", dtype=torch.float32)
        model = asr.model
        count = quantize_encoder_ff_int8(model)
        folder.mkdir(parents=True, exist_ok=True)
        partial = shrunk.with_suffix(".partial")
        torch.save(model, partial)
        partial.replace(shrunk)
        logger.info("quantized %d encoder feed-forward layers; saved %s", count, shrunk)
        del asr
    return module.IndicTranscribe(
        model.eval(),
        module.IndicCanaryFeatureExtractor.from_pretrained(str(path), device="cpu"),
        module.IndicCanaryTokenizer.from_pretrained(str(path)),
        "cpu",
    )


def _ort_encoder(session: Any, output_type: type) -> Any:  # noqa: ANN401 - torch module
    """A torch module that stands in for the encoder: same call, same output type,
    run by onnxruntime (no torch weights)."""
    import torch

    class OrtEncoder(torch.nn.Module):
        main_input_name = "input_features"

        def forward(self, input_features: Any, attention_mask: Any = None, **_: Any) -> Any:  # noqa: ANN401
            if attention_mask is None:
                attention_mask = torch.ones(
                    input_features.shape[0], input_features.shape[2], dtype=torch.long
                )
            hidden, lengths = session.run(
                ["last_hidden_state", "lengths"],
                {
                    "input_features": input_features.detach().float().cpu().numpy(),
                    "attention_mask": attention_mask.detach().long().cpu().numpy(),
                },
            )
            return output_type(
                last_hidden_state=torch.from_numpy(hidden), lengths=torch.from_numpy(lengths)
            )

    return OrtEncoder()


class _EncoderGraph:
    """The torch encoder as a graph with plain tensor outputs (for the export)."""

    def __init__(self, encoder: Any) -> None:  # noqa: ANN401
        import torch

        class Graph(torch.nn.Module):
            def __init__(self) -> None:
                super().__init__()
                self.encoder = encoder

            def forward(self, input_features: Any, attention_mask: Any) -> Any:  # noqa: ANN401
                out = self.encoder(input_features, attention_mask=attention_mask)
                return out.last_hidden_state, out.lengths

        self.module = Graph().eval()


def onnx_int8_encoder(asr: Any, folder: Path, settings: Settings) -> None:  # noqa: ANN401
    """Export the encoder to ONNX once (cached in CANDIDATE_MODEL_DIR/onnx), check it
    against torch at a second input length, int8-quantize its weights and run it with
    onnxruntime; the torch encoder's weights are then released. Raises if the export
    does not hold for other lengths (it is then not used)."""
    import numpy as np
    import onnxruntime as ort
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic

    if settings.candidate_dtype != "float32":
        raise ValueError("onnx_int8_encoder needs CANDIDATE_DTYPE=float32")
    encoder = asr.model.model.encoder
    rate = asr.fe.sample_rate
    rng = np.random.default_rng(0)

    def features(seconds: float) -> tuple[Any, Any]:
        wav = torch.from_numpy((rng.standard_normal(int(seconds * rate)) * 0.1).astype("float32"))
        return asr._features(wav)

    folder.mkdir(parents=True, exist_ok=True)
    plain, int8 = folder / "encoder.onnx", folder / "encoder.int8.onnx"
    threads = settings.candidate_threads or 0
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    if not int8.exists():
        # no_grad, not inference_mode: inference tensors cannot be traced by the export.
        with torch.no_grad():
            longest, _ = features(EXPORT_MAX_SECONDS)
            encoder.pos_enc.extend_pe(
                encoder.pre_encode.calc_lengths(torch.tensor([longest.shape[2]])).item(),
                longest.device,
                torch.float32,
            )
        graph = _EncoderGraph(encoder).module
        feats, mask = features(12.0)
        logger.info("exporting the encoder to %s", plain)
        with torch.no_grad():
            _export(graph, feats, mask, plain)
        # The export must hold for another length, or it baked in a shape.
        check, check_mask = features(23.7)
        with torch.no_grad():
            want = encoder(check, attention_mask=check_mask).last_hidden_state.numpy()
        got = ort.InferenceSession(str(plain), options).run(
            ["last_hidden_state"],
            {"input_features": check.numpy(), "attention_mask": check_mask.numpy()},
        )[0]
        diff = float(np.abs(want - got).max()) if want.shape == got.shape else float("inf")
        if diff > EXPORT_MAX_ABS_DIFF:
            plain.unlink(missing_ok=True)
            raise RuntimeError(
                f"the exported encoder does not match torch at another length "
                f"(shape {got.shape} vs {want.shape}, max diff {diff:.3g}): not used"
            )
        logger.info("export checked at another length (max diff %.2g); quantizing", diff)
        quantize_dynamic(str(plain), str(int8), weight_type=QuantType.QInt8)
    session = ort.InferenceSession(str(int8), options, providers=["CPUExecutionProvider"])
    with torch.inference_mode():
        feats, mask = features(2.0)
        output_type = type(encoder(feats, attention_mask=mask))
    asr.model.model.encoder = _ort_encoder(session, output_type)  # torch weights released
    if asr.model.get_encoder() is not asr.model.model.encoder:
        raise RuntimeError("generate() would not use the ONNX encoder")


def _export(graph: Any, feats: Any, mask: Any, path: Path) -> None:  # noqa: ANN401
    import torch

    torch.onnx.export(
        graph,
        (feats, mask),
        str(path),
        input_names=["input_features", "attention_mask"],
        output_names=["last_hidden_state", "lengths"],
        dynamic_axes={
            "input_features": {0: "batch", 2: "frames"},
            "attention_mask": {0: "batch", 1: "frames"},
            "last_hidden_state": {0: "batch", 1: "steps"},
            "lengths": {0: "batch"},
        },
        opset_version=17,
        dynamo=False,
    )
