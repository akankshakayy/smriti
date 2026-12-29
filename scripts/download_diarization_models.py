"""Download the speaker diarization models into data/models/diarization (make diarization-models).

Both come from sherpa-onnx's GitHub releases and are checked against pinned SHA-256
hashes. They run locally in the worker; nothing is sent anywhere at runtime.

- pyannote segmentation-3.0 (MIT), exported to ONNX: finds who-speaks-when regions.
- WeSpeaker ResNet34 trained on VoxCeleb (Apache-2.0): a voice embedding per region,
  clustered into speakers. VoxCeleb covers many accents, including Indian English.
"""

import argparse
import hashlib
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


@dataclass(frozen=True)
class Model:
    url: str
    sha256: str
    # The file this download provides, relative to the destination directory.
    installed: str
    # Known later uploads of the same file under the same URL: their sha256 -> how many
    # bytes were appended to the pinned file. Such a download is accepted only if
    # cutting those bytes gives back exactly the pinned file (`sha256`).
    appended: tuple[tuple[str, int], ...] = ()
    # Install under `installed` instead of the download's own name.
    rename: bool = False


MODELS = [
    Model(
        url=f"{RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        sha256="24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
        installed="sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
    ),
    Model(
        # "recongition" is the release's real tag name.
        url=f"{RELEASES}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
        sha256="e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012",
        installed="wespeaker_en_voxceleb_resnet34_LM.onnx",
        # Kept only to go back: production uses the corrected file below (10.73).
        # Re-uploaded upstream (seen 2026-12-09): the same model with one ONNX metadata
        # entry appended (feature_normalize_type = global-mean, 39 bytes). sherpa-onnx
        # reads that key, and every voiceprint was made without it, so the pinned bytes
        # are restored: same weights, same behaviour.
        appended=(("ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b", 39),),
    ),
    Model(
        # 10.73: the same weights with the setting the first upload lacked
        # (feature_normalize_type = global-mean). Without it the room and microphone
        # stay in the voice and different people sound alike. Its own file name makes
        # its own model name, so voiceprints of the two are never compared.
        url=f"{RELEASES}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
        sha256="ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b",
        installed="wespeaker_en_voxceleb_resnet34_LM_norm.onnx",
        rename=True,
    ),
    Model(
        # 10.70 / 10.73: tells people apart (LIVE_CLUSTER_MODEL); never used for voiceprints.
        url=f"{RELEASES}/speaker-recongition-models/wespeaker_en_voxceleb_CAM++_LM.onnx",
        sha256="0be5daa2973ccf935ff75016ac908e78a2b8bba6b0d92a4d51474a6f4e767704",
        installed="wespeaker_en_voxceleb_CAM++_LM.onnx",
    ),
]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(url: str, target: Path, attempts: int = 5) -> None:
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as response, target.open("wb") as out:
                shutil.copyfileobj(response, out)
            return
        except OSError as exc:
            if attempt == attempts:
                raise
            print(f"  attempt {attempt} failed ({exc}); retrying", file=sys.stderr)
            time.sleep(2 * attempt)


def verify(model: Model, download: Path) -> None:
    """The pinned file, or a known re-upload cut back to exactly the pinned file;
    anything else stops the install."""
    actual = sha256_of(download)
    if actual == model.sha256:
        return
    extra = dict(model.appended).get(actual)
    if extra is not None:
        with download.open("r+b") as f:
            f.truncate(download.stat().st_size - extra)
        if sha256_of(download) == model.sha256:
            print(f"  known re-upload: {extra} appended bytes removed, pinned file restored")
            return
    raise SystemExit(f"error: {download.name} has sha256 {actual}, expected {model.sha256}")


def install(model: Model, dest: Path) -> None:
    if (dest / model.installed).exists():
        print(f"ok       {model.installed}")
        return
    with tempfile.TemporaryDirectory() as tmp:
        download = Path(tmp) / model.url.rsplit("/", 1)[1]
        print(f"fetching {model.url}")
        fetch(model.url, download)
        verify(model, download)
        dest.mkdir(parents=True, exist_ok=True)
        if download.name.endswith(".tar.bz2"):
            with tarfile.open(download) as archive:
                archive.extractall(dest, filter="data")
        else:
            shutil.move(download, dest / (model.installed if model.rename else download.name))
    print(f"ok       {model.installed}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", type=Path, default=Path("data/models/diarization"))
    args = parser.parse_args(argv)
    for model in MODELS:
        install(model, args.dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
