import io
from pathlib import Path

import pytest

from smriti_backend.storage import InvalidKeyError, LocalFileStorage


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def test_save_and_open_bytes(storage: LocalFileStorage) -> None:
    storage.save("meetings/1/audio/mic.wav", b"RIFF")

    with storage.open("meetings/1/audio/mic.wav") as f:
        assert f.read() == b"RIFF"


def test_save_from_file_object(storage: LocalFileStorage) -> None:
    storage.save("a.bin", io.BytesIO(b"stream"))

    with storage.open("a.bin") as f:
        assert f.read() == b"stream"


def test_exists_and_delete(storage: LocalFileStorage) -> None:
    assert not storage.exists("a.bin")
    storage.save("a.bin", b"x")
    assert storage.exists("a.bin")

    storage.delete("a.bin")

    assert not storage.exists("a.bin")


def test_refuses_to_overwrite_by_default(storage: LocalFileStorage) -> None:
    storage.save("a.bin", b"original")

    with pytest.raises(FileExistsError):
        storage.save("a.bin", b"changed")

    with storage.open("a.bin") as f:
        assert f.read() == b"original"


def test_overwrite_when_asked(storage: LocalFileStorage) -> None:
    storage.save("a.bin", b"original")
    storage.save("a.bin", b"changed", overwrite=True)

    with storage.open("a.bin") as f:
        assert f.read() == b"changed"


def test_open_and_delete_missing_raise(storage: LocalFileStorage) -> None:
    with pytest.raises(FileNotFoundError):
        storage.open("missing")
    with pytest.raises(FileNotFoundError):
        storage.delete("missing")


def test_no_temp_files_left_behind(storage: LocalFileStorage, tmp_path: Path) -> None:
    storage.save("dir/a.bin", b"x")
    with pytest.raises(FileExistsError):
        storage.save("dir/a.bin", b"y")

    assert [p.name for p in (tmp_path / "storage" / "dir").iterdir()] == ["a.bin"]


def test_creates_root_directory(tmp_path: Path) -> None:
    LocalFileStorage(tmp_path / "new" / "root")

    assert (tmp_path / "new" / "root").is_dir()


@pytest.mark.parametrize(
    "key", ["", "/etc/passwd", "../outside", "a/../../outside", "a/./b", "a//b", "a/", "a\\b"]
)
def test_rejects_unsafe_keys(storage: LocalFileStorage, key: str) -> None:
    with pytest.raises(InvalidKeyError):
        storage.save(key, b"x")
    with pytest.raises(InvalidKeyError):
        storage.exists(key)


def test_rejects_symlink_escape(storage: LocalFileStorage, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "storage" / "link").symlink_to(outside)

    with pytest.raises(InvalidKeyError):
        storage.save("link/file", b"x")


def test_delete_prefix_removes_one_folder_only(storage: LocalFileStorage) -> None:
    storage.save("conversations/a/audio/mic.wav", b"1")
    storage.save("conversations/a/transcripts/t/raw_asr.json", b"2")
    storage.save("conversations/ab/audio/mic.wav", b"3")

    assert storage.delete_prefix("conversations/a/") == 2
    assert not storage.exists("conversations/a/audio/mic.wav")
    assert storage.exists("conversations/ab/audio/mic.wav")
    assert storage.delete_prefix("conversations/a/") == 0  # safe to repeat


def test_delete_prefix_refuses_bad_prefixes(storage: LocalFileStorage) -> None:
    for bad in ("conversations/a", "../x/", "/abs/", "a/../../b/"):
        with pytest.raises(InvalidKeyError):
            storage.delete_prefix(bad)
