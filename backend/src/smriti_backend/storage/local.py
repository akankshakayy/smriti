import os
import shutil
import tempfile
from pathlib import Path
from typing import BinaryIO

from smriti_backend.storage.base import InvalidKeyError


class LocalFileStorage:
    """Stores each key as a file under `root`."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # One canonical spelling per key: no empty, "." or ".." segments, no backslashes.
        parts = key.split("/")
        if "\\" in key or any(part in ("", ".", "..") for part in parts):
            raise InvalidKeyError(f"invalid storage key: {key!r}")
        path = self._root.joinpath(*parts)
        if not path.resolve().is_relative_to(self._root):
            raise InvalidKeyError(f"storage key escapes root: {key!r}")
        return path

    def save(self, key: str, data: bytes | BinaryIO, *, overwrite: bool = False) -> None:
        path = self._path(key)
        if not overwrite and path.exists():
            raise FileExistsError(f"storage key already exists: {key!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file in the same directory, then rename, so readers
        # never see a partially written file.
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as tmp:
                if isinstance(data, bytes):
                    tmp.write(data)
                else:
                    shutil.copyfileobj(data, tmp)
            if overwrite:
                os.replace(tmp_name, path)
            else:
                # link() fails if the target appeared meanwhile: no silent overwrite.
                os.link(tmp_name, path)
                os.unlink(tmp_name)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def open(self, key: str) -> BinaryIO:
        return self._path(key).open("rb")

    def delete(self, key: str) -> None:
        self._path(key).unlink()

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete_prefix(self, prefix: str) -> int:
        if not prefix.endswith("/"):
            raise InvalidKeyError(f"a prefix must end with '/': {prefix!r}")
        folder = self._path(prefix.rstrip("/"))
        if not folder.is_dir():
            return 0
        count = sum(1 for p in folder.rglob("*") if p.is_file())
        shutil.rmtree(folder)
        return count
