"""The diarization model download accepts only the pinned file, or a known re-upload
that is exactly the pinned file plus appended bytes (cut back before use)."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import download_diarization_models as dl  # noqa: E402

PINNED = b"model weights " * 100
EXTRA = b"r%\n\x16feature_normalize_type\x12\x0bglobal-mean"


def model() -> dl.Model:
    sha = hashlib.sha256(PINNED).hexdigest()
    reupload = hashlib.sha256(PINNED + EXTRA).hexdigest()
    return dl.Model(
        url="x/m.onnx", sha256=sha, installed="m.onnx", appended=((reupload, len(EXTRA)),)
    )


def test_the_pinned_file_is_accepted(tmp_path: Path) -> None:
    f = tmp_path / "m.onnx"
    f.write_bytes(PINNED)
    dl.verify(model(), f)
    assert f.read_bytes() == PINNED


def test_a_known_reupload_is_cut_back_to_the_pinned_file(tmp_path: Path) -> None:
    f = tmp_path / "m.onnx"
    f.write_bytes(PINNED + EXTRA)
    dl.verify(model(), f)
    assert f.read_bytes() == PINNED


@pytest.mark.parametrize("data", [PINNED + b"x" * len(EXTRA), PINNED[:-1], b"other"])
def test_anything_else_stops_the_install(tmp_path: Path, data: bytes) -> None:
    f = tmp_path / "m.onnx"
    f.write_bytes(data)
    with pytest.raises(SystemExit):
        dl.verify(model(), f)


def test_the_real_reupload_restores_the_pinned_wespeaker_model() -> None:
    wespeaker = next(m for m in dl.MODELS if m.installed.startswith("wespeaker"))
    assert wespeaker.appended == (
        ("ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b", 39),
    )
